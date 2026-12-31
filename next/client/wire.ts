// The fetch layer: intent headers, CSRF, response classification, the ticket a request
// holds among the others, and the mutation lock per form instance.

import { createOrder } from "./order";
import type { Kind, Order, OrderDeps, Place, Ticket } from "./order";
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
  HEADER_REPEAT,
  HEADER_REQUEST_ID,
  HEADER_VERSION,
  HEADER_ZONE,
  MAX_PAUSE,
  NEVER,
  NUMBER_FIELD,
  ORIGIN_FIELD,
  PROTOCOL,
  REFUSAL_HTTP_ONLY,
  REQUEST_FLAG,
  ROUTER_CLEAR,
  STREAM_ACCEPT,
  addsRows,
  bare,
  bounded,
  faultOf,
  holding,
  listed,
  mime,
  none,
  pageKey,
  pageOf,
  sameOrigin,
  says,
  screenKey,
  uid,
  verdictOf,
} from "./protocol";
import type {
  Fire,
  Moment,
  PageUrl,
  PartialError,
  RequestKind,
  Verdict,
  WireTransport,
} from "./protocol";
import { defaultClock, defaultFetch } from "./adapters";
import type {
  Applied,
  ApplyOptions,
  AssetBridge,
  BeforeApply,
  Envelope,
} from "./apply";
import type { DirtyTracker } from "./dirty";
import type { LayerStack } from "./layers";
import type { Act, Leaves } from "./leave";
import type { Sse } from "./sse";
import { step } from "./state";

const SAFE_METHODS = new Set(["GET", "HEAD"]);
// The first backoff a breaker opens for without a Retry-After, doubled on each overload
// in a row, and the ceiling of it and of a Retry-After, which the backoff goes past.
const BACKOFF_MS = 1000;
const BACKOFF_CAP_MS = MAX_PAUSE * 1000;

const overloaded = ({ status }: Response): boolean => status === 429 || status === 503;

/** How one request ended, the value Next.partial.submit and Next.partial.fetch resolve. */
export interface Outcome {
  status: "ok" | "invalid" | "error" | "dropped";
  applied: boolean;
  errors?: Record<string, string[]> | undefined;
  envelope?: Envelope;
  // The failure, also of an envelope with a status from 400, which fires no event.
  error?: PartialError | undefined;
  // The address the answer sent the visitor to, whether or not the page left for it.
  location?: string | undefined;
  // Whether the page is on its way out for the answer, false where the answer asked for it
  // and the page stays, absent where it did not ask.
  leaving?: boolean | undefined;
  boundaries?: string[];
  // The zones a GET held to its end, absent once other requests took them all.
  zones?: string[];
}

export interface Settled {
  zones: string[];
  boundaries: string[];
  status: Outcome["status"];
}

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
  // The X-Next-Zone value, absent when the answer addresses the whole page. A GET that
  // replaces a zone of one page takes it from the older one, and one that adds rows to it
  // or runs in the background yields.
  zone?: string | undefined;
  // A queue and abort identity beside the zones of a GET. An inline validation names its
  // form, and the zone it declares is only sent as the header.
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
  // The action and the name of the form a submit posts, which tell it from every other one
  // however often its markup is replaced. The address is no part of it, as each button may
  // name its own. A script that posts fields of its own names none.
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

/** What a mutation is locked by. */
type Lock = Pick<WireRequest, "uid" | "key" | "from" | "form">;

/** What the runtime alone tells the wire beside a request, no part of the public one. */
export interface Errand {
  // Sends a background GET past a stream that still fills the zone, as a refresh does.
  past?: boolean;
  // Hears what the server said, by the moment the request left and the zones it kept, before
  // those are free, so what goes on next knows of it. One that yields is silent.
  done?: (verdict: Verdict, at: Moment, zones: string[]) => void;
  // Whether the page still asks for these rows, by the link that names them.
  still?: () => boolean;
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
}

export type EnvelopeHandler = (
  raw: unknown,
  options: EnvelopeOptions,
) => Promise<Applied>;

