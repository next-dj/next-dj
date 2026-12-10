// The client router. It owns plain same-origin links and GET forms, turns each visit
// into a navigation request that names the layouts on screen, and lands the answer in
// the slot that changed. Snapshots and scroll ship with it, prefetch in the intent chunk.

import { defaultRouterHost } from "./adapters";
import type {
  BeforeApply,
  ContextPatch,
  Envelope,
  LayerOpenPatch,
  MorphPatch,
  Target,
  UrlPatch,
  VisitPatch,
} from "./apply";
import { unmarked } from "./links";
import { createHistory } from "./history";
import type { History } from "./history";
import type { Kernel } from "./kernel";
import { ORDER_CLEAR } from "./kernel";
import { layoutsOf, locate, readChain } from "./layout";
import type { Sent } from "./layout";
import type { Layout } from "./layout";
import { between } from "./morph";
import type { Bounds } from "./morph";
import type { PartialSurface } from "./partial";
import {
  ATTR_FETCH,
  ATTR_LAYER,
  ATTR_MERGE,
  ATTR_NAVIGATING,
  ATTR_PENDING,
  ATTR_RETRY,
  ATTR_ROUTER,
  ATTR_SCROLL,
  CONTENT_TYPE,
  HEADER_ACCEPT,
  entry,
  EVENT_STREAM,
  HEADER_LAYOUTS,
  HEADER_NAVIGATE,
  HEADER_ORIGIN,
  MAX_LAYOUTS,
  ROUTER_CLEAR,
  ROUTER_NO_SNAPSHOT,
  ROUTER_OFF,
  STREAM_ACCEPT,
  asUrl,
  bare,
  blank,
  bounded,
  isRecord,
  mime,
  says,
  uid,
  webUrl,
} from "./protocol";
import type { Entry, PartialError, RequestKind } from "./protocol";
import { isPage, readTable } from "./routes";
import type { Table } from "./routes";
import { submitUrl } from "./submit";
import type { Answer } from "./navigation";
import type { Outcome } from "./wire";

export interface RouterHost {
  listen(on: (event: Event) => void): () => void;
  /** Call back each time the scroll height changes, until the signal aborts. */
  grown(on: () => void, signal: AbortSignal): void;
  state(): unknown;
  replace(state: Entry, href: string): void;
  assign(href: string): void;
}

export interface VisitOptions {
  replace?: boolean;
  scroll?: boolean;
}

export interface RouterOptions {
  focus?: (nodes: readonly Element[]) => boolean;
  announce?: (text: string) => void;
  host?: RouterHost;
}

/**
 * The `$router` payload, the `ROUTER` settings next/conf/router.py validated.
 *
 * The server refuses a value outside each union, so the client reads the payload as is.
 */
export interface Settings {
  scope?: "all" | "opt_in";
  routes?: string | null;
  exclude?: string[];
  foreign?: "hard" | "extract";
  prefetch?: "intent" | "viewport" | "off";
  prefetch_delay?: number;
  prefetch_ttl?: number;
  prefetch_shell_ttl?: number;
  prefetch_entries?: number;
  press?: "mouse" | "all" | "off";
  snapshots?: number;
  snapshot?: boolean;
  progress?: boolean;
  progress_delay?: number;
  transitions?: boolean;
  intercept?: "opt_in" | "links";
  links?: string[] | null;
  homes?: string[] | null;
  boundaries?: string;
  intent?: string;
  type?: string;
}

/** A request already on its way for a page, its answer never rejecting. */
export interface Flight<T = Response> {
  answer: Promise<T | undefined>;
  stop: () => void;
}

/** A prefetched envelope and the response it came with. */
export interface Kept {
  raw: Record<string, unknown>;
  response: Response;
}

export interface Prefetched {
  raw?: Record<string, unknown> | undefined;
  response?: Response | undefined;
  flight?: Flight | undefined;
  // A prefetch still on its way, adopted when it answers before the page request does.
  pending?: Flight<Kept> | undefined;
}

/** The view transition and the slot swap around one landing envelope. */
export interface Turn {
  hold: (hold: () => () => void) => void;
  before: () => void;
  after: (envelope: Envelope, nodes: readonly Element[], ok: boolean) => void;
}

