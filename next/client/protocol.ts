// The shared wire vocabulary, the contract with the server that several runtime
// modules must agree on. Module-local constants stay in their module.

// A statement labelled TEST is a harness seam. The shipped build drops every such
// statement through esbuild's dropLabels, the unit build runs it as plain code.
declare global {
  /** The id every bundle of one build shares, a digest of the client sources. */
  const __BUILD__: string;
}

import {
  ATTR_ERROR,
  ATTR_STATE,
  ATTR_STREAMED,
  ATTR_ZONE,
  HEADER_ROUTER,
  MAX_POLL_MS,
  MERGE_APPEND,
  MERGE_PREPEND,
  MIN_POLL_MS,
} from "./protocol.gen";
import type { Outcome } from "./wire";

export * from "./protocol.gen";

/** The negotiation header a partial request stamps beside the generated ones. */
export const HEADER_ACCEPT = "Accept";

// The last 25 own request ids, matching the server-side echo window. Overflow is
// safe, since a dropped id only causes an extra refresh.
export const ECHO_LIMIT = 25;

// Parse a poll interval attribute. Only an all-digit value within the server bounds
// is accepted, so "5s" is rejected rather than read as 5.
export function pollInterval(raw: string | null): number | null {
  if (raw === null || !/^\d+$/.test(raw)) return null;
  const ms = Number(raw);
  return ms >= MIN_POLL_MS && ms <= MAX_POLL_MS ? ms : null;
}

/** The request deadline when the payload names none, long enough for a slow upload. */
export const REQUEST_TIMEOUT_MS = 30000;
/** The longest request deadline, the signed-32-bit timer ceiling. */
export const MAX_TIMEOUT_MS = 2147483647;

// Read the $timeout value in ms, zero turning it off and out of range the default.
export function requestTimeout(raw: unknown): number {
  return typeof raw === "number" && raw >= 0 && raw <= MAX_TIMEOUT_MS
    ? raw
    : REQUEST_TIMEOUT_MS;
}

// Settle with work or reject on abort, so even a transport ignoring the signal ends.
export function bounded<T>(work: Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise((resolve, reject) => {
    const stop = (): void =>
      reject(
        signal.reason instanceof Error
          ? signal.reason
          : new DOMException("aborted", "AbortError"),
      );
    if (signal.aborted) stop();
    signal.addEventListener("abort", stop, { once: true });
    work.then(resolve, reject).finally(() => signal.removeEventListener("abort", stop));
  });
}

/** The dev diagnostics, provided by next.dev.min.js once it loads for a $dev page. */
export interface Diagnostics {
  /** Report what the envelope boundary dropped from a raw wire envelope. */
  dropped(wire: Record<string, unknown>): void;
  /** Time one op under a user timing span and return the op's result. */
  timed(
    patch: { op: string; target?: unknown; zone?: unknown },
    run: () => boolean,
  ): boolean;
  /** Warn that a script was stripped from a patch aimed at the described address. */
  stripped(address: string | undefined): void;
  /** Tell that a refreshed zone is not on the page, so its refresh waits for it. */
  waits(zone: string): void;
  /** Warn that one node carries both data-next-key and id. */
  keyed: (el: Element) => void;
  /** Warn on hand-written trigger attributes and seeded values the runtime ignores. */
  attrs(root: ParentNode): void;
  /** Warn that an element fetch dropped, as the page loads no bundle that serves it. */
  unserved(el: Element): void;
  /** Show why a DEBUG server refused the token of a boundary, on it and in the console. */
  rejected(el: Element, detail: string): void;
}

/** The prefix every attribute of the protocol shares. */
export const ATTR_PREFIX = "data-next-";
/** The data-next-* attributes only the runtime reads, the shared ones generated. */
export const ATTR_STREAM = "data-next-stream";
export const ATTR_BUSY = "data-next-busy";
export const ATTR_ACCEPTED = "data-next-accepted";
export const ATTR_BATCH = "data-next-batch";
export const ATTR_DIALOG = "data-next-dialog";
export const ATTR_DISMISS = "data-next-dismiss";
export const ATTR_KEEP = "data-next-keep";
export const ATTR_MORPH_EVENTS = "data-next-morph-events";
export const ATTR_PENDING = "data-next-pending";
export const ATTR_NAVIGATING = "data-next-navigating";
export const ATTR_TOAST = "data-next-toast";
export const ATTR_TRANSITION = "data-next-transition";
/** A boundary still waiting for its content, a literal so a chunk drops ATTR_STATE. */
export const LOADING = "[data-next-state=loading]";