export interface StreamTake {
  // The place of the fills of the boundaries among the other answers, which hold for as
  // long as their reader says so.
  place: (live: () => boolean) => Place;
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

/** Why a request a socket took has no reply, though the server may have run it. */
export interface Unanswered {
  response?: undefined;
  reason: string;
  // Whether the server runs a numbered form once wherever its repeat lands.
  repeats?: boolean;
}

/** Carries a request over an open socket, undefined where fetch has to carry it. */
export type Tunnel = (
  target: string,
  init: RequestInit,
  csrf?: string,
) => Promise<Reply | Unanswered | undefined> | undefined;

/** Turns a foreign content-type body into a JSON-ish envelope before apply. */
export type ParseHook = (response: Response, body: string) => unknown;

/** Injected collaborators for a Wire, a platform one defaulting to its adapter. */
export interface WireDeps extends Pick<OrderDeps, "look"> {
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
  // Its counter is read at fetch time for the apply. It hears of each answered form.
  dirty: Pick<DirtyTracker, "snapshot" | "sent">;
  /** Load the page of the release a 409 names, false where the page stays. */
  renew: AssetBridge["renew"];
  // Harness seam: invalidates in-flight work when the owning runtime is rebuilt. Every
  // read of it is a TEST statement, so no shipped bundle carries the check.
  active?: () => boolean;
  // The ring that drops the stream event of an own mutation, told the X-Next-Request-Id of
  // each one. A mutation with no reply may still have committed, so its echo must refresh.
  echo: Pick<Sse, "remember" | "forget">;
  tunnel: Tunnel;
  // The pages on screen, which name the page, the host and the zones of an element.
  layers: () => Pick<LayerStack, "resolveZone" | "showing" | "urlFor" | "hostFor">;
  reader: () => StreamReader | undefined;
  // The jitter source of the overload backoff.
  random?: () => number;
}

// The lock identity of a mutation, the page and the form posting it, so the rows of a
// repeated form, and one form on two pages, post side by side. A script names the action
// and the key itself.
const lockOf = ({ uid, key, from, form }: Lock): string =>
  screenKey(from, form ?? [uid, key].join());

// The merge a request asks for, its header named in any case as the server reads it. Not
// read through Headers, which throws on a name the send is yet to report.
const mergeOf = (headers: Record<string, string> = {}): string | undefined =>
  Object.entries(headers).find(
    ([name]) => name.toLowerCase() === HEADER_MERGE.toLowerCase(),
  )?.[1];

/**
 * Tell what a request is, the one place that reads it from the shape of the request.
 *
 * An abortable POST changes nothing on the server. One that names zones and no queue asks
 * for them as a GET does, and any other one validates a form.
 */
export function kindOf(
  { boundaries, abortable, background, headers, queue, zone }: Omit<WireRequest, "url">,
  method: string,
): Kind {
  if (boundaries) return "part";
  if (!SAFE_METHODS.has(method)) {
    if (!abortable) return "act";
    if (queue || !zone) return "check";
  }
  if (addsRows(mergeOf(headers))) return "rows";
  return background ? "quiet" : "ask";
}

/**
 * Wait the ms a request holds back, and on while an answer opens a longer window meanwhile.
 *
 * True once nothing holds it back, false as the signal ends the wait.
 */
export async function waitOut(
  clock: Clock,
  backoff: (attempt?: number) => number,
  attempt?: number,
  signal?: AbortSignal,
): Promise<boolean> {
  for (let ms = backoff(attempt); ms > 0 && !signal?.aborted; ms = backoff())
    await new Promise<void>((go) => {
      const timer = clock.setTimeout(go, ms);
      const stop = (): void => go(clock.clearTimeout(timer));
      signal?.addEventListener("abort", stop, { once: true });
    });
  return !signal?.aborted;
}

/** The page an answer belongs to, read as its request leaves, and the element that sent it. */
type Sender = Pick<EnvelopeOptions, "page" | "owner" | "pages" | "from">;

/** One send of a request, with everything read of the page before it left. */
interface Leg {
  request: WireRequest;
  errand: Errand;
  method: string;
  kind: Kind;
  zones: string[];
  act: Act | undefined;
  target: string;
  csrf: CsrfPayload | undefined;
  ticket: Ticket;
  sender: Sender;
  host: string | undefined;
  // The number of a form, which the server runs once however often it is sent.
  number: string | undefined;
  // The dirty counter as the request was asked for.
  touched: number;
  // Set while nothing tells whether the server ran it. Its number then goes out again
  // and its echo, dropped as the page's own, is made up for.
  unknown: boolean;
}

/** Shapes requests, classifies responses, and orders them per target. */
export class Wire {
  /** What is in flight and what the zones on screen show. */
  readonly order: Order;
  readonly #deps: WireDeps;
  readonly #fetch: FetchAdapter;
  readonly #document: Document;
  readonly #clock: Clock;
  readonly #active: () => boolean;
  readonly #random: () => number;

