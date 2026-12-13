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
  isRecord,
  mime,
  says,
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
  | "move"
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
  | "bounded"
  | "move"
  | "uid"
  | "webUrl"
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
  active?: AbortController | undefined;
  bound: string;
  // Stop the scroll restore still waiting for the page to grow.
  unscroll: () => void;
  // Clears the progress marks of the visits since the last commit.
  unmark: () => void;
  focus?: RouterOptions["focus"];
  announce?: RouterOptions["announce"];
  prefetcher?: Prefetcher | undefined;
  // The route table of the pages scope, undefined until it has loaded.
  table?: Table | undefined;
  // The load of the table while it is on its way.
  routing?: Promise<void> | undefined;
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
const BUSY = "aria-busy";
// The links the router leaves alone, the ones Speculation Rules leaves to it among them.
const OFF = `[${ATTR_LAYER}],[${ATTR_MERGE}],[${ATTR_FETCH}],[${ATTR_RETRY}],${ROUTER_OFF}`;

/** The default progress bar, shown while `<html>` holds the navigating mark. */
export const PROGRESS =
  `html[${ATTR_NAVIGATING}]::before{content:"";position:fixed;inset:0 0 auto;` +
  "z-index:2147483647;height:var(--next-progress-height,3px);" +
  "background:var(--next-progress-color,LinkText);transform-origin:0;" +
  "pointer-events:none}@media (prefers-reduced-motion:no-preference){" +
  `html[${ATTR_NAVIGATING}]::before{animation:next-progress ` +
  "var(--next-progress-duration,8s) cubic-bezier(.1,.7,.2,1) both}}" +
  "@keyframes next-progress{from{transform:scaleX(.1)}to{transform:scaleX(.95)}}";

