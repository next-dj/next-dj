// The fetch layer: intent headers, CSRF, response classification, per-target
// GET queues with latest-wins aborts, and the mutation lock per form instance.

import {
  ACCEPT,
  ATTR_BOUNDARY,
  ATTR_ZONE,
  CONTENT_TYPE,
  EVENT_STREAM,
  FORM_RUNNING,
  HEADER_ACCEPT,
  HEADER_FORM,
  HEADER_MERGE,
  HEADER_ORIGIN,
  HEADER_PROTOCOL,
  HEADER_REQUEST_ID,
  HEADER_VERSION,
  HEADER_ZONE,
  NUMBER_FIELD,
  PROTOCOL,
  REFUSAL_HTTP_ONLY,
  REQUEST_FLAG,
  ROUTER_CLEAR,
  STREAM_ACCEPT,
  asUrl,
  bare,
  bounded,
  faultOf,
  holding,
  markBusy,
  mime,
  none,
  now,
  pageKey,
  pageOf,
  sameOrigin,
  says,
  screenKey,
  stamp,
  stamped,
  uid,
} from "./protocol";
import type {
  Fire,
  PageUrl,
  PartialError,
  RequestKind,
  WireTransport,
} from "./protocol";
import { defaultClock, defaultFetch } from "./adapters";
import type { Applied, ApplyOptions, BeforeApply, Envelope } from "./apply";
import type { LayerStack } from "./layers";
import type { Act, Leaves } from "./leave";
import type { Sse } from "./sse";

const SAFE_METHODS = new Set(["GET", "HEAD"]);
// The first backoff a breaker opens for without a Retry-After, doubled on each overload
// in a row, and the ceiling of every hold, a Retry-After included.
const BACKOFF_MS = 1000;
const BACKOFF_CAP_MS = 300_000;

/** How one request ended, the value Next.partial.submit and Next.partial.fetch resolve. */
export interface Outcome {
  status: "ok" | "invalid" | "error" | "dropped";
  applied: boolean;
  errors?: Record<string, string[]> | undefined;
  envelope?: Envelope;
  // The failure, also of an envelope with a status from 400, which fires no event.
  error?: PartialError | undefined;
  // Where the answer sent the visitor, whether or not the page left for it.
  location?: string | undefined;
  boundaries?: string[];
}

export interface Settled {
  zones: string[];
  boundaries: string[];
  status: Outcome["status"];
}

const zonesOf = (request: Unsent): string[] => [
  ...new Set(
    request.zone
      ?.split(",")
      .map((zone) => zone.trim())
      .filter(Boolean),
  ),
];

/** Fetch stand-in so vitest can drive requests deterministically. */
export type FetchAdapter = (input: string, init: RequestInit) => Promise<Response>;

/** A send standing in for the fetch seam, handed it for a request of its own. */
export type SendAdapter = (
  input: string,
  init: RequestInit,
  fetch: FetchAdapter,
) => Promise<Response>;

/** A raw exchange of a caller that reads the answer itself, the router and prefetch. */
export interface Exchange {
  signal: AbortSignal;
  kind: RequestKind;
  headers?: Record<string, string>;
  zone?: string;
  // A speculative request is refused while the origin is overloaded.
  speculative?: boolean;
  // A plain request carries none of the partial headers, a document any cache may hold.
  plain?: boolean;
  redirect?: RequestRedirect | undefined;
}

/** Clock stand-in so vitest can drive time deterministically. */
export interface Clock {
  now(): number;
  setTimeout(handler: () => void, ms: number): number;
  clearTimeout(handle: number): void;
}

/** Navigation stand-in so jsdom's missing navigation hook is mockable. */
export type Navigate = (url: string) => void;

/**
 * The CSRF header name with its token, or with the endpoint that mints one.
 *
 * A shared page is cached for everyone, so it ships the endpoint instead of a token.
 */
export interface CsrfPayload {
  header: string;
  token?: string;
  url?: string;
  // The CSRF cookie of an endpoint payload, named only while scripts may read it.
  cookie?: string | undefined;
}

/** The token a mutation stamps, ensure fetching a deferred one on first need. */
export interface CsrfSource {
  current(): CsrfPayload | undefined;
  // null when the csrf chunk failed to load, a failure its loader already reported.
  // An abort ends only this caller's wait, a mint another caller waits on goes on.
  ensure(signal?: AbortSignal): Promise<CsrfPayload | undefined | null>;
}