/** The seams the router hands its history and the intent chunk. */
export interface HistoryHost extends Pick<
  Kernel,
  | "headers"
  | "version"
  | "parse"
  | "serve"
  | "served"
  | "hook"
  | "scripts"
  | "nonce"
  | "rested"
  | "rest"
  | "arm"
  | "exchange"
  | "backoff"
> {
  partial: Pick<PartialSurface, "apply" | "layers">;
  settings: () => Settings;
  context: () => Readonly<Record<string, unknown>>;
  region: (target: Target) => Bounds | undefined;
  chain: (next?: Layout[]) => Layout[];
  key: () => string;
  ask: (
    href: string,
    signal: AbortSignal,
    extra?: Record<string, string>,
  ) => Promise<Response>;
  owned: (url: URL, el?: Element) => boolean;
  plain: (path: string) => boolean;
  going: () => string;
  flush: () => void;
}

/** The prefetch of the intent chunk, the cache a visit takes its answer from. */
export interface Prefetcher {
  take(href: string): Prefetched | undefined;
  prefetch(href: string): Promise<void>;
  drop(): void;
}

export type IntentFactory = (host: HistoryHost) => Prefetcher;

export interface Router {
  visit(url: string, options?: VisitOptions): Promise<void>;
  prefetch(url: string): Promise<void>;
  flush(): void;
  configure(options: RouterOptions): void;
}

export type RouterKernel = Pick<
  Kernel,
  | "partial"
  | "context"
  | "nonce"
  | "onReady"
  | "scripts"
  | "load"
  | "module"
  | "serve"
  | "served"
  | "hook"
  | "fire"
  | "headers"
  | "version"
  | "arm"
  | "exchange"
  | "backoff"
  | "parse"
  | "sweep"
  | "rested"
  | "rest"
  | "activation"
  | "inPlace"
>;

interface How extends VisitOptions {
  trigger?: Element;
  pop?: boolean;
}

// The ops a navigation reads or fits, every other op passes through it untouched.
type Steered = ContextPatch | LayerOpenPatch | MorphPatch | UrlPatch | VisitPatch;

interface Slotted {
  target: Target;
  bounds: Bounds;
  op: MorphPatch;
}

interface Plan {
  slotted?: Slotted;
  away?: string;
  broken: boolean;
  layer: boolean;
}

// What the router keeps between visits.
interface State {
  cfg: Settings;
  // The layouts on screen, outer first, which a navigation declares to the server.
  chain: Layout[];
  // The key of the history entry on screen, the one its snapshot and scroll live under.
  key: string;
  // The path the router last committed, so a pop to the same document is a hash move.
  shown: string;
  // Whether the page on screen may be snapshotted when the visitor leaves it.
  snap: boolean;
  // The visit in flight, aborted by the next one, and its bare URL, which a prefetch of
  // the same page leaves alone.
  active: AbortController | undefined;
  bound: string;
  // Stop the scroll restore still waiting for the page to grow.
  unscroll: () => void;
  // Clears the progress marks of the visits since the last commit.
  unmark: () => void;
  focus: RouterOptions["focus"];
  announce: RouterOptions["announce"];
  prefetcher: Prefetcher | undefined;
  // The route table of the pages scope, undefined until it has loaded.
  table: Table | undefined;
}

// The parts of the router every step of a visit reads.
interface Kit {
  kernel: RouterKernel;
  state: State;
  history: History;
  seams: HistoryHost;
  host: () => RouterHost;
}

// One soft visit in flight, its target and what it learnt so far.
interface Visit {
  target: URL;
  how: How;
  // The URL the answer came from, a redirect moving it off the target.
  url: URL;
  controller: AbortController;
  signal: AbortSignal;
  replace: boolean;
  motion: string;
  // The entry the visit leaves, whose snapshot and scroll it saves.
  from: string;
  status: string;
  lands: number;
  clearProgress: () => void;
}