// The page identity of a URL, its path and query.
const pathOf = (url: URL | Location): string => url.pathname + url.search;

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
    bound: "",
    unscroll: () => undefined,
    unmark: () => undefined,
  };
  const emitRouter = (name: string, detail: Record<string, unknown>): void =>
    void kernel.fire(`router:${name}`, detail);

  function plan(ops: readonly Steered[], replace: boolean, hash: string): Plan {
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
          if (op.replace === true && isRecord(op.data))
            blank(op.data, kernel.context());
      }
    }
    return found;
  }

  function leaveFor(href: string): void {
    const url = kernel.webUrl(href, document);
    if (url) host.assign(url);
  }

  function flush(): void {
    history.flush();
    state.prefetcher?.drop();
  }

  const region = (target: Target): Bounds | undefined =>
    locate(document, state.chain, target);

  async function loadTable(routes: string): Promise<void> {
    const controller = new AbortController();
    const disarm = kernel.arm(controller);
    try {
      const { signal } = controller;
      const response = await kernel.exchange(routes, {
        signal,
        kind: "routes",
        plain: true,
      });
      if (!response.ok) throw new Error(`route table answered ${response.status}`);
      state.table = readTable(await kernel.bounded(response.json(), signal));
    } catch (error) {
      // Without its table the router leaves every link to the browser, and says so.
      kernel.fire("partial:error", {
        kind: "asset",
        url: routes,
        error,
      } satisfies PartialError);
    } finally {
      disarm();
    }
  }

  // Whether the router owns the URL, undefined while the route table is on its way.
  function claim(url: URL, el?: Element): boolean | undefined {
    const { cfg, table } = state;
    const inside = !!el?.closest(`[${ATTR_ROUTER}]`);
    const owns =
      url.origin === location.origin &&
      !(url.hash && pathOf(url) === pathOf(location)) &&
      !el?.closest(OFF) &&
      ("routes" in cfg || !el || cfg.scope !== "opt_in" || inside) &&
      !cfg.exclude?.some((excluded) => url.pathname.startsWith(excluded)) &&
      !history.foreign(pathOf(url));
    if (!owns || !("routes" in cfg) || inside) return owns;
    return table || !state.routing ? isPage(table, url) : undefined;
  }

  const owned = (url: URL, el?: Element): boolean => claim(url, el) === true;

  // A navigation names the layouts on screen, so the server sends only the slot that
  // changed. The declaration stays under the 1 KB the server reads of the header.
  function requestPage(
    href: string,
    signal: AbortSignal,
    extra?: Record<string, string>,
    kind: RequestKind = "navigation",
  ): Promise<Response> {
    const { cfg, chain } = state;
    const declared = chain
      .slice(0, MAX_LAYOUTS)
      .map(([id, digest]) => `${id}.${digest}`);
    while (declared.join().length > 1024) declared.pop();
    return kernel.exchange(href, {
      signal,
      kind,
      headers: {
        [HEADER_NAVIGATE]: "1",
        [HEADER_LAYOUTS]: declared.join(),
        [HEADER_ORIGIN]: pathOf(location),
        ...(cfg.boundaries || kernel.served("read")
          ? { [HEADER_ACCEPT]: STREAM_ACCEPT }
          : {}),
        ...extra,
      },
      // A prefetch asks with its extra headers, and the breaker holds it back.
      speculative: extra !== undefined,
    });
  }

  // The reader serves a streamed answer, fetched by URL when the page declares none.
  const loadReader = (): unknown =>
    kernel.served("read") ?? kernel.load("boundaries", state.cfg.boundaries);

  // The prefetch of the intent chunk, built once its bundle has evaluated.
  const intent = (): Prefetcher | undefined =>
    (state.prefetcher ??= kernel.module("intent")?.(seams));

  // The prefetch is an enhancement, so a visit never waits for its chunk.
  async function loadIntent(): Promise<Prefetcher | undefined> {
    await kernel.load("intent", state.cfg.intent);
    return intent();
  }

  // The innermost slot is what changes on screen, so it alone is marked busy, once the
  // visit outlives the progress delay so a quick one shows no bar.
  function markProgress(trigger: Element | undefined): void {
    const area = region({ slot: state.chain.at(-1)?.[0] ?? "" })?.[0] ?? document.body;
    const html = document.documentElement;
    trigger?.setAttribute(ATTR_PENDING, "");
    const timer = setTimeout(
      () => {
        html.setAttribute(ATTR_NAVIGATING, "");
        area.setAttribute(BUSY, "true");
      },
      (state.cfg.progress_delay ?? 0.15) * 1000,
    );
    const previous = state.unmark;
    state.unmark = () => {
      previous();
      clearTimeout(timer);
      trigger?.removeAttribute(ATTR_PENDING);
      html.removeAttribute(ATTR_NAVIGATING);
      area.removeAttribute(BUSY);
    };
  }

  function visitHard(visit: Visit, error?: unknown, href = visit.target.href): void {
    if (visit.signal.aborted) return;
    if (error !== undefined) emitRouter("error", { url: visit.target.href, error });
    visit.status = "hard";
    visit.controller.abort();
    leaveFor(href);
  }

  // Record what a landed navigation envelope says about the page now on screen.
  function commit(
    record: Record<string, unknown>,
    layouts: Sent[],
    keepable: boolean,
  ): void {
    state.chain = layouts.map(([id, digest, responseId], index) => [
      id,
      digest,
      responseId ?? state.chain[index]?.[2] ?? "",
    ]);
    if (record.shared === true) history.share(pathOf(location));
    state.snap = keepable;
    state.shown = pathOf(location);
    state.key = entryKey();
    kernel.sweep();
  }

  // A scroll the page is too short for lands as the page grows, until the deadline, a
  // scroll the restore did not make, a press or a key, or another navigation.
  function settle(restore: () => boolean, again = restore): void {
    state.unscroll();
    if (restore()) return;
    const controller = new AbortController();
    const { signal } = controller;
    const stop = (state.unscroll = (): void => controller.abort());
    const timer = setTimeout(stop, SETTLE);
    signal.addEventListener("abort", () => clearTimeout(timer));
    // Where the restore left the window, so a scroll ending elsewhere is the visitor's.
    let at = scrollY;
    host.grown(() => {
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
  function arrive(visit: Visit, nodes: readonly Element[]): void {
    const { pop, scroll } = visit.how;
    const { hash } = visit.url;
    // A fragment still missing is waited for, with no jump back to the top as it grows.
    if (scroll !== false && pop) settle(() => history.place(visit.from));
    else if (scroll !== false)
      settle(
        () => history.top(hash),
        () => history.reveal(hash),
      );
    if (pop || scroll === false || !(state.focus ?? history.focus)(nodes))
      (state.announce ?? history.announce)(document.title);
    visit.clearProgress();
    emitRouter("commit", { url: visit.url.href });
  }

  // Land one envelope of the visit. The first one swaps the slot and moves focus and
  // scroll, a later one (the full page behind a prefetched shell) only fills it.
  function landEnvelope(
    visit: Visit,
    raw: unknown,
    response: Response,
    inspect?: (detail: BeforeApply) => void,
  ): Promise<Outcome> {
    const { pop } = visit.how;
    return new Promise((resolve) => {
      const first = visit.lands++ === 0;
      const record: Record<string, unknown> = isRecord(raw) ? raw : {};
      const layouts = readChain(record.layouts);
      const keepable = !says(response, ROUTER_NO_SNAPSHOT);
      const { slotted, away, broken, layer } = plan(
        Array.isArray(record.ops) ? (record.ops as Steered[]) : [],
        visit.replace || pop === true || !first,
        visit.target.hash,
      );
      const shaped = layouts ?? (layer && state.cfg.intercept === "links");
      if (visit.signal.aborted || broken || !isRecord(raw) || !shaped) {
        if (says(response, ROUTER_CLEAR)) flush();
        // Only a DEBUG server names the script that made it send the page to load.
        if (isRecord(record.dropped))
          console.warn(
            "[next] a script it could not run loads the page",
            record.dropped,
          );
        visitHard(visit, undefined, away);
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
            emitRouter("before-swap", { url: visit.url.href, layouts, hold, nodes });
            inspect?.(detail);
          },
          before: turn?.before,
          done: ({ envelope, ok, nodes = [] }) => {
            turn?.after(envelope, nodes, ok);
            if (!ok) {
              visitHard(visit, new Error("not applied"));
              return resolve(DROPPED);
            }
            // An error page lands like any other, keeping the status it answered with.
            resolve({ status: response.ok ? "ok" : "error", applied: true, envelope });
            if (!layouts) return;
            if (envelope.csrf) flush();
            commit(record, layouts, keepable && response.ok);
            if (first) arrive(visit, nodes);
          },
        });
      } catch (error) {
        visitHard(visit, error);
        resolve(DROPPED);
      }
    });
  }

  // The page itself: a pressed flight's answer, a request, or a plain document a shared
  // cache may hold, each read as the envelope, stream or markup it is. An error answer
  // lands as the page it carries, and only a 409 of another release loads hard.
  async function fetchPage(
    visit: Visit,
    found: Prefetched | undefined,
    signal: AbortSignal,
    answered: () => void,
  ): Promise<void> {
    const { target } = visit;
    const path = pathOf(target);
    try {
      const plainly = history.plain(path);
      if (plainly) found?.flight?.stop();
      // No await without a flight, so the request leaves before another visit starts.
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
        response = await requestPage(target.href, signal);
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
        emitRouter("error", { url: target.href, status: response.status });
      }
      if (streamed) await loadReader();
      const reader = streamed ? kernel.served("read") : undefined;
      if (response.status === 409) visitHard(visit);
      else if (reader)
        await reader(response, {
          signal,
          open: () => undefined,
          land: (_body, parse, inspect) =>
            landEnvelope(visit, parse(), response, inspect),
        });
      else if (!plainly && type === (state.cfg.type ?? CONTENT_TYPE))
        await landEnvelope(visit, kernel.parse(type, await response.text()), response);
      else if (markup) {
        if (!failed) history.share(path);
        await landEnvelope(visit, history.extract(await response.text(), at), response);
      } else if (!failed) {
        if (!streamed) history.remember(at);
        visitHard(visit);
      } else void response.body?.cancel().catch(() => undefined);
    } catch (error) {
      // A whole page adopted from the prefetch stopped this request, the visit goes on.
      if (signal.aborted && !visit.signal.aborted) return;
      visitHard(visit, error);
    }
  }

  // One soft visit: the prefetched or pressed answer if there is one, the page request
  // otherwise, landed through the applier with the history swap around it. An answer it
  // cannot land soft ends in a hard visit of the same URL.
  async function navigate(target: URL, how: How = {}): Promise<void> {
    const { trigger, pop } = how;
    const hit = pop ? undefined : intent()?.take(target.href);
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
      emitRouter("error", { url: target.href, error: signal.reason });
      visit.status = "hard";
      leaveFor(target.href);
    });
    while (kernel.partial.layers.size() > 0)
      kernel.partial.layers.close({ dismiss: true, reason: "navigate" });
    emitRouter("start", { url: target.href });
    markProgress(trigger);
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
        kernel.bounded(pending.answer, adoption.signal).then(
          (kept) => {
            if (!kept) return undefined;
            if (kept.raw.complete === true) {
              page.abort();
              flight?.stop();
            }
            return landEnvelope(visit, kept.raw, kept.response);
          },
          () => undefined,
        );
      // A kept shell lands at once while the page request runs beside it.
      await Promise.all([
        raw && response && landEnvelope(visit, raw, response),
        adopted,
        whole ||
          fetchPage(visit, hit, page.signal, () => {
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
      emitRouter("end", {
        url: visit.url.href,
        status:
          signal.aborted && visit.status === "complete" ? "superseded" : visit.status,
      });
    }
  }

  // An activation waits for the route table as a visit the next visit supersedes.
  async function decide(target: URL, how: How): Promise<void> {
    state.active?.abort();
    const controller = (state.active = new AbortController());
    state.bound = bare(target.href);
    await state.routing;
    if (state.active === controller) {
      state.active = undefined;
      state.bound = "";
    }
    if (controller.signal.aborted) return;
    if (owned(target, how.trigger)) await navigate(target, how);
    else leaveFor(target.href);
  }

  const entryKey = (): string =>
    (host.state() as Partial<Entry> | null | undefined)?.key ?? "";

  const stampEntry = (): void => host.replace(entry("nav", state.key), location.href);

  // The runtime asks the router first on popstate. A pop it owns restores the snapshot
  // or revisits the entry, and a hash move on the same document only scrolls.
  function popped(): Answer | undefined {
    const entry = host.state() as Partial<Entry> | null | undefined;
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
        void navigate(new URL(location.href), {
          pop: true,
          scroll: fresh === undefined,
        });
    };
    return [path, land];
  }

  const seams: HistoryHost = {
    ...kernel,
    settings: () => state.cfg,
    region,
    chain: (list) => (state.chain = list ?? state.chain),
    key: () => state.key,
    ask: (href, signal, extra) => requestPage(href, signal, extra, "prefetch"),
    owned,
    plain: (path) => history.plain(path),
    going: () => state.bound,
    flush,
  };
  const history = makeHistory(seams, listening);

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
    if (!url || !trigger) return;
    const claimed = claim(url, trigger);
    if (claimed === false) return;
    event.preventDefault();
    const how = { trigger, scroll: !trigger.closest(`[${ATTR_SCROLL}=preserve]`) };
    void (claimed ? navigate(url, how) : decide(url, how));
  };

  const refreshKey = (): void => {
    if (kernel.partial.layers.size() === 0) state.key = entryKey() || state.key;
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
    state.key = kept || kernel.uid();
    if (!entry || entry.next === 1) stampEntry();
    style();
    // A bundle that landed before the router booted is built at once.
    intent();
    // A reload of an entry the router wrote returns to its scroll.
    if (kept) settle(() => history.place(kept));
    stop();
    stop = host.listen(onActivation);
    const { routes } = state.cfg;
    if (routes)
      state.routing = loadTable(routes).finally(() => {
        state.routing = undefined;
      });
    emitRouter("end", { url: location.href, status: "complete", initial: true });
    // The intent chunk marks the active links of the containers no render marked, so a
    // page holding one fetches it at once rather than once idle.
    if (unmarked(state.cfg).length > 0) void loadIntent();
    const idle = (): void => {
      void loadIntent();
      void loadReader();
    };
    const view = window as Partial<Window>;
    if (view.requestIdleCallback) view.requestIdleCallback(idle, { timeout: IDLE });
    else setTimeout(idle);
  };

  kernel.serve("slot", region);
  kernel.serve("pop", popped);
  kernel.hook("before", ORDER_CLEAR, ({ response }) => {
    if (!says(response, ROUTER_CLEAR)) return;
    flush();
    state.snap = false;
  });
  doc.addEventListener(
    "partial:before-request",
    (event) => {
      if ((event as CustomEvent<{ method: string }>).detail.method !== "GET") flush();
    },
    listening,
  );
  doc.addEventListener("partial:layer-accepted", refreshKey, listening);
  doc.addEventListener("partial:layer-dismissed", refreshKey, listening);
  addEventListener(
    "hashchange",
    () => {
      if (host.state()) return;
      state.key = kernel.uid();
      stampEntry();
    },
    listening,
  );
  kernel.onReady(boot);
  // The harness tears a router down between cases, a page keeps its one router.
  TEST: listening.signal?.addEventListener("abort", () => stop());

  return {
    async visit(href, options = {}) {
      const target = kernel.webUrl(href, doc);
      if (target === undefined) return;
      const url = new URL(target);
      if (owned(url)) return navigate(url, options);
      host.assign(target);
    },
    async prefetch(href) {
      const target = kernel.webUrl(href, doc);
      if (target !== undefined) await (await loadIntent())?.prefetch(target);
    },
    flush,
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