/** A single wire request with its queueing and locking intent. */
export interface WireRequest {
  // Resolved by the producer as it reads the URL, so a later push cannot move it.
  url: PageUrl;
  method?: string;
  // A mutation locks on the page of from, the form uid and the key. Without a uid it runs
  // unlocked.
  uid?: string;
  // The X-Next-Zone value, absent when the answer addresses the whole page. The newest
  // GET of a zone of one page aborts the older one.
  zone?: string | undefined;
  // The queue and abort identity that stands in for the zones. An inline validation names
  // its form, and the zone it declares is still sent as the header.
  queue?: string | Element;
  headers?: Record<string, string>;
  body?: BodyInit;
  // An inline validation uses a POST to send the body but mutates nothing, so it
  // joins the abortable queue and skips the mutation lock.
  abortable?: boolean;
  // The initiating form's data-next-key, threaded to apply for a repeated form.
  key?: string | null;
  // The element the request is sent from. Its layer, or the base page outside every one,
  // is the page whose zones, title and close the answer addresses first.
  from?: Element | undefined;
  // What tells the form a submit posts from every other one, however often its markup is
  // replaced. A script that posts fields of its own names none.
  form?: string;
  transport?: WireTransport;
  wait?: boolean | "latest";
  navigate?: boolean;
  background?: boolean;
  // The turn a GET the visitor asked for takes, a page one moving the page as it lands.
  turn?: "zone" | "page" | undefined;
  boundaries?: Element[];
  // Sends the request in place of the fetch seam, a prefetched answer standing in.
  send?: SendAdapter | undefined;
}

/** What the settling of a request reads, its url as a caller may have spelled it. */
type Unsent = Pick<WireRequest, "zone" | "boundaries"> & { url: string };

/** What a recognised envelope arrives with, read by name like ApplyOptions. */
export interface EnvelopeOptions extends Required<
  Omit<ApplyOptions, "styled" | "before" | "done">
> {
  response: Response;
  // The dirty counter at fetch time, so a field touched later survives its response.
  snapshot: number;
  pages: ReadonlyMap<string, Element>;
  visit: NonNullable<ApplyOptions["visit"]>;
  zones: string[];
  isCurrent: (zone?: string) => boolean;
}

export type EnvelopeHandler = (
  raw: unknown,
  options: EnvelopeOptions,
) => Promise<Applied>;

export interface StreamTake {
  signal: AbortSignal;
  open: () => void;
  // inspect reads the before-apply detail of the envelope the body carries.
  land: (
    body: string,
    parse: () => unknown,
    inspect?: (detail: BeforeApply) => void,
  ) => Promise<Outcome>;
}

export type StreamReader = (response: Response, take: StreamTake) => Promise<Outcome>;

/**
 * An answer as the wire classifies it, the response and where it came from.
 *
 * A transport that builds its response by hand names the final URL and the redirect
 * beside it, since a constructed Response carries neither.
 */
export interface Reply {
  response: Response;
  url: string;
  redirected: boolean;
}

/** Turns a foreign content-type body into a JSON-ish envelope before apply. */
export type ParseHook = (response: Response, body: string) => unknown;

/** Injected collaborators for a Wire, a platform one defaulting to its adapter. */
export interface WireDeps {
  fetch?: FetchAdapter;
  document?: Document;
  clock?: Clock;
  // The deadline in ms, read per request, zero waiting forever.
  timeout: () => number;
  // The owner of every leave, the one the assets and the chunks share.
  leaves: Leaves;
  // Told of each mutation as it starts, its outcome through the returned function.
  mutation: (act: Act | undefined) => ((outcome: Outcome) => void) | undefined;
  fire: Fire;
  onEnvelope: EnvelopeHandler;
  version: () => string;
  csrf: CsrfSource;
  // The dirty counter read at fetch time, threaded to apply with the response.
  dirtySnapshot: () => number;
  // Harness seam: invalidates in-flight work when the owning runtime is rebuilt. Every
  // read of it is a TEST statement, so no shipped bundle carries the check.
  active?: () => boolean;
  // The ring that drops the stream event of an own mutation, told the X-Next-Request-Id of
  // each one. A mutation with no reply may still have committed, so its echo must refresh.
  echo: Pick<Sse, "remember" | "forget">;
  // A string is why a request the server received got no reply, undefined means fetch.
  tunnel: (
    target: string,
    init: RequestInit,
    csrf?: string,
  ) => Promise<Reply | string | undefined> | undefined;
  // The pages on screen, which name the page, the host and the zones of an element.
  layers: () => Pick<LayerStack, "resolveZone" | "showing" | "urlFor" | "hostFor">;
  reader: () => StreamReader | undefined;
  // The jitter source of the overload backoff.
  random?: () => number;
}