const IDLE = 2000;
// How long a scroll restore waits for the page to grow tall enough.
const SETTLE = 5000;
const DROPPED: Outcome = { status: "dropped", applied: false };
const PENDING = ATTR_PENDING;
const NAVIGATING = ATTR_NAVIGATING;
const BUSY = "aria-busy";
// The links the router leaves alone, the ones Speculation Rules leaves to it among them.
const OFF = `[${ATTR_LAYER}],[${ATTR_MERGE}],[${ATTR_FETCH}],[${ATTR_RETRY}],${ROUTER_OFF}`;

/** The default progress bar, shown while `<html>` holds the navigating mark. */
export const PROGRESS =
  `html[${ATTR_NAVIGATING}]::before{content:"";position:fixed;inset:0 0 auto;` +
  "z-index:2147483647;height:var(--next-progress-height,3px);" +
  "background:var(--next-progress-color,LinkText);transform-origin:0 0;" +
  "pointer-events:none;animation:next-progress var(--next-progress-duration,8s) " +
  "cubic-bezier(.1,.7,.2,1) both}" +
  "@keyframes next-progress{from{transform:scaleX(.1)}to{transform:scaleX(.95)}}" +
  `@media (prefers-reduced-motion:reduce){html[${ATTR_NAVIGATING}]::before` +
  "{animation:none;transform:none}}";

// The page identity of a URL, its path and query.
const pathOf = (url: URL | Location): string => url.pathname + url.search;

function plan(
  ops: readonly Steered[],
  region: (target: Target) => Bounds | undefined,
  context: Readonly<Record<string, unknown>>,
  replace: boolean,
  hash: string,
): Plan {
  const found: Plan = { broken: false, layer: false };
  for (const op of ops) {
    if (!isRecord(op)) continue;
    switch (op.op) {
      case "visit":
        found.broken = true;
        if (typeof op.href === "string") found.away = op.href;
        break;
      case "layer.open":
        found.layer = true;
        break;
      case "morph": {
        const { target } = op;
        if (!isRecord(target) || !("slot" in target || target.body === true)) break;
        const bounds = region(target);
        if (bounds) found.slotted = { target, bounds, op };
        else found.broken = true;
        break;
      }
      case "url":
        if (replace) op.action = "replace";
        if (typeof op.href === "string") op.href += hash;
        break;
      case "context":
        if (op.replace === true && isRecord(op.data)) blank(op.data, context);
    }
  }
  return found;
}

const emitRouter = (kit: Kit, name: string, detail: Record<string, unknown>): void =>
  void kit.kernel.fire(`router:${name}`, detail);

function leaveFor(kit: Kit, href: string): void {
  const url = webUrl(href, document);
  if (url) kit.host().assign(url);
}

function flush(kit: Kit): void {
  kit.history.flush();
  kit.state.prefetcher?.drop();
}

const region = (kit: Kit, target: Target): Bounds | undefined =>
  locate(document, kit.state.chain, target);

async function loadTable(kit: Kit): Promise<void> {
  const { routes } = kit.state.cfg;
  if (!routes) return;
  const controller = new AbortController();
  const disarm = kit.kernel.arm(controller);
  try {
    const { signal } = controller;
    const response = await kit.kernel.exchange(routes, {
      signal,
      kind: "routes",
      plain: true,
    });
    if (!response.ok) throw new Error(`route table answered ${response.status}`);
    kit.state.table = readTable(await bounded(response.json(), signal));
  } catch (error) {
    // Without its table the router leaves every link to the browser, and says so.
    kit.kernel.fire("partial:error", {
      kind: "asset",
      url: routes,
      error,
    } satisfies PartialError);
  } finally {
    disarm();
  }
}

function owned(kit: Kit, url: URL, el?: Element): boolean {
  const { cfg, table } = kit.state;
  const inside = !!el?.closest(`[${ATTR_ROUTER}]`);
  return (
    url.origin === location.origin &&
    !(url.hash && pathOf(url) === pathOf(location)) &&
    !el?.closest(OFF) &&
    ("routes" in cfg
      ? inside || isPage(table, url)
      : !el || cfg.scope !== "opt_in" || inside) &&
    !cfg.exclude?.some((excluded) => url.pathname.startsWith(excluded)) &&
    !kit.history.foreign(pathOf(url))
  );
}