declare const ORDERED: unique symbol;

/** A place in the order of requests, answers and refreshes, never a time in ms. */
export type Moment = number & { readonly [ORDERED]: true };

/** The moment ahead of every other, of what was rendered with the document. */
export const NEVER = 0 as Moment;

let tick = 0;
const stamps = new WeakMap<Element, Moment>();
/** The next moment of the clock that orders requests, answers and refreshes. */
export const step = (): Moment => ++tick as Moment;
export const now = (): Moment => tick as Moment;
export const stamp = (el: Element): void => void stamps.set(el, step());
/** The last change of an element or around it, up to the node a morph passes over. */
export const stamped = (el: Element | null): Moment =>
  (el
    ? Math.max(
        stamps.get(el) ?? 0,
        el.hasAttribute(ATTR_KEEP) ? 0 : stamped(el.parentElement),
      )
    : 0) as Moment;

export const streaming = (doc: Document): boolean =>
  doc.querySelector(`[${ATTR_STREAMED}]`) !== null;

export function duration(raw: string | null | undefined): number | undefined {
  const match = /^(\d+)(m?s)?$/.exec(raw ?? "");
  return match ? Number(match[1]) * (match[2] === "s" ? 1000 : 1) : undefined;
}

type Hold = [count: number, state: string | null, error: string | null];

const holds = new WeakMap<Element, Hold>();

/** Write the state and the error of an element, null taking the attribute off. */
export function put(el: Element, state: string | null, error: string | null): void {
  if (state === null) el.removeAttribute(ATTR_STATE);
  else el.setAttribute(ATTR_STATE, state);
  if (error === null) el.removeAttribute(ATTR_ERROR);
  else el.setAttribute(ATTR_ERROR, error);
}

export const isBusy = (el: Element): boolean => holds.has(el);

/** The state and error of an element before a request marked it busy. */
export type Rest = readonly [state: string | null, error: string | null];

/** The resting state of a busy element, none while no request holds it. */
export function rested(el: Element): Rest | undefined {
  const held = holds.get(el);
  return held && [held[1], held[2]];
}

/** Put a resting state on a copy of a busy element, as the end of its request would. */
export function rest(copy: Element, resting: Rest): void {
  copy.removeAttribute(ATTR_BUSY);
  copy.removeAttribute("aria-busy");
  put(copy, ...resting);
}

export function markBusy(
  elements: readonly (Element | null)[],
  quiet?: boolean,
): (fault?: string | null) => void {
  const marked = elements.flatMap((el): [Element, Hold][] => {
    if (el === null) return [];
    let held = holds.get(el);
    if (held === undefined) {
      held = [0, el.getAttribute(ATTR_STATE), el.getAttribute(ATTR_ERROR)];
      holds.set(el, held);
      el.removeAttribute(ATTR_ERROR);
      if (held[1] !== null && held[1] !== "ready")
        el.setAttribute(ATTR_STATE, "loading");
    }
    held[0] += 1;
    el.setAttribute(ATTR_BUSY, "");
    if (!quiet) el.setAttribute("aria-busy", "true");
    return [[el, held]];
  });
  return (fault) => {
    for (const [el, held] of marked.splice(0)) {
      if ((held[0] -= 1) > 0) continue;
      holds.delete(el);
      el.removeAttribute(ATTR_BUSY);
      // A form whose submit is still pending stays busy to assistive technology.
      if (!el.hasAttribute(ATTR_PENDING)) el.removeAttribute("aria-busy");
      if (fault === undefined) put(el, held[1], held[2]);
      else {
        const kind = el.getAttribute(ATTR_ERROR) ?? fault;
        put(el, kind === null ? "ready" : "error", kind);
      }
    }
  };
}

/** What a partial:before-request names, so a listener tells an interaction from plumbing. */
export type RequestKind =
  | "zone"
  | "action"
  | "navigation"
  | "prefetch"
  | "routes"
  | "document";

/** The outcome of a request no envelope was applied for. */
export const none = (status: Outcome["status"]): Outcome => ({
  status,
  applied: false,
});

/** The error an outcome leaves on an element, null clears it and undefined keeps it. */
export function faultOf({ status, error }: Outcome): string | null | undefined {
  if (status === "dropped") return undefined;
  if (status !== "error") return null;
  return error?.kind === "timeout" || error?.kind === "network" ? error.kind : "error";
}

