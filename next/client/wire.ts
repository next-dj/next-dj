// The fetch layer: intent headers, CSRF, response classification, per-target
// GET queues with latest-wins aborts, and the mutation lock per form instance.

import {
  ACCEPT,
  ATTR_BOUNDARY,
  CONTENT_TYPE,
  EVENT_STREAM,
  HEADER_ACCEPT,
  HEADER_IDEMPOTENCY,
  HEADER_ORIGIN,
  HEADER_PROTOCOL,
  HEADER_REQUEST_ID,
  HEADER_VERSION,
  HEADER_ZONE,
  PROTOCOL,
  REFUSAL_HTTP_ONLY,
  REQUEST_FLAG,
  ROUTER_CLEAR,
  STREAM_ACCEPT,
  asUrl,
  bare,
  bounded,
  markBusy,
  mime,
  newId,
  now,
  pageKey,
  pageOf,
  sameOrigin,
  says,
  screenKey,
  stamp,
  stamped,
} from "./protocol";
import type { PageUrl, PartialError, RequestKind, WireTransport } from "./protocol";
import { defaultClock, defaultFetch } from "./adapters";
import type { Applied, ApplyOptions, BeforeApply, Envelope } from "./apply";
import type { LayerStack } from "./layers";
import type { Act, Leaves } from "./leave";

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
  error?: PartialError;
  // Where the answer sent the visitor, whether or not the page left for it.
  location?: string | undefined;
  boundaries?: string[];
}

export const none = (status: Outcome["status"]): Outcome => ({
  status,
  applied: false,
});

export interface Settled {
  zones: string[];
  boundaries: string[];
  status: Outcome["status"];
}