// A navigation names the layouts on screen, so the server sends only the slot that
// changed. The declaration stays under the 1 KB the server reads of the header.
function requestPage(
  kit: Kit,
  href: string,
  signal: AbortSignal,
  extra?: Record<string, string>,
  kind: RequestKind = "navigation",
): Promise<Response> {
  const { cfg, chain } = kit.state;
  const declared = chain.slice(0, MAX_LAYOUTS).map(([id, digest]) => `${id}.${digest}`);
  while (declared.join().length > 1024) declared.pop();
  return kit.kernel.exchange(href, {
    signal,
    kind,
    headers: {
      [HEADER_NAVIGATE]: "1",
      [HEADER_LAYOUTS]: declared.join(),
      [HEADER_ORIGIN]: pathOf(location),
      ...(cfg.boundaries || kit.kernel.served("read")
        ? { [HEADER_ACCEPT]: STREAM_ACCEPT }
        : {}),
      ...extra,
    },
    // A prefetch asks with its extra headers, and the breaker holds it back.
    speculative: extra !== undefined,
  });
}

// The reader serves a streamed answer, fetched by URL when the page did not declare it.
const loadReader = (kit: Kit): unknown =>
  kit.kernel.served("read") ?? kit.kernel.load("boundaries", kit.state.cfg.boundaries);

// The prefetch of the intent chunk, built once its bundle has evaluated.
const intent = (kit: Kit): Prefetcher | undefined =>
  (kit.state.prefetcher ??= kit.kernel.module("intent")?.(kit.seams));

// The prefetch is an enhancement, so a visit never waits for its chunk.
async function loadIntent(kit: Kit): Promise<Prefetcher | undefined> {
  await kit.kernel.load("intent", kit.state.cfg.intent);
  return intent(kit);
}

// The innermost slot is what changes on screen, so it alone is marked busy, once the
// visit outlives the progress delay so a quick one shows no bar.
function markProgress(kit: Kit, trigger: Element | undefined): void {
  const { state } = kit;
  const area =
    region(kit, { slot: state.chain.at(-1)?.[0] ?? "" })?.[0] ?? document.body;
  const html = document.documentElement;
  trigger?.setAttribute(PENDING, "");
  const timer = setTimeout(
    () => {
      html.setAttribute(NAVIGATING, "");
      area.setAttribute(BUSY, "true");
    },
    (state.cfg.progress_delay ?? 0.15) * 1000,
  );
  const previous = state.unmark;
  state.unmark = () => {
    previous();
    clearTimeout(timer);
    trigger?.removeAttribute(PENDING);
    html.removeAttribute(NAVIGATING);
    area.removeAttribute(BUSY);
  };
}

function visitHard(
  kit: Kit,
  visit: Visit,
  error?: unknown,
  href = visit.target.href,
): void {
  if (visit.signal.aborted) return;
  if (error !== undefined) emitRouter(kit, "error", { url: visit.target.href, error });
  visit.status = "hard";
  visit.controller.abort();
  leaveFor(kit, href);
}

// Record what a landed navigation envelope says about the page now on screen.
function commit(
  kit: Kit,
  record: Record<string, unknown>,
  layouts: Sent[],
  keepable: boolean,
): void {
  const { state } = kit;
  state.chain = layouts.map(([id, digest, responseId], index) => [
    id,
    digest,
    responseId ?? state.chain[index]?.[2] ?? "",
  ]);
  if (record.shared === true) kit.history.share(pathOf(location));
  state.snap = keepable;
  state.shown = pathOf(location);
  state.key = entryKey(kit);
  kit.kernel.sweep();
}

// A scroll the page is still too short for lands as the page grows, until the deadline,
// a scroll the restore did not make, a press or a key, or another navigation.
function settle(kit: Kit, restore: () => boolean, again = restore): void {
  const { state } = kit;
  state.unscroll();
  if (restore()) return;
  const controller = new AbortController();
  const { signal } = controller;
  const stop = (state.unscroll = (): void => controller.abort());
  const timer = setTimeout(stop, SETTLE);
  signal.addEventListener("abort", () => clearTimeout(timer));
  // Where the restore left the window, so a scroll landing elsewhere is the visitor's.
  let at = scrollY;
  kit.host().grown(() => {
    if (again()) stop();
    else at = scrollY;
  }, signal);
  addEventListener(
    "scroll",
    () => {
      if (scrollY !== at) stop();
    },
    { signal, passive: true },
  );
  for (const type of ["wheel", "touchstart", "keydown", "mousedown"])
    addEventListener(type, stop, { signal, capture: true });
}