/**
 * Whether a request ended with no answer, so what sent it sends it again after a pause.
 *
 * A refusal is an answer, and so is one that asks the page to leave, even if it stays.
 */
export const unanswered = ({
  status,
  error,
  leaving,
}: Pick<Outcome, "status" | "error" | "leaving">): boolean =>
  leaving === undefined &&
  (status === "dropped" ||
    (status === "error" &&
      !(error?.kind === "http" && error.status < 500 && error.status !== 429)));

/** The transport a request may ride, `any` letting a POST go over the open socket. */
export type WireTransport = "http" | "any";

/** A partial:error, a discriminated union so a listener branches on kind. */
export type PartialError = (
  | { kind: "network"; url?: string; error: unknown }
  | { kind: "timeout"; url: string; error: unknown }
  | { kind: "http"; status: number; body: string }
  | { kind: "parse"; body: string; error: unknown }
  | { kind: "op"; op: string; target?: string; error: unknown }
  | { kind: "asset"; url?: string; error: unknown }
  | { kind: "csrf"; url?: string; error: unknown }
  | { kind: "undelivered"; url: string; reason: string }
  | { kind: "incomplete"; boundaries: string[] }
) & { zones?: string[] };

/** The discriminant of PartialError, aliased for listeners that switch on it. */
export type PartialErrorKind = PartialError["kind"];