  // When the request of each answer a caller reads itself has left.
  readonly #asked = new WeakMap<Response, Moment>();
  readonly #busy = new Map<string, ((go: boolean) => void)[]>();
  readonly #parseHooks = new Map<string, ParseHook>();
  // The overload breaker, open until its time, struck once per overload in a row. Every
  // request goes to the origin of the page and reports its answer here, and every background
  // or speculative one holds back while it is open.
  #until = 0;
  #strikes = 0;
  // The end of the pause a server named, which holds a stream back as well.
  #named = 0;
  // The number of the last send of each form that is over, as a refresh may replace the one
  // its markup shows. It goes out again without an answer, or while the answered one leaves.
  readonly #sent = new Map<string, [number: string, act?: Act | undefined]>();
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
    this.order = createOrder(deps);
    TEST: this._reset = () => {
      this.order._reset();
      for (const waiters of this.#busy.values())
        for (const resume of waiters.splice(0)) resume(false);
      this.#busy.clear();
      this.#parseHooks.clear();
      this.#until = this.#strikes = this.#named = 0;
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
  locked(request: Lock): boolean {
    return this.#busy.has(lockOf(request));
  }

  /** The time of the clock the pauses of the wire run on, for the spans of a stream. */
  now(): number {
    return this.#clock.now();
  }

  /** The moment the request of an answer of `exchange` left. */
  asked(answer: Response): Moment {
    return this.#asked.get(answer) ?? NEVER;
  }

  /** Wait out the backoff as waitOut does, false as the signal ends the wait. */
  calm(attempt?: number, signal?: AbortSignal): Promise<boolean> {
    return waitOut(this.#clock, (next) => this.backoff(next), attempt, signal);
  }

  /**
   * The ms a request holds back, the open overload window or the growing pause of a
   * retry attempt under its cap, whichever is longer.
   */
  backoff(attempt = 0, cap?: number): number {
    const open = this.#until - this.#clock.now();
    return Math.max(open, this.named(), attempt && this.grown(attempt, cap));
  }

  /** The ms left of the pause a server named, which holds back everyone on the page. */
  named(): number {
    return Math.max(this.#named - this.#clock.now(), 0);
  }

  /** The jittered exponential pause ahead of a retry attempt, no longer than cap. */
  grown(attempt: number, cap = BACKOFF_CAP_MS): number {
    const ceiling = Math.min(BACKOFF_MS * 2 ** (attempt - 1), cap);
    return (ceiling * (1 + this.#random())) / 2;
  }

  // The ms of a Retry-After, in delta seconds or as an HTTP date, zero when unusable.
  #after({ headers }: Response): number {
    const raw = headers.get("Retry-After") ?? "";
    const after = isFinite(+raw) ? +raw * 1000 : Date.parse(raw) - Date.now();
    return after > 0 ? Math.min(after, BACKOFF_CAP_MS) : 0;
  }

  /**
   * Hold every request of the page back for the ms an overload names, and return them.
   *
   * What the breaker adds stays with the requests that report, so no stream adds to it.
   */
  heed(response: Response): number | undefined {
    const after = overloaded(response) ? this.#after(response) : 0;
    if (after === 0) return undefined;
    this.#named = Math.max(this.#named, this.#clock.now() + after);
    return after;
  }

  // An overload opens the breaker for its Retry-After or the next backoff. An answer
  // under 500 closes it once the window is over, as one inside it was sent before.
  #report(response: Response): void {
    const now = this.#clock.now();
    const after = this.heed(response) ?? 0;
    // The jitter goes past a Retry-After too, so the tabs it sends away return apart.
    if (overloaded(response))
      this.#until = now + after + this.grown((this.#strikes += 1));
    else if (response.status < 500 && this.#until <= now)
      this.#until = this.#strikes = 0;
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
    if (speculative && this.backoff()) throw new Error("origin overloaded");
    this.#before(url, "GET", kind, { zone });
    const at = step();
    const response = await bounded(
      this.#fetch(target, {
        signal,
        mode: "same-origin",
        ...(redirect && { redirect }),
        ...(plain ? {} : { headers: this.#headers({ headers, zone }, "GET") }),
      }),
      signal,
    );
    this.#report(response);
    this.#asked.set(response, at);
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
  async fetch(request: WireRequest, errand: Errand = {}): Promise<Outcome> {
    const method = (request.method ?? "GET").toUpperCase();
    const kind = kindOf(request, method);
    const mutates = kind === "act";
    // What no visitor started takes no turn, so it never leads the page.
    const act = (mutates ? !request.background : request.turn)
      ? this.#deps.leaves.act()
      : undefined;
    const done = mutates ? this.#deps.mutation(act) : undefined;
    let outcome = none("error");
    try {
      outcome = await this.#settle(request, (zones) =>
        this.#send(request, errand, method, kind, zones, act),
      );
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
    let zones = listed(request.zone);
    const boundaries = (request.boundaries ?? []).flatMap(
      (el) => el.getAttribute(ATTR_BOUNDARY) ?? [],
    );
    let status: Outcome["status"] = "error";
    try {
      const outcome = await run(zones);
      status = outcome.status;
      zones = outcome.zones ?? zones;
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

  async #send(
    request: WireRequest,
    errand: Errand,
    method: string,
    kind: Kind,
    zones: string[],
    act: Act | undefined,
  ): Promise<Outcome> {
    const mutates = kind === "act";
    TEST: if (!this.#active()) return none("dropped");
    const target = sameOrigin(request.url, this.#document);
    if (!target)
      return this.#refuse(zones, request.url, "cross-origin request refused");
    const lock = lockOf(request);
    const { from, form } = request;
    // Read with the fields of a form, as a wait for the lock leaves time to type. A field
    // touched after this point is dirty relative to the answer.
    const touched = this.#deps.dirty.snapshot();
    const layers = this.#deps.layers();
    const safe = SAFE_METHODS.has(method);
    const zoned = safe && !!request.zone;
    // Read now, so the reply of a submit closes the layer it came from.
    const page = from ? pageOf(from) : zoned ? layers.showing(request.url) : undefined;
    const owner = zoned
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
    let unlock: (() => void) | undefined;
    // The number of an earlier send or of the markup, empty for one drawn here.
    let again: string | false | undefined;
    if (mutates && request.uid) {
      // A second submit is dropped while busy, so a double click sends one fetch.
      const busy = this.#busy.get(lock);
      if (busy) {
        if (!request.wait) return none("dropped");
        if (request.wait === "latest")
          for (const resume of busy.splice(0)) resume(false);
        if (!(await new Promise<boolean>((resume) => busy.push(resume))))
          return none("dropped");
        // Asked for before the one ahead of it ended, so it repeats no send.
        if (form) again = "";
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
    // Taken before a token wait, so a submit can still abort its own validation.
    const { past, done } = errand;
    const { queue, boundaries, turn } = request;
    const ticket = this.order.open({
      kind,
      queue,
      zones,
      pageFor: (zone) => pages.get(zone) ?? page,
      boundaries,
      turn,
      past,
    });
    if (!ticket) return none("dropped");
    let fault: string | null | undefined;
    let number: string | undefined;
    let outcome: Outcome | undefined;
    try {
      // A background GET waits out an overload in its queue, so the poll ticks that find
      // it still waiting are dropped and the poller backs off with the breaker. What a
      // mutation carries is sent at once, as its lock would hold back a submit.
      if (request.background && !mutates && this.backoff())
        if (!(await this.calm(0, ticket.signal))) return none("dropped");
      ticket.at = step();
      let csrf = this.#deps.csrf.current();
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
      const posted = request.body instanceof FormData ? request.body : undefined;
      const shown = posted?.get(NUMBER_FIELD);
      // The same form on another page is sent for that one.
      const own = [form, posted?.get(ORIGIN_FIELD) as string].join();
      if (typeof shown === "string") {
        const [kept, last] = this.#sent.get(own) ?? [];
        // While the page leaves for the answer of a send, another press repeats that send.
        again ??=
          kept && (last?.going() || !this.#spent.has(kept))
            ? kept
            : !this.#spent.has(shown) && shown;
        // The numbers this send passed over repeat no later one either.
        if (!again) this.#spent.add(shown).add(kept);
        posted?.set(NUMBER_FIELD, (number = again || uid()));
      }
      const asked = ticket.zones();
      const leg: Leg = {
        // A zone another request fills is not asked for, as its part would be dropped.
        request:
          asked.length < zones.length ? { ...request, zone: asked.join() } : request,
        errand,
        method,
        kind,
        zones,
        act,
        target,
        csrf,
        ticket,
        sender: { page, owner, pages, from },
        host,
        number,
        touched,
        unknown: true,
      };
      outcome ??= await this.#run(leg);
      fault = faultOf(outcome);
      const kept = ticket.zones();
      if (zoned && kept.length) outcome.zones = kept;
      if (number && form) {
        if (!leg.unknown)
          if (again || act?.going()) this.#spent.add(number);
          else number = "";
        this.#sent.set(own, [number, act]);
      }
      return outcome;
    } finally {
      unlock?.();
      done?.(verdictOf(outcome ?? none("dropped")), ticket.at, ticket.zones());
      ticket.end(fault);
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

  /**
   * Bring a built request to its answer over a socket or fetch, or tell why not.
   *
   * A form whose answer a socket lost goes out again as it is, marked as a repeat, and
   * waits for the copy that may still run. A validation is harmless and needs no mark.
   */
  async #deliver(
    leg: Leg,
    init: RequestInit & { headers: Headers },
    signal: AbortSignal,
  ): Promise<Reply | Unanswered> {
    const { request, target, csrf, number } = leg;
    const { transport, abortable, send } = request;
    const tunneled =
      transport === "any" && init.method === "POST"
        ? await bounded(
            Promise.resolve(this.#deps.tunnel(target, init, csrf?.header)),
            signal,
          )
        : undefined;
    if (tunneled?.response) return tunneled;
    const lost = abortable ? undefined : tunneled;
    leg.unknown = !!lost;
    if (lost && !(lost.repeats && number)) return lost;
    if (lost) init.headers.set(HEADER_REPEAT, "1");
    for (let attempt = 1; ; attempt += 1) {
      const response = await bounded(
        send ? send(target, init, this.#fetch) : this.#fetch(target, init),
        signal,
      );
      if (lost && response.status === 503) {
        // Nothing tells the server of the first copy now, so it runs no repeat.
        this.#report(response);
        return lost;
      }
      if (!lost || response.headers.get(HEADER_FORM) !== FORM_RUNNING)
        return { response, url: response.url, redirected: response.redirected };
      const ms = this.#after(response) || this.grown(attempt);
      await bounded(
        new Promise<void>((go) => void this.#clock.setTimeout(go, ms)),
        signal,
      );
    }
  }

  async #run(leg: Leg): Promise<Outcome> {
    const { request, errand, method, kind, zones, act, target, ticket, sender } = leg;
    const { signal } = ticket;
    const mutates = kind === "act";
    const isCurrent = (): boolean => {
      TEST: if (!this.#active()) return false;
      return ticket.live() && errand.still?.() !== false;
    };
    if (!isCurrent()) return none("dropped");
    const leave = (href: string | undefined, instead: boolean): Outcome =>
      request.navigate === false
        ? { ...none("ok"), leaving: false }
        : this.#leave(zones, href, act, instead);
    // Told as the server answers a form, ahead of whatever asks whether the page may go.
    const saved = (at = leg.touched): void => {
      if (mutates && request.from) this.#deps.dirty.sent(request.from, at);
    };
    this.#before(
      request.url,
      method,
      mutates || kind === "check" ? "action" : "zone",
      { zone: request.zone, uid: request.uid, merge: mergeOf(request.headers) },
      // A zone may be replaced while this one waited.
      ticket.targets().filter((el) => el.isConnected),
    );
    // One signal ends the request on its deadline or a supersede, whatever carries it.
    const deadline = new AbortController();
    let disarm = this.arm(deadline);
    // A before-request listener may already have aborted the queue.
    if (signal?.aborted) deadline.abort();
    signal?.addEventListener("abort", () => deadline.abort(), { once: true });
    // Inside the try, since a caller's header name can be invalid and an abort or a
    // dropped connection can reject the body read after the headers arrived.
    let own: string | undefined;
    try {
      const { host } = leg;
      const headers = this.#headers(request, method, leg.csrf);
      if (mutates) {
        // A true mutation carries a ring id so the SSE bridge suppresses its own echo. An
        // id or an origin the caller names itself stays.
        if (!headers.has(HEADER_REQUEST_ID)) {
          headers.set(HEADER_REQUEST_ID, (own = uid()));
          this.#deps.echo.remember(own);
        }
        // Fired inside a layer, it names the page the server returns the visitor to.
        if (host && !headers.has(HEADER_ORIGIN)) headers.set(HEADER_ORIGIN, host);
      }
      const init = {
        method,
        headers,
        mode: "same-origin",
        // Chromium sends one cacheable GET of an address at a time, so a slow component
        // would hold back every zone of its page. The server marks each answer so as well.
        cache: "no-store",
        signal: deadline.signal,
        // The page a boundary is redirected to never learns its token.
        ...(request.boundaries && { redirect: "manual" }),
        body: request.body ?? null,
      } satisfies RequestInit;
      const reply = await this.#deliver(leg, init, deadline.signal);
      if (!reply.response) {
        const { reason } = reply;
        const failed = this.#fail(zones, {
          kind: "undelivered",
          url: request.url,
          reason,
        });
        if (reason === REFUSAL_HTTP_ONLY) this.#leave(zones, undefined, act);
        return failed;
      }
      const { response, url } = reply;
      const opaque = response.type === "opaqueredirect";
      const redirected = opaque || reply.redirected;
      const where = url || target;
      // A prefetched body was asked for before the request that brings it.
      ticket.at = this.#asked.get(response) ?? ticket.at;
      this.#report(response);
      const formed = response.headers.get(HEADER_FORM);
      const running = formed === FORM_RUNNING;
      const crashed = response.status >= 500;
      // A server that broke or still runs an earlier send says nothing of the form, and
      // neither does a limiter or a proxy ahead of the forms of the copy a socket lost.
      leg.unknown = running || (!formed && (leg.unknown || crashed));
      // A safe-GET response that a newer request superseded is dropped unreported.
      if (!isCurrent()) return none("dropped");
      const safe = SAFE_METHODS.has(method);
      const navigates = kind !== "part" && (redirected || safe);
      // A 409 on a safe method means an asset version mismatch with an empty body. The
      // visitor goes to the URL they asked for, and the page loads for its release.
      if (response.status === 409 && safe && navigates) {
        const version = response.headers.get(HEADER_VERSION);
        if (version && !act) {
          const leaving = this.#deps.renew(version, zones);
          return { ...none(leaving ? "ok" : "error"), leaving, location: where };
        }
        if (version) this.#deps.leaves.later();
        return { ...this.#leave(zones, where, act, true), location: where };
      }
      const baseType = mime(response);
      const hook = this.#parseHooks.get(baseType);
      const read = baseType === EVENT_STREAM ? this.#deps.reader() : undefined;
      // A mutation never navigates to its own endpoint, that would answer 405
      const foreign =
        !crashed && !hook && ((baseType !== CONTENT_TYPE && !read) || redirected);
      if (foreign && (redirected || (response.status < 400 && navigates))) {
        // An unfollowed redirect hides its target, so the page itself loads again.
        const away = opaque ? undefined : where;
        saved();
        const left = leave(away, !mutates);
        // The outcome of a mutation says what the server answered, not when it leaves.
        const { leaving } = left;
        return { ...(mutates ? none("ok") : left), leaving, location: away };
      }
      // A body the hook or JSON cannot parse, or an envelope apply rejects, is a parse
      // error rather than an unhandled rejection of a fire-and-forget fetch.
      const land: StreamTake["land"] = async (body, parse, inspect) => {
        if (act) act.over = says(response, ROUTER_CLEAR);
        let away: string | undefined;
        let leaving: boolean | undefined;
        let refusal = false as boolean;
        try {
          const raw = parse();
          // An address that answers an envelope again may be left for once more.
          this.#deps.leaves.heal(where);
          saved();
          const landing = await this.#deps.onEnvelope(raw, {
            response,
            snapshot: leg.touched,
            key: request.key,
            ...sender,
            visit: (href, refused) => {
              away = href;
              refusal = refused;
              ({ leaving } = leave(href, refused || !mutates));
            },
            // The page a mutation answers from another release owes the load, so the
            // visit the mutation stopped is asked for first.
            load: mutates ? undefined : act?.refuse,
            leads: act?.leads,
            zones,
            inspect,
            place: ticket.place(isCurrent),
          });
          leg.unknown = running;
          if (landing.stale) return none("dropped");
          const { envelope } = landing;
          if (read) ticket.show();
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
          const status = invalid ? "invalid" : error || refusal ? "error" : "ok";
          // A refused form waits to be mended, unless no one sees that it was refused.
          if (landing.ok && status !== "ok") saved(-1);
          return {
            status,
            applied: landing.ok,
            envelope,
            error,
            location: away,
            leaving: landing.leaving ?? leaving,
            errors: invalid ? envelope.form.errors : undefined,
          };
        } catch (error) {
          leg.unknown = true;
          return this.#fail(zones, { kind: "parse", body, error });
        }
      };
      if (read && !crashed)
        return await read(response, {
          place: (live) => ticket.place(live, true),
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
        // Only a request of the visitor loads the page, and no load helps an overload.
        if (!foreign || !navigates || !act || response.status === 429) return failed;
        return { ...failed, leaving: leave(where, true).leaving, location: where };
      }
      return await land(body, () => (hook ? hook(response, body) : JSON.parse(body)));
    } catch (error) {
      // A request past its deadline may have committed, so its echo must refresh too.
      const reason = deadline.signal.reason as Error | undefined;
      const late = reason?.name === "TimeoutError";
      leg.unknown = true;
      // An AbortError means the request was superseded, so nothing is reported.
      if (
        !late &&
        ((error instanceof Error && error.name === "AbortError") || signal?.aborted)
      )
        return none("dropped");
      return this.#fail(
        zones,
        late
          ? { kind: "timeout", url: request.url, error: reason }
          : { kind: "network", error },
      );
    } finally {
      disarm();
      if (own && leg.unknown) this.#deps.echo.forget(own);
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
    if (act && !instead) return { ...none("ok"), leaving: act.leave(href) };
    const { leaves } = this.#deps;
    const cause = href ?? bare(this.#document.URL);
    let failed: Outcome | undefined;
    const looped = (): void => {
      const error = new Error("no envelope after a navigation");
      failed = this.#fail(zones, { kind: "network", error });
    };
    const leaving = act ? act.refuse(cause, href, looped) : !leaves.keeps(cause);
    const gone = !act && leaves.once(cause, href, looped);
    return { ...(failed ?? none(gone ? "ok" : "dropped")), leaving };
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