// Move scroll and focus for the first envelope of a visit, as a full load would.
function arrive(kit: Kit, visit: Visit, nodes: readonly Element[]): void {
  const { state, history } = kit;
  const { pop, scroll } = visit.how;
  const { hash } = visit.url;
  // A fragment still missing is waited for, with no jump back to the top as it grows.
  if (scroll !== false && pop) settle(kit, () => history.place(visit.from));
  else if (scroll !== false)
    settle(
      kit,
      () => history.top(hash),
      () => history.reveal(hash),
    );
  if (pop || scroll === false || !(state.focus ?? history.focus)(nodes))
    (state.announce ?? history.announce)(document.title);
  visit.clearProgress();
  emitRouter(kit, "commit", { url: visit.url.href });
}

// Land one envelope of the visit. The first one swaps the slot and moves focus and
// scroll, a later one (the full page behind a prefetched shell) only fills it.
function landEnvelope(
  kit: Kit,
  visit: Visit,
  raw: unknown,
  response: Response,
  inspect?: (detail: BeforeApply) => void,
): Promise<Outcome> {
  const { kernel, state, history } = kit;
  const { pop } = visit.how;
  return new Promise((resolve) => {
    const first = visit.lands++ === 0;
    const record: Record<string, unknown> = isRecord(raw) ? raw : {};
    const layouts = readChain(record.layouts);
    const keepable = !says(response, ROUTER_NO_SNAPSHOT);
    const { slotted, away, broken, layer } = plan(
      Array.isArray(record.ops) ? (record.ops as Steered[]) : [],
      (target) => region(kit, target),
      kernel.context(),
      visit.replace || pop === true || !first,
      visit.target.hash,
    );
    const shaped = layouts ?? (layer && state.cfg.intercept === "links");
    if (visit.signal.aborted || broken || !isRecord(raw) || !shaped) {
      if (says(response, ROUTER_CLEAR)) flush(kit);
      // Only a DEBUG server names the script that made it send the page to load.
      if (isRecord(record.dropped))
        console.warn(
          "[next] a script this navigation could not run loads the page instead",
          record.dropped,
        );
      visitHard(kit, visit, undefined, away);
      resolve(DROPPED);
      return;
    }
    try {
      const turn =
        first && slotted
          ? history.swap(record, slotted.op, slotted.bounds, visit.motion)
          : undefined;
      kernel.partial.apply(raw, {
        response,
        owner: pop ? pathOf(visit.target) : undefined,
        isCurrent: () => !visit.signal.aborted,
        // The slot is saved and the transition held before the ops replace it.
        inspect: (detail) => {
          const { hold } = detail;
          if (first && !pop)
            history.leave(visit.from, state.snap ? slotted?.target : undefined);
          turn?.hold(hold);
          const nodes = slotted ? between(slotted.bounds) : [];
          emitRouter(kit, "before-swap", { url: visit.url.href, layouts, hold, nodes });
          inspect?.(detail);
        },
        before: turn?.before,
        done: ({ envelope, ok, nodes = [] }) => {
          turn?.after(envelope, nodes, ok);
          if (!ok) {
            visitHard(kit, visit, new Error("not applied"));
            return resolve(DROPPED);
          }
          // An error page lands like any other, keeping the status it answered with.
          resolve({ status: response.ok ? "ok" : "error", applied: true, envelope });
          if (!layouts) return;
          if (envelope.csrf) flush(kit);
          commit(kit, record, layouts, keepable && response.ok);
          if (first) arrive(kit, visit, nodes);
        },
      });
    } catch (error) {
      visitHard(kit, visit, error);
      resolve(DROPPED);
    }
  });
}