// The lock identity of a mutation, the page, the action and the instance of the form
// posting it, so the rows of a repeated form, and one form on two pages, post side by
// side. A space appears in no part.
const lockOf = ({ uid, key, from }: Pick<WireRequest, "uid" | "key" | "from">) =>
  screenKey(from, `${uid} ${key ?? ""}`);

// The merge a request asks for, its header named in any case as the server reads it. Not
// read through Headers, which throws on a name the send is yet to report.
const mergeOf = (headers: Record<string, string> = {}): string | undefined =>
  Object.entries(headers).find(
    ([name]) => name.toLowerCase() === HEADER_MERGE.toLowerCase(),
  )?.[1];

// The hold a request has on its queue or on a zone. lose gives up one zone, or the whole
// request when none is named, and path is where the page of the zone was as it left.
interface Claim {
  lose: (zone?: string) => void;
  path?: string | undefined;
}

/** The page an answer belongs to, read as its request leaves. */
type Sender = Pick<EnvelopeOptions, "page" | "owner" | "pages">;

/** Shapes requests, classifies responses, and queues them per target. */
export class Wire {
  readonly #deps: WireDeps;
  readonly #fetch: FetchAdapter;
  readonly #document: Document;
  readonly #clock: Clock;
  readonly #active: () => boolean;
  readonly #random: () => number;

  // The newest request of each named queue and of each zone of each page on screen. Only
  // what is in flight stays, so a key goes once its request settles or is aborted.
  readonly #claims = new Map<string | Element, Claim>();
  readonly #busy = new Map<string, ((go: boolean) => void)[]>();
  readonly #parseHooks = new Map<string, ParseHook>();
  // Every abortable request in flight with the elements it fills, and with its boundaries
  // and the pages of its zones, so a sweep can stop the ones left orphaned.
  readonly #fills = new Map<AbortController, [fills: Element[], places: Element[]]>();
  // The overload breaker per origin, open until its time, struck once per overload in a
  // row. Every request reports its answer here and every background or speculative one
  // holds back while it is open.
  readonly #breakers = new Map<string, [until: number, strikes: number]>();
  // The number of the last send of each form that is over, as a refresh may replace the one
  // its markup shows. It goes out again without an answer, or while the answered one leaves.
  readonly #sent = new Map<
    string | undefined,
    [number: string, act?: Act | undefined]
  >();
  // The numbers with an answer, so a form that still shows one draws the next. One drawn
  // here goes with its send instead, as no markup shows it and a page left open draws many.
  readonly #spent = new Set<string | undefined>();
  /** Harness seam, absent from the shipped bundles: abort everything, drop all state. */
  declare _reset: () => void;