/** Narrow an unknown JSON value to a plain object. */
export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Narrow an unknown JSON value to a string, or undefined. */
export function asString(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

/** The state of a history entry the runtime wrote, a navigation or a layer push. */
export interface Entry {
  next: 1;
  kind: string;
  key: string;
}

/** Build the state of an entry, the one shape the navigation and the router write. */
export const entry = (kind: string, key: string): Entry => ({ next: 1, kind, key });

/** The URL the page is on, pathname plus search, so a query survives a re-GET. */
export function currentUrl(doc: Document): string {
  return doc.location.pathname + doc.location.search;
}

/** Parse `url` against `base`, undefined for a string that parses as no URL. */
export function asUrl(url: string, base?: string): URL | undefined {
  try {
    return new URL(url, base);
  } catch {
    return undefined;
  }
}

declare const RESOLVED: unique symbol;

/**
 * A URL resolved once against the page it was read on, absolute with its fragment.
 *
 * Resolved before a push can move the base. A foreign origin is left to each consumer.
 */
export type PageUrl = string & { readonly [RESOLVED]: true };

/** The PageUrl of a parsed URL, absolute already, the one cast to the brand. */
export function absolute(url: URL): PageUrl;
export function absolute(url: URL | undefined): PageUrl | undefined;
export function absolute(url: URL | undefined): PageUrl | undefined {
  return url?.href as PageUrl | undefined;
}

// A leading `/` is a path on the page origin, so `//host/x` never leaves it.
const locate = (url: string, doc: Document): URL | undefined =>
  url.startsWith("/") ? asUrl(doc.location.origin + url) : asUrl(url, doc.baseURI);

/** Resolve a `url` of a caller or the server, undefined when it parses as no URL. */
export const resolveUrl = (url: string, doc: Document): PageUrl | undefined =>
  absolute(locate(url, doc));

/** Resolve a URL read from markup as the browser does, against the document base. */
export const linkUrl = (raw: string, doc: Document): PageUrl | undefined =>
  absolute(asUrl(raw, doc.baseURI));

/** Resolve a form action as the browser does, an empty one naming the page itself. */
export const actionUrl = (raw: string, doc: Document): PageUrl | undefined =>
  linkUrl(raw || doc.URL, doc);

/** Resolve `url` on the page origin, a leading `//` read as a path, else undefined. */
export function sameOrigin(url: string, doc: Document): PageUrl | undefined {
  const target = locate(url, doc);
  return target?.origin === doc.location.origin ? absolute(target) : undefined;
}

/** Resolve `url` against the page, undefined unless it is an http or https URL. */
export function webUrl(url: string, doc: Document): string | undefined {
  const target = asUrl(url, doc.baseURI);
  return target?.protocol === "http:" || target?.protocol === "https:"
    ? target.href
    : undefined;
}

/** The dedup key of an asset URL, resolved without its fragment, else the raw string. */
export function assetKey(raw: string, doc: Document): string {
  const url = asUrl(raw, doc.baseURI);
  if (url === undefined) return raw;
  // The fragment never reaches the network, while the query versions the asset.
  url.hash = "";
  return url.href;
}

/** The page identity of a URL, its path and search on this origin, no fragment. */
export function pageKey(url: string, doc: Document): string {
  const target = locate(url, doc);
  return target?.origin === doc.location.origin ? target.pathname + target.search : url;
}

/** Send an event on the Next.on bus alone, unseen by the listeners of the document. */
export type Dispatch = (event: string, detail: Record<string, unknown>) => void;

/** Fire an event on the document, then on the bus, false when a listener vetoed. */
export type Fire = (
  event: string,
  detail: Record<string, unknown>,
  cancelable?: boolean,
) => boolean;

/** Fire a runtime event on the document and on the Next.on bus alike. */
export function fire(
  doc: Document,
  dispatch: Dispatch,
  event: string,
  detail: Record<string, unknown>,
  cancelable = false,
): boolean {
  const passed = doc.dispatchEvent(new CustomEvent(event, { detail, cancelable }));
  dispatch(event, detail);
  return passed;
}

/**
 * The CSP nonce of the runtime script, read at module evaluation.
 *
 * currentScript is null after evaluation and in a module script, so the nonce of the
 * first script that has one is used instead. A policy issues one nonce per response.
 */
export function scriptNonce(doc: Document): string | undefined {
  const current = doc.currentScript ?? doc.querySelector("script[nonce]");
  const value = current instanceof HTMLElement ? current.nonce : "";
  return value === "" ? undefined : value;
}

/** A new id of an entry, a mark, a request or a form, 128 bits on any origin alike. */
export const uid = (): string => crypto.getRandomValues(new Uint32Array(4)).join("-");

/** The selector of an attribute that holds exactly this value, however it is spelled. */
export const holding = (attribute: string, value: string): string =>
  `[${attribute}="${CSS.escape(value)}"]`;

/** Match a selector across a subtree in document order, the root first. */
export function matching(root: ParentNode, selector: string): Element[] {
  const found = Array.from(root.querySelectorAll(selector));
  return root instanceof Element && root.matches(selector) ? [root, ...found] : found;
}

/** The zones among the given nodes and inside them. */
export const zonesIn = (...roots: ParentNode[]): Element[] =>
  roots.flatMap((root) => matching(root, `[${ATTR_ZONE}]`));

/** The name of an element known to be a zone. */
export const nameOf = (zone: Element): string => String(zone.getAttribute(ATTR_ZONE));

/** The names of a comma-joined list, each once. */
export const listed = (names: string | null | undefined): string[] => [
  ...new Set((names ?? "").split(",").flatMap((name) => name.trim() || [])),
];

/** Whether an answer of this merge adds rows, so the list it goes to stays as it is. */
export const addsRows = (merge: string | undefined): boolean =>
  merge === MERGE_APPEND || merge === MERGE_PREPEND;

/**
 * The dialog of a layer by the name the stack gives it, no dialog a page marked itself.
 *
 * A literal, so a chunk that reads no page drops it.
 */
export const LAYER = "[data-next-dialog^=layer]";

/** The page on screen an element sits on, the dialog of its layer or the body. */
export const pageOf = (el: Element): Element =>
  el.closest(LAYER) ?? el.ownerDocument.body;

/** The key of a name on the page of an element, a layer apart from the page under it. */
export const screenKey = (el: Element | undefined, name: string): string =>
  `${el?.closest(LAYER)?.getAttribute(ATTR_DIALOG) ?? ""} ${name}`;

/** A URL without its fragment, the page identity a navigation and a prefetch share. */
export const bare = <T extends string>(href: T): T => href.replace(/#.*/s, "") as T;

/** The media type of a response, its content-type without parameters. */
export const mime = (response: Response): string =>
  (response.headers.get("content-type") ?? "").replace(/;.*/, "").trim();

/** Whether the router header of a response lists the given directive. */
export const says = (response: Response | undefined, word: string): boolean =>
  listed(response?.headers.get(HEADER_ROUTER)).includes(word);

export function blank(
  data: Record<string, unknown>,
  context: Readonly<Record<string, unknown>>,
): Record<string, unknown> {
  for (const name of Object.keys(context))
    if (!name.startsWith("$") && !(name in data)) data[name] = undefined;
  return data;
}