// The page itself: a pressed flight's answer, a request, or a plain document for a URL a
// shared cache may hold, each read as the envelope, stream or markup it is. An error
// answer lands as the page it carries, and only a 409 of another release loads hard.
async function fetchPage(
  kit: Kit,
  visit: Visit,
  found: Prefetched | undefined,
  signal: AbortSignal,
  answered: () => void,
): Promise<void> {
  const { kernel, state, history } = kit;
  const { target } = visit;
  const path = pathOf(target);
  try {
    const plainly = history.plain(path);
    if (plainly) found?.flight?.stop();
    // No await without a flight, so the request leaves before another visit can start.
    let response: Response | undefined;
    if (plainly)
      response = await kernel.exchange(target.href, {
        signal,
        kind: "document",
        plain: true,
      });
    else if (found?.flight) response = await found.flight.answer;
    if (!response) {
      signal.throwIfAborted();
      response = await requestPage(kit, target.href, signal);
    }
    answered();
    visit.url = new URL(response.url || target.href);
    visit.url.hash = target.hash;
    const at = pathOf(visit.url);
    const failed = !response.ok;
    const type = mime(response);
    const streamed = type === EVENT_STREAM;
    const markup =
      type === "text/html" && (plainly || failed || state.cfg.foreign === "extract");
    if (failed) {
      visit.status = "error";
      emitRouter(kit, "error", { url: target.href, status: response.status });
    }
    if (streamed) await loadReader(kit);
    const reader = streamed ? kernel.served("read") : undefined;
    if (response.status === 409) visitHard(kit, visit);
    else if (reader)
      await reader(response, {
        signal,
        open: () => undefined,
        land: (_body, parse, inspect) =>
          landEnvelope(kit, visit, parse(), response, inspect),
      });
    else if (!plainly && type === (state.cfg.type ?? CONTENT_TYPE))
      await landEnvelope(
        kit,
        visit,
        kernel.parse(type, await response.text()),
        response,
      );
    else if (markup) {
      if (!failed) history.share(path);
      await landEnvelope(
        kit,
        visit,
        history.extract(await response.text(), at),
        response,
      );
    } else if (!failed) {
      if (!streamed) history.remember(at);
      visitHard(kit, visit);
    } else void response.body?.cancel().catch(() => undefined);
  } catch (error) {
    // A whole page adopted from the prefetch stopped this request, the visit goes on.
    if (signal.aborted && !visit.signal.aborted) return;
    visitHard(kit, visit, error);
  }
}

// One soft visit: the prefetched or pressed answer if there is one, the page request
// otherwise, landed through the applier with the history swap around it. Any answer it
// cannot land soft ends in a hard visit of the same URL.
async function navigate(kit: Kit, target: URL, how: How = {}): Promise<void> {
  const { kernel, state } = kit;
  const { trigger, pop } = how;
  const hit = pop ? undefined : intent(kit)?.take(target.href);
  const detail = { url: target.href, trigger, cached: hit !== undefined };
  // A vetoed or an overtaken visit stops what the prefetch still has on its way.
  const drop = (): void => {
    hit?.flight?.stop();
    hit?.pending?.stop();
  };
  if (!pop && !kernel.fire("router:before", detail, true)) return drop();
  state.active?.abort();
  state.unscroll();
  const controller = (state.active = new AbortController());
  const { signal } = controller;
  signal.addEventListener("abort", drop);
  state.bound = bare(target.href);
  const replace = how.replace === true || kernel.partial.layers.size() > 0;
  // A server that never answers costs a hard visit, not a page stuck navigating.
  const disarm = kernel.arm(controller);
  const visit: Visit = {
    target,
    how,
    url: target,
    controller,
    signal,
    replace,
    motion: pop ? "back" : replace ? "replace" : "forward",
    from: state.key,
    status: "complete",
    lands: 0,
    clearProgress: () => {
      disarm();
      if (state.active !== controller) return;
      state.unmark();
      state.unmark = () => undefined;
    },
  };
  signal.addEventListener("abort", () => {
    if ((signal.reason as Error).name !== "TimeoutError") return;
    emitRouter(kit, "error", { url: target.href, error: signal.reason });
    visit.status = "hard";
    leaveFor(kit, target.href);
  });
  while (kernel.partial.layers.size() > 0)
    kernel.partial.layers.close({ dismiss: true, reason: "navigate" });
  emitRouter(kit, "start", { url: target.href });
  markProgress(kit, trigger);
  try {
    const { raw, response, flight, pending } = hit ?? {};
    const whole = raw?.complete === true;
    if (whole) flight?.stop();
    // The page request never waits for a prefetch in flight. Whichever answers first
    // wins, and a whole page adopted from the prefetch stops the request.
    const page = new AbortController();
    const adoption = new AbortController();
    signal.addEventListener("abort", () => {
      page.abort(signal.reason);
      adoption.abort();
    });
    const adopted =
      pending &&
      bounded(pending.answer, adoption.signal).then(
        (kept) => {
          if (!kept) return undefined;
          if (kept.raw.complete === true) {
            page.abort();
            flight?.stop();
          }
          return landEnvelope(kit, visit, kept.raw, kept.response);
        },
        () => undefined,
      );
    // A kept shell lands at once while the page request runs beside it.
    await Promise.all([
      raw && response && landEnvelope(kit, visit, raw, response),
      adopted,
      whole ||
        fetchPage(kit, visit, hit, page.signal, () => {
          adoption.abort();
          pending?.stop();
        }),
    ]);
  } finally {
    visit.clearProgress();
    if (state.active === controller) {
      state.active = undefined;
      state.bound = "";
    }
    emitRouter(kit, "end", {
      url: visit.url.href,
      status:
        signal.aborted && visit.status === "complete" ? "superseded" : visit.status,
    });
  }
}