  constructor(deps: WireDeps) {
    this.#deps = deps;
    this.#fetch = deps.fetch ?? defaultFetch();
    this.#document = deps.document ?? document;
    this.#clock = deps.clock ?? defaultClock();
    TEST: this.#active = deps.active ?? (() => true);
    this.#random = deps.random ?? (() => Math.random());
    TEST: this._reset = () => {
      for (const controller of this.#fills.keys()) controller.abort();
      for (const waiters of this.#busy.values())
        for (const resume of waiters.splice(0)) resume(false);
      this.#busy.clear();
      this.#parseHooks.clear();
      this.#breakers.clear();
      this.#sent.clear();
      this.#spent.clear();
    };
  }

  /**
   * Register a parse-hook per content-type. The hook reads the body before
   * classification, so a foreign wire format never reaches navigation.
   */
  parseHook(contentType: string, hook: ParseHook): void {
    this.#parseHooks.set(contentType, hook);
  }

  /** Decode an SSE envelope with the hook registered for its protocol content type. */
  parseStream(contentType: string, body: string): unknown {
    const baseType = contentType.replace(/;.*$/, "").trim();
    const hook = this.#parseHooks.get(baseType);
    const response = new Response(body, { headers: { "content-type": baseType } });
    return hook ? hook(response, body) : JSON.parse(body);
  }

  /** Whether a mutation of the same action and form instance is still in flight. */
  locked(request: Pick<WireRequest, "uid" | "key" | "from">): boolean {
    return this.#busy.has(lockOf(request));
  }

  /**
   * Abort the in-flight request on a named queue without starting a new one, so a form
   * submit can cancel its own inline validation and a late reply to it is dropped.
   */
  abort(queue: string | Element): void {
    this.#claims.get(queue)?.lose();
  }

  /**
   * Abort every queued request whose targets have all left the document, or root with it.
   *
   * A navigation that replaced a zone or a closed layer frees the server slot the answer
   * holds. For a layer the page of a zone counts, as a patch may have replaced the zone
   * of another one. A mutation queues nowhere and goes on.
   */
  sweep(root?: Element): void {
    for (const [controller, targets] of this.#fills) {
      const held = targets[root ? 1 : 0];
      if (held.length && held.every((el) => !el.isConnected || root?.contains(el)))
        controller.abort();
    }
  }

  /**
   * The ms a request to the origin of url holds back, the open overload window or the
   * jittered exponential backoff of a retry attempt, whichever is longer.
   */
  backoff(url: string, attempt = 0): number {
    const origin = asUrl(url, this.#document.baseURI)?.origin ?? "";
    const open = (this.#breakers.get(origin)?.[0] ?? 0) - this.#clock.now();
    return Math.max(open, attempt && this.#jitter(attempt), 0);
  }

  #jitter(attempt: number): number {
    const ceiling = Math.min(BACKOFF_MS * 2 ** (attempt - 1), BACKOFF_CAP_MS);
    return (ceiling * (1 + this.#random())) / 2;
  }

  // An overload opens the breaker for its Retry-After or the next backoff. An answer
  // under 500 closes it once the window is over, as one inside it was sent before.
  #report(target: string, { status, headers }: Response): void {
    const origin = new URL(target).origin;
    const now = this.#clock.now();
    const [until = 0, strikes = 0] = this.#breakers.get(origin) ?? [];
    if (status === 429 || status === 503) {
      // Retry-After in delta seconds or as an HTTP date, the backoff when unusable.
      const raw = headers.get("Retry-After");
      const after = !raw?.trim()
        ? NaN
        : isFinite(+raw)
          ? +raw * 1000
          : Date.parse(raw) - now;
      const ms = Math.min(
        after >= 0 ? after : this.#jitter(strikes + 1),
        BACKOFF_CAP_MS,
      );
      this.#breakers.set(origin, [now + ms, strikes + 1]);
    } else if (status < 500 && until <= now) this.#breakers.delete(origin);
  }

  /**
   * Send one GET whose answer the caller reads itself, the router and the prefetch.
   *
   * It shares the shaping, the before-request event and the overload breaker of every
   * other request, and the caller's signal carries the deadline it armed through arm.
   */
  async exchange(
    url: string,
    { signal, kind, headers, zone, speculative, plain, redirect }: Exchange,
  ): Promise<Response> {
    const target = sameOrigin(url, this.#document);
    if (!target) throw new TypeError("cross-origin request refused");
    if (speculative && this.backoff(target)) throw new Error("origin overloaded");
    this.#before(url, "GET", kind, { zone });
    const response = await bounded(
      this.#fetch(target, {
        signal,
        mode: "same-origin",
        ...(redirect && { redirect }),
        ...(plain ? {} : { headers: this.#headers({ headers, zone }, "GET") }),
      }),
      signal,
    );
    this.#report(target, response);
    return response;
  }

  #before(
    url: string,
    method: string,
    kind: RequestKind,
    intent: Record<string, string | undefined>,
    targets: Element[] = [],
  ): void {
    this.#deps.fire("partial:before-request", { url, method, kind, intent, targets });
  }

  /** Shape, queue or lock, send, and classify a single request. */
  async fetch(request: WireRequest): Promise<Outcome> {
    const safe =
      !!request.abortable || SAFE_METHODS.has((request.method ?? "GET").toUpperCase());
    // What no visitor started takes no turn, so it never leads the page.
    const act = (safe ? request.turn : !request.background)
      ? this.#deps.leaves.act()
      : undefined;
    const done = safe ? undefined : this.#deps.mutation(act);
    let outcome = none("error");
    try {
      outcome = await this.#settle(request, (zones) => this.#send(request, zones, act));
      return outcome;
    } finally {
      // The caches go before the act ends, so what waited for it reads none of them.
      done?.(outcome);
      act?.end();
    }
  }

  /** Fail a request whose url parses as no URL, as one off this origin fails. */
  refuse(request: Unsent): Promise<Outcome> {
    return this.#settle(request, (zones) =>
      this.#refuse(zones, request.url, "invalid URL"),
    );
  }

  async #settle(
    request: Unsent,
    run: (zones: string[]) => Outcome | Promise<Outcome>,
  ): Promise<Outcome> {
    const zones = zonesOf(request);
    const boundaries = (request.boundaries ?? []).flatMap(
      (el) => el.getAttribute(ATTR_BOUNDARY) ?? [],
    );
    let status: Outcome["status"] = "error";
    try {
      const outcome = await run(zones);
      status = outcome.status;
      boundaries.push(...(outcome.boundaries ?? []));
      return outcome;
    } finally {
      this.#settled({ zones, boundaries, status });
    }
  }

  #settled(detail: Settled): void {
    TEST: if (!this.#active()) return;
    this.#deps.fire("partial:settled", { ...detail });
  }

  #refuse(zones: string[], url: string, reason: string): Outcome {
    return this.#fail(zones, { kind: "network", url, error: new Error(reason) });
  }

  async #send(request: WireRequest, zones: string[], act?: Act): Promise<Outcome> {
    TEST: if (!this.#active()) return none("dropped");
    const target = sameOrigin(request.url, this.#document);
    if (!target)
      return this.#refuse(zones, request.url, "cross-origin request refused");
    const method = (request.method ?? "GET").toUpperCase();
    const safe = SAFE_METHODS.has(method);
    const lock = lockOf(request);
    const { from } = request;
    const layers = this.#deps.layers();
    const reads = safe && request.zone;
    // Read now, so the reply of a submit closes the layer it came from.
    const page = from ? pageOf(from) : reads ? layers.showing(request.url) : undefined;
    const owner = reads
      ? pageKey(request.url, this.#document)
      : from && layers.urlFor(from);
    const host = from && layers.hostFor(from);
    // The page of each zone, found once. A layer opened or closed later, a filter that
    // moved the URL, or a replaced zone element changes none of it. An address names its
    // page and no other one, as an element of a closed layer does for a zone that layer
    // held. Any other element says where the search starts, and a zone found nowhere stays
    // open, as the answer may bring it.
    const pages = new Map<string, Element>();
    const locate = (): void => {
      for (const zone of zones) {
        const at =
          page &&
          !(from && (page.isConnected || !page.querySelector(holding(ATTR_ZONE, zone))))
            ? page
            : layers.resolveZone(zone, page);
        if (at) pages.set(zone, pageOf(at));
      }
    };
    // Ahead of the lock for a request with a page, and past it for one that names none,
    // which is for whatever is on screen as it leaves.
    if (page) locate();
    // An abortable POST (inline validation) queues like a safe GET, taking no lock.
    const queued = safe || request.abortable;
    let unlock: (() => void) | undefined;
    // The number of an earlier send or of the markup, empty for one drawn here.
    let again: string | false | undefined;
    if (!queued && request.uid) {
      // A second submit is dropped while busy, so a double click sends one fetch.
      const busy = this.#busy.get(lock);
      if (busy) {
        if (!request.wait) return none("dropped");
        if (request.wait === "latest")
          for (const resume of busy.splice(0)) resume(false);
        if (!(await new Promise<boolean>((resume) => busy.push(resume))))
          return none("dropped");
        // Asked for before the one ahead of it ended, so it repeats no send.
        if (request.form) again = "";
      }
      TEST: if (!this.#active()) return none("dropped");
      const waiters = busy ?? [];
      this.#busy.set(lock, waiters);
      unlock = () => {
        const next = waiters.shift();
        if (next) next(true);
        else this.#busy.delete(lock);
      };
    }
    if (!page) locate();
    const { queue, background } = request;
    const entry = queued && (queue ?? request.zone) ? new AbortController() : undefined;
    const claiming = queued && !queue;
    const held = new Map<string, (fault?: string | null) => void>();
    // Give up one zone, or the whole request when none is named.
    const lose = (zone = ""): void => {
      held.get(zone)?.();
      held.delete(zone);
      if (!zone || !held.size) entry?.abort();
    };
    if (entry && queue) {
      const running = this.#claims.get(queue);
      if (background && running) return none("dropped");
      // Queued before a token wait, so a submit can still abort its own validation.
      running?.lose();
      this.#claims.set(queue, { lose });
    }
    const targets = [...(request.boundaries ?? [])];
    const release = markBusy(targets);
    const free = (fault?: string | null): void => {
      release(fault);
      for (const settle of held.values()) settle(fault);
      for (const [key, claim] of this.#claims)
        if (claim.lose === lose) this.#claims.delete(key);
      if (entry) this.#fills.delete(entry);
    };
    if (entry) this.#fills.set(entry, [targets, [...targets, ...pages.values()]]);
    entry?.signal.addEventListener("abort", () => free(), { once: true });
    let started = 0;
    const isCurrent = (zone?: string): boolean => {
      TEST: if (!this.#active()) return false;
      return (
        (!zone || held.has(zone)) &&
        !entry?.signal.aborted &&
        // A queue an element names is its own, so its answer goes with it, as that of an
        // inline validation does with a form a patch replaced or a layer took away.
        !(queue instanceof Element && !queue.isConnected) &&
        !request.boundaries?.some((el) => stamped(el) > started)
      );
    };
    let fault: string | null | undefined;
    let number: string | undefined;
    try {
      for (const zone of zones) {
        const at = pages.get(zone) ?? page;
        const key = screenKey(at, zone);
        const path = at && layers.urlFor(at).split("?")[0];
        const claim = claiming ? this.#claims.get(key) : undefined;
        // A tick yields to what fills the zone, unless the page has moved on since.
        if (background && claim && claim.path === path) continue;
        claim?.lose(zone);
        const el = layers.resolveZone(zone, at, true);
        if (el) targets.push(el);
        held.set(zone, markBusy([el], background));
        if (claiming) this.#claims.set(key, { lose, path });
      }
      if (!held.size && zones.length) return none("dropped");
      // A background GET waits out an overload in its queue, so the poll ticks that find
      // it still waiting are dropped and the poller backs off with the breaker. What a
      // mutation carries is sent at once, as its lock would hold back a submit.
      if (background && safe && this.backoff(target))
        try {
          await bounded(
            new Promise<void>((go) => this.#clock.setTimeout(go, this.backoff(target))),
            (entry ?? new AbortController()).signal,
          );
        } catch {
          return none("dropped");
        }
      if (!background) targets.forEach(stamp);
      started = now();
      let csrf = this.#deps.csrf.current();
      let outcome: Outcome | undefined;
      // A deferred token is fetched inside the lock, so a double submit fetches once.
      if (!safe && csrf?.token === undefined && csrf?.url) {
        const ensured = await this.#ensureCsrf();
        // Told apart by the header, as a DOMException is not an Error in every realm.
        if (ensured === null) outcome = none("error");
        else if ("header" in ensured) csrf = ensured;
        else {
          outcome = this.#fail(zones, {
            kind: "csrf",
            url: request.url,
            error: ensured,
          });
        }
      }
      // The server runs an action once per number. A form without the field stays so.
      const { body, form } = request;
      const shown = body instanceof FormData && body.get(NUMBER_FIELD);
      if (typeof shown === "string") {
        const [kept, last] = this.#sent.get(form) ?? [];
        // While the page leaves for the answer of a send, another press repeats that send.
        again ??=
          kept && (last?.going() || !this.#spent.has(kept))
            ? kept
            : !this.#spent.has(shown) && shown;
        // The numbers this send passed over repeat no later one either.
        if (!again) this.#spent.add(shown).add(kept);
        (body as FormData).set(NUMBER_FIELD, (number = again || uid()));
      }
      outcome ??= await this.#run(
        // A zone another request fills is not asked for, as its part would be dropped.
        held.size < zones.length
          ? { ...request, zone: [...held.keys()].join() }
          : request,
        zones,
        target,
        method,
        csrf,
        entry,
        isCurrent,
        { page, owner, pages },
        // A zone may be lost to another request or replaced while this one waited.
        targets.filter(
          (el) => el.isConnected && isCurrent(el.getAttribute(ATTR_ZONE) ?? ""),
        ),
        host,
        act,
      );
      fault = faultOf(outcome);
      // A failure without a status, as of the network, is below no number.
      const status = (outcome as { error?: { status?: unknown } }).error
        ?.status as number;
      if (number && form) {
        if (!act?.running && (fault === null || status < 500))
          if (again || act?.going()) this.#spent.add(number);
          else number = "";
        this.#sent.set(form, [number, act]);
      }
      return outcome;
    } finally {
      unlock?.();
      free(fault);
    }
  }

  // A token fetch that never answers fails on the deadline, so it frees the lock.
  // A missing token or the deadline answers the Error the csrf failure carries.
  async #ensureCsrf(): Promise<CsrfPayload | null | Error> {
    const controller = new AbortController();
    const disarm = this.arm(controller);
    try {
      const ensured = await bounded(
        this.#deps.csrf.ensure(controller.signal),
        controller.signal,
      );
      return ensured === null || ensured?.token !== undefined
        ? ensured
        : new Error("no CSRF token");
    } catch (error) {
      if (controller.signal.aborted) return controller.signal.reason as Error;
      throw error;
    } finally {
      disarm();
    }
  }

  /** Abort the controller with a TimeoutError once the deadline passes, zero never. */
  arm(controller: AbortController): () => void {
    const ms = this.#deps.timeout();
    const timer =
      ms > 0
        ? this.#clock.setTimeout(
            () => controller.abort(new DOMException("timed out", "TimeoutError")),
            ms,
          )
        : 0;
    return () => this.#clock.clearTimeout(timer);
  }

  async #run(
    request: WireRequest,
    zones: string[],
    target: string,
    method: string,
    csrf: CsrfPayload | undefined,
    entry: AbortController | undefined,
    isCurrent: (zone?: string) => boolean,
    sender: Sender,
    targets: Element[],
    host: string | undefined,
    act: Act | undefined,
  ): Promise<Outcome> {
    if (!isCurrent()) return none("dropped");
    // Snapshot the dirty counter before the request is sent. A field touched after
    // this point is dirty relative to the response it will receive.
    const snapshot = this.#deps.dirtySnapshot();
    const safe = SAFE_METHODS.has(method);
    const quiet = safe || request.abortable;
    this.#before(
      request.url,
      method,
      safe && !request.abortable ? "zone" : "action",
      { zone: request.zone, uid: request.uid, merge: mergeOf(request.headers) },
      targets,
    );
    // One signal ends the request on its deadline or a supersede, armed after a tunnel.
    const deadline = new AbortController();
    let disarm = (): void => undefined;
    // A before-request listener may already have aborted the queue.
    if (entry?.signal.aborted) deadline.abort();
    entry?.signal.addEventListener("abort", () => deadline.abort(), { once: true });
    // Inside the try, since a caller's header name can be invalid and an abort or a
    // dropped connection can reject the body read after the headers arrived.
    let own: string | undefined;
    try {
      const headers = this.#headers(request, method, csrf);
      if (!quiet) {
        // A true mutation carries a ring id so the SSE bridge suppresses its own echo. An
        // id or an origin the caller names itself stays.
        if (!headers.has(HEADER_REQUEST_ID)) {
          headers.set(HEADER_REQUEST_ID, (own = uid()));
          this.#deps.echo.remember(own);
        }
        // Fired inside a layer, it names the page the server returns the visitor to.
        if (host && !headers.has(HEADER_ORIGIN)) headers.set(HEADER_ORIGIN, host);
      }
      const init: RequestInit = {
        method,
        headers,
        mode: "same-origin",
        signal: deadline.signal,
        // The page a boundary is redirected to never learns its token.
        ...(request.boundaries && { redirect: "manual" }),
        body: request.body ?? null,
      };
      const tunneled =
        request.transport === "any" && method === "POST"
          ? await bounded(
              Promise.resolve(this.#deps.tunnel(target, init, csrf?.header)),
              deadline.signal,
            )
          : undefined;
      if (typeof tunneled === "string" && !request.abortable) {
        if (own) this.#deps.echo.forget(own);
        const failed = this.#fail(zones, {
          kind: "undelivered",
          url: request.url,
          reason: tunneled,
        });
        if (tunneled === REFUSAL_HTTP_ONLY) this.#leave(zones, undefined, act);
        return failed;
      }
      disarm = this.arm(deadline);
      let reply = typeof tunneled === "object" ? tunneled : undefined;
      if (!reply) {
        const response = await bounded(
          request.send
            ? request.send(target, init, this.#fetch)
            : this.#fetch(target, init),
          deadline.signal,
        );
        reply = { response, url: response.url, redirected: response.redirected };
      }
      const { response, url } = reply;
      const opaque = response.type === "opaqueredirect";
      const redirected = opaque || reply.redirected;
      const where = url || target;
      this.#report(target, response);
      if (act) act.running = response.headers.get(HEADER_FORM) === FORM_RUNNING;
      // A safe-GET response that a newer request superseded is dropped unreported.
      if (!isCurrent()) return none("dropped");
      const navigates = !request.boundaries && (redirected || safe);
      // A 409 on a safe method means an asset version mismatch with an empty body. The
      // runtime then loads the current URL and nothing else.
      if (response.status === 409 && safe && navigates)
        return this.#leave(zones, where, act, true);
      const crashed = response.status >= 500;
      const baseType = mime(response);
      const hook = this.#parseHooks.get(baseType);
      const read = baseType === EVENT_STREAM ? this.#deps.reader() : undefined;
      // A mutation never navigates to its own endpoint, that would answer 405
      const foreign =
        !crashed && !hook && ((baseType !== CONTENT_TYPE && !read) || redirected);
      if (foreign && (redirected || (response.status < 400 && navigates))) {
        // An unfollowed redirect hides its target, so the page itself loads again.
        const away = opaque ? undefined : where;
        const left =
          request.navigate === false
            ? none("ok")
            : this.#leave(zones, away, act, quiet);
        // The outcome of a mutation says what the server answered, not when it leaves.
        return { ...(quiet ? left : none("ok")), location: away };
      }
      // A body the hook or JSON cannot parse, or an envelope apply rejects, is a parse
      // error rather than an unhandled rejection of a fire-and-forget fetch.
      const land: StreamTake["land"] = async (body, parse, inspect) => {
        if (act) act.over = says(response, ROUTER_CLEAR);
        let away: string | undefined;
        let refusal = false as boolean;
        try {
          const raw = parse();
          // An address that answers an envelope again may be left for once more.
          this.#deps.leaves.heal(where);
          const { envelope, ok, stale, nodes } = await this.#deps.onEnvelope(raw, {
            response,
            snapshot,
            key: request.key,
            ...sender,
            visit: (href, refused) => {
              away = href;
              refusal = refused;
              if (request.navigate === false) return;
              this.#leave(zones, href, act, refused || quiet);
            },
            // The page a mutation answers from another release owes the load, so the
            // visit the mutation stopped is asked for first.
            load: quiet ? act?.refuse : undefined,
            leads: act?.leads,
            zones,
            isCurrent,
            inspect,
          });
          if (stale) return none("dropped");
          nodes?.forEach(stamp);
          if (
            request.turn === "page" ||
            envelope.ops.some(({ op }) => op === "url" || op === "layer.open")
          )
            act?.land();
          const invalid = envelope.form?.valid === false;
          const error: PartialError | undefined =
            response.status < 400
              ? undefined
              : { kind: "http", status: response.status, body, zones };
          return {
            status: invalid ? "invalid" : error || refusal ? "error" : "ok",
            applied: ok,
            envelope,
            error,
            location: away,
            errors: invalid ? envelope.form.errors : undefined,
          };
        } catch (error) {
          return this.#fail(zones, { kind: "parse", body, error });
        }
      };
      if (read && !crashed)
        return await read(response, {
          signal: deadline.signal,
          open: () => {
            disarm();
            disarm = this.arm(deadline);
          },
          land,
        });
      const body = await response.text();
      if (!isCurrent()) return none("dropped");
      if (crashed || foreign) {
        const failed = this.#fail(zones, {
          kind: "http",
          status: response.status,
          body,
        });
        if (foreign && navigates) this.#leave(zones, where, act, true);
        return failed;
      }
      return await land(body, () => (hook ? hook(response, body) : JSON.parse(body)));
    } catch (error) {
      // A request past its deadline may have committed, so its echo must refresh too.
      const reason = deadline.signal.reason as Error | undefined;
      const late = reason?.name === "TimeoutError";
      // An AbortError means the request was superseded, so nothing is reported.
      if (
        !late &&
        ((error instanceof Error && error.name === "AbortError") ||
          entry?.signal.aborted)
      )
        return none("dropped");
      if (own) this.#deps.echo.forget(own);
      return this.#fail(
        zones,
        late
          ? { kind: "timeout", url: request.url, error: reason }
          : { kind: "network", error },
      );
    } finally {
      disarm();
    }
  }

  #fail(zones: string[], failure: PartialError): Outcome {
    const error = { ...failure, zones };
    this.#deps.fire("partial:error", error);
    return { ...none("error"), error };
  }

  // Leave for the action that asked for it, else on the page's own account. A page
  // that keeps replying with a non-envelope (login redirect, WAF stub, maintenance)
  // cannot loop, since a `defer="load"` trigger requests again on every page. The page
  // a load for this address produced fires a partial:error for it and stays in place.
  // What came instead of an answer, a refusal or the redirect of a GET, may loop too.
  #leave(zones: string[], href?: string, act?: Act, instead = false): Outcome {
    if (act && !instead) {
      act.leave(href);
      return none("ok");
    }
    let failed: Outcome | undefined;
    const settled = (act?.refuse ?? this.#deps.leaves.once)(
      href ?? bare(this.#document.URL),
      href,
      () => {
        const error = new Error("no envelope after a navigation");
        failed = this.#fail(zones, { kind: "network", error });
      },
    ) as boolean | undefined;
    return failed ?? none(settled ? "ok" : "dropped");
  }

  // Headers, not a plain record, so a caller writing a name in another case still
  // matches the runtime's header of that name and each header is set exactly once.
  #headers(
    request: {
      headers?: Record<string, string> | undefined;
      zone?: string | undefined;
    },
    method: string,
    csrf?: CsrfPayload,
  ): Headers {
    const headers = new Headers({
      [REQUEST_FLAG]: "1",
      [HEADER_ACCEPT]: method === "GET" && this.#deps.reader() ? STREAM_ACCEPT : ACCEPT,
      ...request.headers,
    });
    // The version comes from the init payload, so even the first request after a
    // deploy asserts the release the page was rendered by.
    const version = this.#deps.version();
    if (version) headers.set(HEADER_VERSION, version);
    headers.set(HEADER_PROTOCOL, `${PROTOCOL}`);
    if (request.zone) headers.set(HEADER_ZONE, request.zone);
    if (!SAFE_METHODS.has(method) && csrf?.token !== undefined)
      headers.set(csrf.header, csrf.token);
    return headers;
  }
}