function faultOf({ status, error }: Outcome): string | null | undefined {
  if (status === "dropped") return undefined;
  if (status !== "error") return null;
  return error?.kind === "timeout" || error?.kind === "network" ? error.kind : "error";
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
  cookie?: string;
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
export interface EnvelopeOptions {
  response: Response;
  // The dirty counter at fetch time, so a field touched later survives its response.
  snapshot: number;
  key: string | null | undefined;
  // The URL a safe zone GET fetched, or the page a mutation was submitted from.
  owner: string | undefined;
  // The page the request was sent from, absent for a caller that named none.
  page: Element | undefined;
  // The page each zone the request named was found on.
  pages: ReadonlyMap<string, Element>;
  visit: NonNullable<ApplyOptions["visit"]>;
  load: ApplyOptions["load"];
  leads: ApplyOptions["leads"];
  zones: string[];
  isCurrent: (zone?: string) => boolean;
  inspect?: ((detail: BeforeApply) => void) | undefined;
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
  dispatch: (event: string, detail: Record<string, unknown>) => void;
  onEnvelope: EnvelopeHandler;
  version: () => string;
  csrf: CsrfSource;
  // The dirty counter read at fetch time, threaded to apply with the response.
  dirtySnapshot: () => number;
  // Harness seam: invalidates in-flight work when the owning runtime is rebuilt. Every
  // read of it is a TEST statement, so no shipped bundle carries the check.
  active?: () => boolean;
  // Every mutating request stamps X-Next-Request-Id and reports it here so the
  // SSE echo ring drops the matching stream event.
  rememberRequestId: (id: string) => void;
  // A mutation with no reply may still have committed, so its echo must refresh.
  forgetRequestId: (id: string) => void;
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
  readonly #fetch: FetchAdapter;
  readonly #document: Document;
  readonly #clock: Clock;
  readonly #timeout: () => number;
  readonly #leaves: Leaves;
  readonly #mutation: WireDeps["mutation"];
  readonly #dispatch: (event: string, detail: Record<string, unknown>) => void;
  readonly #onEnvelope: EnvelopeHandler;
  readonly #version: () => string;
  readonly #csrf: CsrfSource;
  readonly #dirtySnapshot: () => number;
  readonly #active: () => boolean;
  readonly #rememberRequestId: (id: string) => void;
  readonly #forgetRequestId: (id: string) => void;
  readonly #tunnel: WireDeps["tunnel"];
  readonly #layers: WireDeps["layers"];
  readonly #reader: WireDeps["reader"];
  readonly #random: () => number;

  // The newest request of each named queue and of each zone of each page on screen. Only
  // what is in flight stays, so a key goes once its request settles or is aborted.
  readonly #claims = new Map<string | Element, Claim>();
  readonly #busy = new Map<string, ((go: boolean) => void)[]>();
  readonly #parseHooks = new Map<string, ParseHook>();
  // Every abortable request in flight with the elements it fills, so a sweep can stop the
  // ones left orphaned.
  readonly #fills = new Map<AbortController, Element[]>();
  // The overload breaker per origin, open until its time, struck once per overload in a
  // row. Every request reports its answer here and every background or speculative one
  // holds back while it is open.
  readonly #breakers = new Map<string, [until: number, strikes: number]>();
  /** Harness seam, absent from the shipped bundles: abort everything, drop all state. */
  declare _reset: () => void;

  constructor(deps: WireDeps) {
    this.#fetch = deps.fetch ?? defaultFetch();
    this.#document = deps.document ?? document;
    this.#clock = deps.clock ?? defaultClock();
    this.#timeout = deps.timeout;
    this.#leaves = deps.leaves;
    this.#mutation = deps.mutation;
    this.#dispatch = deps.dispatch;
    this.#onEnvelope = deps.onEnvelope;
    this.#version = deps.version;
    this.#csrf = deps.csrf;
    this.#dirtySnapshot = deps.dirtySnapshot;
    TEST: this.#active = deps.active ?? (() => true);
    this.#rememberRequestId = deps.rememberRequestId;
    this.#forgetRequestId = deps.forgetRequestId;
    this.#tunnel = deps.tunnel;
    this.#layers = deps.layers;
    this.#reader = deps.reader;
    this.#random = deps.random ?? (() => Math.random());
    TEST: this._reset = () => {
      for (const controller of this.#fills.keys()) controller.abort();
      for (const waiters of this.#busy.values())
        for (const resume of waiters.splice(0)) resume(false);
      this.#busy.clear();
      this.#parseHooks.clear();
      this.#breakers.clear();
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
    return hook === undefined ? JSON.parse(body) : hook(response, body);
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
   * Abort every queued request whose targets have all left the document or sit in root.
   *
   * A closed layer or a navigation that replaced a zone frees the server slot the answer
   * holds. A mutation queues nowhere and goes on.
   */
  sweep(root?: Element): void {
    for (const [controller, fills] of this.#fills)
      if (fills.length && fills.every((el) => !el.isConnected || root?.contains(el)))
        controller.abort();
  }

  /**
   * The ms a request to the origin of url holds back, the open overload window or the
   * jittered exponential backoff of a retry attempt, whichever is longer.
   */
  backoff(url: string, attempt = 0): number {
    const origin = asUrl(url, this.#document.baseURI)?.origin ?? "";
    const open = (this.#breakers.get(origin)?.[0] ?? 0) - this.#clock.now();
    return Math.max(open, attempt > 0 ? this.#jitter(attempt) : 0, 0);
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
    if (target === undefined) throw new TypeError("cross-origin request refused");
    if (speculative && this.backoff(target) > 0) throw new Error("origin overloaded");
    this.#before(url, "GET", kind, zone);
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
    zone?: string,
    uid?: string,
  ): void {
    this.#dispatch("partial:before-request", {
      url,
      method,
      kind,
      intent: { zone, uid },
    });
  }

  /** Shape, queue or lock, send, and classify a single request. */
  async fetch(request: WireRequest): Promise<Outcome> {
    const safe =
      request.abortable === true ||
      SAFE_METHODS.has((request.method ?? "GET").toUpperCase());
    // What no visitor started takes no turn, so it never leads the page.
    const act = (safe ? request.turn : !request.background)
      ? this.#leaves.act()
      : undefined;
    const done = safe ? undefined : this.#mutation(act);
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
    this.#dispatch("partial:settled", { ...detail });
  }

  #refuse(zones: string[], url: string, reason: string): Outcome {
    return this.#fail(zones, { kind: "network", url, error: new Error(reason) });
  }

  async #send(request: WireRequest, zones: string[], act?: Act): Promise<Outcome> {
    TEST: if (!this.#active()) return none("dropped");
    const target = sameOrigin(request.url, this.#document);
    if (target === undefined)
      return this.#refuse(zones, request.url, "cross-origin request refused");
    const method = (request.method ?? "GET").toUpperCase();
    const safe = SAFE_METHODS.has(method);
    const lock = lockOf(request);
    const { from } = request;
    const layers = this.#layers();
    const reads = safe && request.zone !== undefined;
    // Read now, so the reply of a submit closes the layer it came from.
    const page = from ? pageOf(from) : reads ? layers.showing(request.url) : undefined;
    const owner = reads
      ? pageKey(request.url, this.#document)
      : from && layers.urlFor(from);
    const host = from && layers.hostFor(from);
    // An abortable POST (inline validation) queues like a safe GET, taking no lock.
    let unlock: (() => void) | undefined;
    if (!safe && !request.abortable && request.uid !== undefined) {
      // A second submit is dropped while busy, so a double click sends one fetch.
      const busy = this.#busy.get(lock);
      if (busy) {
        if (!request.wait) return none("dropped");
        if (request.wait === "latest")
          for (const resume of busy.splice(0)) resume(false);
        if (!(await new Promise<boolean>((resume) => busy.push(resume))))
          return none("dropped");
      }
      TEST: if (!this.#active()) return none("dropped");
      const waiters = busy ?? [];
      if (!busy) this.#busy.set(lock, waiters);
      unlock = () => {
        const next = waiters.shift();
        if (next) next(true);
        else this.#busy.delete(lock);
      };
    }
    const { queue } = request;
    const background = request.background === true;
    const queued = safe || request.abortable === true;
    const entry =
      queued && (queue ?? request.zone) !== undefined
        ? new AbortController()
        : undefined;
    const claiming = queued && queue === undefined;
    // An address names its page and no other one, an element where the search starts.
    const exact = !from;
    // The page of each zone, found once as the request leaves. A layer opened or closed
    // later, a filter that moved the URL, or a replaced zone element changes none of it.
    const pages = new Map<string, Element>();
    const held = new Map<string, (fault?: string | null) => void>();
    // Give up one zone, or the whole request when none is named.
    const lose = (zone = ""): void => {
      held.get(zone)?.();
      held.delete(zone);
      if (!zone || held.size === 0) entry?.abort();
    };
    if (entry && queue !== undefined) {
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
    if (entry) this.#fills.set(entry, targets);
    entry?.signal.addEventListener("abort", () => free(), { once: true });
    let started = 0;
    const isCurrent = (zone?: string): boolean => {
      TEST: if (!this.#active()) return false;
      return (
        (zone === undefined || held.has(zone)) &&
        entry?.signal.aborted !== true &&
        // A queue an element names is its own, so its answer goes with it, as that of an
        // inline validation does with a form a patch replaced or a layer took away.
        !(queue instanceof Element && !queue.isConnected) &&
        !request.boundaries?.some((el) => stamped(el) > started)
      );
    };
    let fault: string | null | undefined;
    try {
      for (const zone of zones) {
        const el = layers.resolveZone(zone, this.#document, page, exact);
        const at = el ?? page;
        // A zone found nowhere stays open, as the answer may bring it.
        if (at && (el || exact)) pages.set(zone, pageOf(at));
        const key = screenKey(at, zone);
        const path = at && layers.urlFor(at).split("?")[0];
        const claim = claiming ? this.#claims.get(key) : undefined;
        // A tick yields to what fills the zone, unless the page has moved on since.
        if (background && claim && claim.path === path) continue;
        claim?.lose(zone);
        if (el !== null) targets.push(el);
        held.set(zone, markBusy([el], background));
        if (claiming) this.#claims.set(key, { lose, path });
      }
      if (held.size === 0 && zones.length > 0) return none("dropped");
      // A background GET waits out an overload in its queue, so the poll ticks that find
      // it still waiting are dropped and the poller backs off with the breaker. What a
      // mutation carries is sent at once, as its lock would hold back a submit.
      if (background && safe && this.backoff(target) > 0)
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
      let csrf = this.#csrf.current();
      let outcome: Outcome | undefined;
      // A deferred token is fetched inside the lock, so a double submit fetches once.
      if (!safe && csrf?.token === undefined && csrf?.url !== undefined) {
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
      outcome ??= await this.#run(
        request,
        zones,
        target,
        method,
        csrf,
        entry,
        isCurrent,
        { page, owner, pages },
        host,
        act,
      );
      fault = faultOf(outcome);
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
        this.#csrf.ensure(controller.signal),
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
    const ms = this.#timeout();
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
    host: string | undefined,
    act: Act | undefined,
  ): Promise<Outcome> {
    if (!isCurrent()) return none("dropped");
    // Snapshot the dirty counter before the request is sent. A field touched after
    // this point is dirty relative to the response it will receive.
    const snapshot = this.#dirtySnapshot();
    const safe = SAFE_METHODS.has(method);
    const quiet = safe || request.abortable === true;
    this.#before(
      request.url,
      method,
      safe && request.abortable !== true ? "zone" : "action",
      request.zone,
      request.uid,
    );
    // One signal ends the request on its deadline or a supersede, armed after a tunnel.
    const deadline = new AbortController();
    let disarm = (): void => undefined;
    // A before-request listener may already have aborted the queue.
    if (entry?.signal.aborted === true) deadline.abort();
    entry?.signal.addEventListener("abort", () => deadline.abort(), { once: true });
    // Inside the try, since a caller's header name can be invalid and an abort or a
    // dropped connection can reject the body read after the headers arrived.
    let own: string | undefined;
    try {
      const headers = this.#headers(request, method, csrf);
      // What the caller names itself stays.
      const give = (name: string, value: string | undefined): string | undefined => {
        if (value === undefined || headers.has(name)) return;
        headers.set(name, value);
        return value;
      };
      if (!quiet) {
        // A true mutation carries a ring id so the SSE bridge suppresses its own echo.
        own = give(HEADER_REQUEST_ID, newId());
        if (own !== undefined) this.#rememberRequestId(own);
        // The server runs an action once however often the transport resends its key.
        if (request.uid !== undefined) give(HEADER_IDEMPOTENCY, newId());
        // Fired inside a layer, it names the page the server returns the visitor to.
        give(HEADER_ORIGIN, host);
      }
      const init: RequestInit = {
        method,
        headers,
        mode: "same-origin",
        signal: deadline.signal,
        // The page a boundary is redirected to never learns its token.
        ...(request.boundaries && { redirect: "manual" }),
        ...(request.body !== undefined && { body: request.body }),
      };
      const tunneled =
        request.transport === "any" && method === "POST"
          ? await bounded(
              Promise.resolve(this.#tunnel(target, init, csrf?.header)),
              deadline.signal,
            )
          : undefined;
      if (typeof tunneled === "string" && request.abortable !== true) {
        if (own !== undefined) this.#forgetRequestId(own);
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
      if (reply === undefined) {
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
      // A safe-GET response that a newer request superseded is dropped unreported.
      if (!isCurrent()) return none("dropped");
      const navigates = request.boundaries === undefined && (redirected || safe);
      // A 409 on a safe method means an asset version mismatch with an empty body. The
      // runtime then loads the current URL and nothing else.
      if (response.status === 409 && safe && navigates)
        return this.#leave(zones, where, act, true);
      const crashed = response.status >= 500;
      const baseType = mime(response);
      const hook = this.#parseHooks.get(baseType);
      const read = baseType === EVENT_STREAM ? this.#reader() : undefined;
      // A mutation never navigates to its own endpoint, that would answer 405
      const foreign =
        !crashed &&
        hook === undefined &&
        ((baseType !== CONTENT_TYPE && read === undefined) || redirected);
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
          this.#leaves.heal(where);
          const { envelope, ok, stale, nodes } = await this.#onEnvelope(raw, {
            response,
            snapshot,
            key: request.key,
            ...sender,
            visit: (href, refused) => {
              away = href;
              refusal = refused;
              if (request.navigate === false) return;
              this.#leave(zones, href, act, quiet || refused);
            },
            // The page a mutation answers from another release owes the load, so the
            // visit the mutation stopped is asked for first.
            load: quiet ? act?.refuse : undefined,
            leads: act?.leads,
            zones,
            isCurrent,
            inspect,
          });
          if (stale === true) return none("dropped");
          nodes?.forEach(stamp);
          if (
            request.turn === "page" ||
            envelope.ops.some(({ op }) => op === "url" || op === "layer.open")
          )
            act?.land();
          const invalid = envelope.form?.valid === false;
          return {
            status: invalid
              ? "invalid"
              : response.status < 400 && !refusal
                ? "ok"
                : "error",
            applied: ok,
            envelope,
            location: away,
            errors: invalid ? envelope.form.errors : undefined,
          };
        } catch (error) {
          return this.#fail(zones, { kind: "parse", body, error });
        }
      };
      if (read !== undefined && !crashed)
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
      return await land(body, () =>
        hook !== undefined ? hook(response, body) : JSON.parse(body),
      );
    } catch (error) {
      // A request past its deadline may have committed, so its echo must refresh too.
      const reason = deadline.signal.reason as Error | undefined;
      if (reason?.name === "TimeoutError") {
        if (own !== undefined) this.#forgetRequestId(own);
        return this.#fail(zones, { kind: "timeout", url: request.url, error: reason });
      }
      // An AbortError means the request was superseded, so nothing is reported.
      if (
        (error instanceof Error && error.name === "AbortError") ||
        entry?.signal.aborted === true
      )
        return none("dropped");
      if (own !== undefined) this.#forgetRequestId(own);
      return this.#fail(zones, { kind: "network", error });
    } finally {
      disarm();
    }
  }

  #fail(zones: string[], failure: PartialError): Outcome {
    const error = { ...failure, zones };
    this.#dispatch("partial:error", error);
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
    const settled = (act?.refuse ?? this.#leaves.once)(
      href ?? bare(this.#document.URL),
      href,
      () => {
        const error = new Error("no envelope after a navigation");
        failed = this.#fail(zones, { kind: "network", error });
      },
    ) as boolean | undefined;
    return failed ?? none(settled === true ? "ok" : "dropped");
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
      [HEADER_ACCEPT]: method === "GET" && this.#reader() ? STREAM_ACCEPT : ACCEPT,
      ...request.headers,
    });
    // The version comes from the init payload, so even the first request after a
    // deploy asserts the release the page was rendered by.
    const version = this.#version();
    if (version) headers.set(HEADER_VERSION, version);
    headers.set(HEADER_PROTOCOL, `${PROTOCOL}`);
    if (request.zone !== undefined) headers.set(HEADER_ZONE, request.zone);
    if (!SAFE_METHODS.has(method) && csrf?.token !== undefined)
      headers.set(csrf.header, csrf.token);
    return headers;
  }
}