const entryKey = (kit: Kit): string =>
  (kit.host().state() as Partial<Entry> | null | undefined)?.key ?? "";

const stampEntry = (kit: Kit): void =>
  kit.host().replace(entry("nav", kit.state.key), location.href);

// The runtime asks the router first on popstate. A pop it owns restores the snapshot or
// revisits the entry, and a hash move on the same document only scrolls.
function popped(kit: Kit): Answer | undefined {
  const { state, history } = kit;
  const entry = kit.host().state() as Partial<Entry> | null | undefined;
  const from = state.key;
  // A traversal leaves the visit whose scroll may still wait for the page to grow.
  state.unscroll();
  if (entry?.next === 1) state.key = entry.key ?? "";
  if (pathOf(location) === state.shown) {
    if (location.hash) history.top(location.hash);
    return undefined;
  }
  if (entry?.next !== 1) return undefined;
  const path = (state.shown = pathOf(location));
  const land = (): void => {
    const fresh = history.pop(from, state.key, state.snap, path);
    if (fresh === true) {
      state.active?.abort();
      state.snap = true;
    } else
      void navigate(kit, new URL(location.href), {
        pop: true,
        scroll: fresh === undefined,
      });
  };
  return [path, land];
}

export function createRouter(
  kernel: RouterKernel,
  routerHost: RouterHost = defaultRouterHost(),
  listening: AddEventListenerOptions = {},
  makeHistory: (
    seams: HistoryHost,
    listening: AddEventListenerOptions,
  ) => History = createHistory,
): Router {
  const doc = document;
  let host = routerHost;
  let stop = (): void => undefined;
  let styled = false;
  const state: State = {
    cfg: {},
    chain: [],
    key: "",
    shown: "",
    snap: true,
    active: undefined,
    bound: "",
    unscroll: () => undefined,
    unmark: () => undefined,
    focus: undefined,
    announce: undefined,
    prefetcher: undefined,
    table: undefined,
  };
  const seams: HistoryHost = {
    ...kernel,
    settings: () => state.cfg,
    region: (target) => region(kit, target),
    chain: (list) => (state.chain = list ?? state.chain),
    key: () => state.key,
    ask: (href, signal, extra) => requestPage(kit, href, signal, extra, "prefetch"),
    owned: (url, el) => owned(kit, url, el),
    plain: (path) => kit.history.plain(path),
    going: () => state.bound,
    flush: () => flush(kit),
  };
  const kit: Kit = {
    kernel,
    state,
    seams,
    history: makeHistory(seams, listening),
    host: () => host,
  };

  const onActivation = (event: Event): void => {
    const el = event.target instanceof Element ? event.target : null;
    let trigger = el;
    let url: URL | undefined;
    if (event.type === "submit") url = submitUrl(event, kernel.inPlace);
    else {
      trigger = el?.closest("a[href]") ?? null;
      if (
        trigger instanceof HTMLAnchorElement &&
        kernel.activation(event, trigger) &&
        !trigger.matches("[rel~=external]")
      )
        url = asUrl(trigger.href);
    }
    if (!url || !trigger || !owned(kit, url, trigger)) return;
    event.preventDefault();
    const scroll = !trigger.closest(`[${ATTR_SCROLL}=preserve]`);
    void navigate(kit, url, { trigger, scroll });
  };

  const refreshKey = (): void => {
    if (kernel.partial.layers.size() === 0) state.key = entryKey(kit) || state.key;
  };

  // The progress bar rides the router, so a page the router does not serve has none.
  const style = (): void => {
    if (styled || !state.cfg.progress) return;
    styled = true;
    const sheet = doc.createElement("style");
    if (kernel.nonce) sheet.nonce = kernel.nonce;
    sheet.textContent = PROGRESS;
    doc.head.append(sheet);
  };

  const boot = (): void => {
    const context = kernel.context();
    state.cfg = isRecord(context.$router) ? context.$router : {};
    state.chain = layoutsOf(doc);
    state.snap = state.cfg.snapshot !== false;
    state.shown = pathOf(location);
    const entry = host.state() as Partial<Entry> | null | undefined;
    const kept = entry?.next === 1 ? (entry.key ?? "") : "";
    state.key = kept || uid();
    if (!entry || entry.next === 1) stampEntry(kit);
    style();
    // A bundle that landed before the router booted is built at once.
    intent(kit);
    // A reload of an entry the router wrote returns to its scroll.
    if (kept) settle(kit, () => kit.history.place(kept));
    stop();
    stop = host.listen(onActivation);
    void loadTable(kit);
    emitRouter(kit, "end", { url: location.href, status: "complete", initial: true });
    // The intent chunk marks the active links of the containers no render marked, so a
    // page holding one fetches it at once rather than once idle.
    if (unmarked(state.cfg).length > 0) void loadIntent(kit);
    const idle = (): void => {
      void loadIntent(kit);
      void loadReader(kit);
    };
    const view = window as Partial<Window>;
    if (view.requestIdleCallback) view.requestIdleCallback(idle, { timeout: IDLE });
    else setTimeout(idle);
  };

  kernel.serve("slot", (target) => region(kit, target));
  kernel.serve("pop", () => popped(kit));
  kernel.hook("before", ORDER_CLEAR, ({ response }) => {
    if (!says(response, ROUTER_CLEAR)) return;
    flush(kit);
    state.snap = false;
  });
  doc.addEventListener(
    "partial:before-request",
    (event) => {
      if ((event as CustomEvent<{ method: string }>).detail.method !== "GET")
        flush(kit);
    },
    listening,
  );
  doc.addEventListener("partial:layer-accepted", refreshKey, listening);
  doc.addEventListener("partial:layer-dismissed", refreshKey, listening);
  addEventListener(
    "hashchange",
    () => {
      if (host.state()) return;
      state.key = uid();
      stampEntry(kit);
    },
    listening,
  );
  kernel.onReady(boot);
  // The harness tears a router down between cases, a page keeps its one router.
  TEST: listening.signal?.addEventListener("abort", () => stop());

  return {
    visit(href, options = {}) {
      const target = webUrl(href, doc);
      if (target === undefined) return Promise.resolve();
      const url = new URL(target);
      if (owned(kit, url)) return navigate(kit, url, options);
      kit.host().assign(target);
      return Promise.resolve();
    },
    async prefetch(href) {
      const target = webUrl(href, doc);
      if (target !== undefined) await (await loadIntent(kit))?.prefetch(target);
    },
    flush: () => flush(kit),
    configure(options) {
      state.focus = options.focus ?? state.focus;
      state.announce = options.announce ?? state.announce;
      if (options.host) {
        stop();
        host = options.host;
        stop = host.listen(onActivation);
      }
    },
  };
}
