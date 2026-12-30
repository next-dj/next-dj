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
import type { Act } from "./leave";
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
  none,
  says,
} from "./protocol";
import type { Entry, PartialError } from "./protocol";
import { isPage, readTable } from "./routes";
import type { Table } from "./routes";
import { getUrl } from "./submit";
import type { Answer } from "./navigation";
import type { Outcome } from "./wire";

export interface RouterHost {
  listen(on: (event: Event) => void): () => void;
  /** Call back each time the scroll height changes, until the signal aborts. */
  grown(on: () => void, signal: AbortSignal): void;
  state(): unknown;
  replace(state: Entry, href: string): void;
  /** Move to a place on the page on screen, scrolling to it however often asked. */
  jump(href: string): void;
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

// What the router takes of the kernel for itself and for the chunks it hands seams to.
type Shared =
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
  | "order"
  | "asked"
  | "now"
  | "backoff"
  | "move";

/** The seams the router hands its history and the intent chunk. */
export interface HistoryHost extends Pick<Kernel, Shared> {
  partial: Pick<PartialSurface, "apply" | "layers" | "refresh">;
  settings: () => Settings;
  context: () => Readonly<Record<string, unknown>>;
  region: (target: Target) => Bounds | undefined;
  chain: (next?: Layout[]) => Layout[];
  key: () => string;
  ask: (
    href: string,
    signal: AbortSignal,
    extra?: Record<string, string>,
    redirect?: RequestRedirect,
  ) => Promise<Response>;
  owned: (url: URL, el?: Element) => boolean;
  plain: (path: string) => boolean;
  /** The bare URL of the visit in flight, a page no prefetch asks for beside it. */
  going: () => string;
  /** The count of mutations and cleared sessions, NaN while a mutation is in flight. */
  epoch: () => number;
  /** Drop the pages held for the session an answer has just ended. */
  flush: () => void;
}

/** The prefetch of the intent chunk, the cache a visit takes its answer from. */
export interface Prefetcher {
  take(href: string): Prefetched | undefined;
  prefetch(href: string): Promise<void>;
  /** Drop every answer and wish but the queued links in view, sent at once by stay. */
  drop(stay?: boolean): void;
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
  | Shared
  | "partial"
  | "context"
  | "onReady"
  | "load"
  | "module"
  | "fire"
  | "sweep"
  | "activation"
  | "inPlace"
  | "submitZones"
  | "bounded"
  | "act"
  | "leave"
  | "leaving"
  | "once"
  | "touched"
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
  url?: Partial<UrlPatch>;
  away?: string;
  broken: boolean;
  layer: boolean;
}

// A visit from its activation to its end, however often its page is asked for.
interface Trip {
  target: URL;
  how: How;
  act: Act;
  // Its act and those of the visits whose place it took, open for what waits for them.
  open: Act[];
  // Whether router:before let it through, which it hears of once. No pop asks.
  passed: boolean;
  replace: boolean;
  // The attempt under way, none while the visit waits for a mutation.
  controller?: AbortController | undefined;
  // The mutations in flight whose write its page may lack, and how those that ended did,
  // LEFT for one that takes the page away.
  waits: Set<Act>;
  ended: string[];
  // Whether a mutation has stopped it, and whether one it was asked beside had it asked
  // for again. Each happens once, so no run of mutations holds a visit back for good.
  held?: boolean;
  redone?: boolean;
  // Whether an envelope of it is on screen, in place of the page it leaves.
  landed?: boolean;
  // The answer that holds the whole page once it came, and whether that page is shown.
  whole?: Response | undefined;
  shown?: boolean;
  // The fields touched as its first envelope landed, so a later one keeps the newer.
  touched: number;
}

// One attempt of a visit at its page and what it learnt so far.
interface Visit {
  trip: Trip;
  controller: AbortController;
  signal: AbortSignal;
  // The epoch it was asked in.
  asked: number;
  // Whether an envelope of it has come, on screen once its styles have loaded.
  came?: boolean;
  // The URL the answer came from, a redirect moving it off the target.
  url: URL;
  // The entry the visit leaves, whose snapshot and scroll it saves.
  from: string;
  status: string;
  disarm: () => void;
}

const nothing = (): void => undefined;
const IDLE = 2000;
// How long a scroll restore waits for the page to grow tall enough.
const SETTLE = 5000;
const DROPPED = none("dropped");
const BUSY = "aria-busy";
const LEFT = "left";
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
  let stop = nothing;
  let styled = false;
  let cfg: Settings = {};
  // The layouts on screen, outer first, which a navigation declares to the server.
  let chain: Layout[] = [];
  // The key of the history entry on screen, the one its snapshot and scroll live under.
  let key = "";
  // The path the router last committed, so a pop to the same document is a hash move.
  let shown = "";
  // Whether the page on screen may be snapshotted when the visitor leaves it.
  let snap = true;
  let focus: RouterOptions["focus"];
  let announce: RouterOptions["announce"];
  let prefetcher: Prefetcher | undefined;
  // The route table of the pages scope, undefined until it has loaded.
  let table: Table | undefined;
  // The load of the table while it is on its way.
  let routing: Promise<void> | undefined;
  // The visit on its way, kept until it ends or the next one takes its place.
  let going: Trip | undefined;
  // The mutations and cleared sessions so far, and the mutations in flight.
  let changes = 0;
  let writes = 0;
  // The mutations in flight the visitor started.
  const acts = new Set<Act>();
  // Stop the scroll restore still waiting for the page to grow.
  let unscroll = nothing;
  // Clears the progress marks of the visits since the last commit.
  let unmark = nothing;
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
          found.url = op;
          break;
        case "context":
          if (op.replace === true && isRecord(op.data))
            blank(op.data, kernel.context());
      }
    }
    return found;
  }

  // A page left unfinished on screen is loaded even after a later action moved it.
  function leaveFor(href: string, { act, landed }: Trip): void {
    const url = kernel.webUrl(href, document);
    if (!url) return;
    if (landed && !act.leads()) kernel.once("", url);
    else act.leave(url);
  }

  // Whether a URL names a place on the page on screen, an empty fragment its top.
  const jumps = ({ href }: URL): boolean =>
    href.includes("#") && bare(href) === bare(location.href);

  const epoch = (): number => (writes > 0 ? NaN : changes);

  function flush(stay?: boolean): void {
    history.flush();
    prefetcher?.drop(stay);
  }

  // A page asked before the session changed counts as asked before a mutation.
  function clear(): void {
    changes += 1;
    flush();
  }

  const region = (target: Target): Bounds | undefined =>
    locate(document, chain, target);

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
      table = readTable(await kernel.bounded(response.json(), signal));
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
    const inside = !!el?.closest(`[${ATTR_ROUTER}]`);
    const owns =
      url.origin === location.origin &&
      !jumps(url) &&
      !el?.closest(OFF) &&
      ("routes" in cfg || !el || cfg.scope !== "opt_in" || inside) &&
      !cfg.exclude?.some((excluded) => url.pathname.startsWith(excluded)) &&
      !history.foreign(pathOf(url));
    if (!owns || !("routes" in cfg) || inside) return owns;
    return table || !routing ? isPage(table, url) : undefined;
  }

  const owned = (url: URL, el?: Element): boolean => claim(url, el) === true;

  // A navigation names the layouts on screen, so the server sends only the slot that
  // changed. The declaration stays under the 1 KB the server reads of the header.
  function requestPage(
    href: string,
    signal: AbortSignal,
    extra?: Record<string, string>,
    redirect?: RequestRedirect,
  ): Promise<Response> {
    const declared = chain
      .slice(0, MAX_LAYOUTS)
      .map(([id, digest]) => `${id}.${digest}`);
    while (declared.join().length > 1024) declared.pop();
    return kernel.exchange(href, {
      signal,
      kind: extra ? "prefetch" : "navigation",
      redirect,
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
    kernel.served("read") ?? kernel.load("boundaries", cfg.boundaries);

  // The prefetch of the intent chunk, built once its bundle has evaluated.
  const intent = (): Prefetcher | undefined =>
    (prefetcher ??= kernel.module("intent")?.(seams));

  // The prefetch is an enhancement, so a visit never waits for its chunk.
  async function loadIntent(): Promise<Prefetcher | undefined> {
    await kernel.load("intent", cfg.intent);
    return intent();
  }

  // The innermost slot is what changes on screen, so it alone is marked busy, once the
  // visit outlives the progress delay so a quick one shows no bar.
  function markProgress(trigger: Element | undefined): void {
    const area = region({ slot: chain.at(-1)?.[0] ?? "" })?.[0] ?? document.body;
    const html = document.documentElement;
    trigger?.setAttribute(ATTR_PENDING, "");
    const timer = setTimeout(
      () => {
        html.setAttribute(ATTR_NAVIGATING, "");
        area.setAttribute(BUSY, "true");
      },
      (cfg.progress_delay ?? 0.15) * 1000,
    );
    const previous = unmark;
    unmark = () => {
      unmark = nothing;
      previous();
      clearTimeout(timer);
      trigger?.removeAttribute(ATTR_PENDING);
      html.removeAttribute(ATTR_NAVIGATING);
      area.removeAttribute(BUSY);
    };
  }

  function visitHard(visit: Visit, error?: unknown, away?: string): void {
    if (visit.signal.aborted) return;
    visit.controller.abort();
    fail(visit, error, away);
  }

  function fail(visit: Visit, error?: unknown, away?: string): void {
    const { trip } = visit;
    const { href } = trip.target;
    if (error !== undefined) emitRouter("error", { url: href, error });
    visit.status = "hard";
    leaveFor(away ?? href, trip);
  }

  // Record what a landed navigation envelope says about the page now on screen.
  function commit(
    record: Record<string, unknown>,
    layouts: Sent[],
    keepable: boolean,
    under: unknown,
  ): void {
    chain = layouts.map(([id, digest, responseId], index) => [
      id,
      digest,
      responseId ?? chain[index]?.[2] ?? "",
    ]);
    snap = keepable;
    kernel.sweep();
    // The entry on screen is the one of the layer over the page.
    if (under) return;
    shown = pathOf(location);
    if (record.shared === true) history.share(shown);
    key = entryKey();
  }

  // A scroll the page is too short for lands as the page grows, until the deadline, a
  // scroll the restore did not make, a press or a key, or another navigation.
  function settle(restore: () => boolean, again = restore): void {
    unscroll();
    if (restore()) return;
    const controller = new AbortController();
    const { signal } = controller;
    const stop = (unscroll = (): void => controller.abort());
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
    const { pop, scroll } = visit.trip.how;
    const { hash } = visit.url;
    // A fragment still missing is waited for, with no jump back to the top as it grows.
    if (scroll !== false && pop) settle(() => history.place(visit.from));
    else if (scroll !== false)
      settle(
        () => history.top(hash),
        () => history.reveal(hash),
      );
    if (pop || scroll === false || !(focus ?? history.focus)(nodes))
      (announce ?? history.announce)(document.title);
    unmark();
    emitRouter("commit", { url: visit.url.href });
  }

  // Land one envelope of the visit. The first one swaps the slot and moves focus and
  // scroll, a later one (the whole page behind a prefetched shell) only fills it.
  function landEnvelope(
    visit: Visit,
    raw: unknown,
    response: Response,
    whole: boolean,
    inspect?: (detail: BeforeApply) => void,
  ): Promise<Outcome> {
    const { trip } = visit;
    const { act, target } = trip;
    const { pop, scroll } = trip.how;
    return new Promise((resolve) => {
      const first = !trip.landed && !visit.came;
      // Behind a shell, or a snapshot Back has placed, it is the page on screen once more,
      // which the visitor did not ask for again.
      const behind = !first || (pop && scroll === false);
      const under = (): unknown => behind && kernel.partial.layers.size();
      visit.came = true;
      // A later action moved the page this visit was to replace.
      if (first && !act.leads()) visit.controller.abort();
      // An answer of an attempt a mutation stopped leaves the next one to bring the page.
      if (whole && !visit.signal.aborted) trip.whole = response;
      const record: Record<string, unknown> = isRecord(raw) ? raw : {};
      const layouts = readChain(record.layouts);
      const keepable = !says(response, ROUTER_NO_SNAPSHOT);
      const { slotted, away, broken, layer, url } = plan(
        Array.isArray(record.ops) ? (record.ops as Steered[]) : [],
        trip.replace || !first,
        target.hash,
      );
      // A new body would drop the dialogs of the layers, which hang off it.
      const shaped =
        (layouts ?? (layer && cfg.intercept === "links")) &&
        !(slotted?.target.body && under());
      if (visit.signal.aborted || broken || !shaped) {
        if (says(response, ROUTER_CLEAR)) clear();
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
        const motion = pop ? "back" : trip.replace ? "replace" : "forward";
        const turn =
          first && slotted
            ? history.swap(record, slotted.op, slotted.bounds, motion)
            : undefined;
        kernel.partial.apply(record, {
          response,
          place: kernel.order().place({
            kind: behind ? "quiet" : "page",
            at: kernel.asked(response),
            live: () => !visit.signal.aborted,
          }),
          // The address the page has by now, which its title goes to.
          owner:
            pop || behind ? kernel.partial.layers.urlFor(document.body) : undefined,
          snapshot: first ? undefined : trip.touched,
          // The slot is saved and the transition held before the ops replace it.
          inspect: (detail) => {
            const { hold } = detail;
            if (first && !pop)
              history.leave(visit.from, snap ? slotted?.target : undefined);
            turn?.hold(hold);
            const nodes = slotted ? between(slotted.bounds) : [];
            emitRouter("before-swap", { url: visit.url.href, layouts, hold, nodes });
            inspect?.(detail);
          },
          // The bar belongs to the layer over the page, or to a filter of it sent since,
          // which is told right ahead of the ops, as they may wait for a stylesheet.
          before: () => {
            turn?.before();
            const moved = pathOf(location) !== shown;
            const stays = moved && visit.url.pathname === location.pathname;
            if (url && behind && (stays || under())) delete url.href;
          },
          done: ({ envelope, ok, nodes = [] }) => {
            turn?.after(envelope, nodes, ok);
            if (!ok) {
              visitHard(visit, new Error("not applied"));
              return resolve(DROPPED);
            }
            // An error page lands like any other, keeping the status it answered with.
            resolve({ status: response.ok ? "ok" : "error", applied: true, envelope });
            // The deadline of a shell goes on for the whole page behind it.
            if (whole || !layouts) visit.disarm();
            if (first) trip.touched = kernel.touched();
            trip.landed = true;
            act.land();
            if (layouts) {
              if (envelope.csrf) flush();
              const kept = keepable && response.ok && visit.asked === epoch();
              commit(record, layouts, kept, under());
              if (whole) trip.shown = true;
              if (first) arrive(visit, nodes);
            }
            release(trip);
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
    const { target } = visit.trip;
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
        type === "text/html" && (plainly || failed || cfg.foreign === "extract");
      if (failed) {
        visit.status = "error";
        emitRouter("error", { url: target.href, status: response.status });
      }
      if (streamed) await loadReader();
      const reader = streamed ? kernel.served("read") : undefined;
      if (response.status === 409) visitHard(visit);
      else if (reader)
        await reader(response, {
          place: (live) =>
            kernel
              .order()
              .place({ kind: "quiet", at: kernel.asked(response), live, fill: true }),
          signal,
          open: () => undefined,
          land: (_body, parse, inspect) =>
            landEnvelope(visit, parse(), response, true, inspect),
        });
      else if (!plainly && type === (cfg.type ?? CONTENT_TYPE)) {
        const raw = kernel.parse(type, await response.text());
        await landEnvelope(visit, raw, response, true);
      } else if (markup) {
        if (!failed) history.share(path);
        const raw = history.extract(await response.text(), at);
        await landEnvelope(visit, raw, response, true);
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
  async function navigate(trip: Trip): Promise<void> {
    const { target } = trip;
    const { trigger, pop } = trip.how;
    const again = trip.landed === true;
    const hit = pop || again ? undefined : intent()?.take(target.href);
    // A vetoed or an overtaken visit stops what the prefetch still has on its way.
    const drop = (): void => {
      hit?.flight?.stop();
      hit?.pending?.stop();
    };
    const first = !trip.passed;
    const passed = passes(trip, !!hit);
    // The document on its way would replace this page, and only another one stops it.
    const late = passed && !pop && !again && kernel.leaving();
    if (late) leaveFor(target.href, trip);
    if (late || !passed) {
      close(trip);
      return drop();
    }
    const controller = attempt(trip);
    if (!again) unscroll();
    const { signal } = controller;
    signal.addEventListener("abort", drop);
    const visit: Visit = {
      trip,
      controller,
      signal,
      asked: epoch(),
      url: target,
      from: key,
      status: "complete",
      // A server that never answers costs a hard visit, not a page stuck navigating.
      disarm: kernel.arm(controller),
    };
    signal.addEventListener("abort", () => {
      const reason = signal.reason as Error;
      if (reason.name === "TimeoutError") fail(visit, reason);
    });
    // Its entry takes the place of what the layers wrote, also when asked for again. A
    // layer over a page already on screen was opened from it and stays.
    while (!again && kernel.partial.layers.size() > 0) {
      trip.replace = true;
      kernel.partial.layers.close({ dismiss: true, reason: "navigate" });
    }
    // What the form of a visit that runs again waits with now is newer than its submit.
    emitRouter("start", { url: target.href, trigger: first ? trigger : undefined });
    if (!again) markProgress(trigger);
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
            const complete = kept.raw.complete === true;
            if (complete) {
              page.abort();
              flight?.stop();
            }
            return landEnvelope(visit, kept.raw, kept.response, complete);
          },
          () => undefined,
        );
      // A kept shell lands at once while the page request runs beside it.
      await Promise.all([
        raw && response && landEnvelope(visit, raw, response, whole),
        adopted,
        whole ||
          fetchPage(visit, hit, page.signal, () => {
            adoption.abort();
            pending?.stop();
          }),
      ]);
    } finally {
      visit.disarm();
      if (trip.controller === controller) close(trip);
      emitRouter("end", {
        url: visit.url.href,
        status:
          signal.aborted && visit.status === "complete" ? "superseded" : visit.status,
      });
    }
  }

  // A pop needs no leave of the page and writes no entry, as the browser moved already.
  function setOut(target: URL, how: How = {}): Trip {
    const act = kernel.act();
    const passed = how.pop === true;
    const replace = passed || how.replace === true;
    return {
      target,
      how,
      act,
      open: [act],
      passed,
      replace,
      waits: new Set(),
      ended: [],
      touched: 0,
    };
  }

  // Whether the page lets a visit go on, asked through router:before.
  const passes = (trip: Trip, cached = false): boolean =>
    (trip.passed ||= kernel.fire(
      "router:before",
      { url: trip.target.href, trigger: trip.how.trigger, cached },
      true,
    ));

  // Stop the attempt of a visit, which tells by the controller that it no longer holds.
  function halt(trip: Trip): void {
    trip.controller?.abort();
    trip.controller = undefined;
  }

  // Start an attempt of a visit, which takes the place of the one on its way.
  function attempt(trip: Trip): AbortController {
    const last = going;
    going = trip;
    if (last) halt(last);
    if (last && last !== trip) trip.open.push(...last.open.splice(0));
    if (!trip.held && !trip.redone) trip.waits = new Set(acts);
    return (trip.controller = new AbortController());
  }

  function release(trip: Trip): void {
    for (const act of trip.open) act.end();
  }

  // The acts end after the marks go, as a leave that still waits puts its own back.
  function close(trip: Trip): void {
    if (going === trip) {
      going = undefined;
      unmark();
    }
    release(trip);
  }

  // An activation waits for the route table as a visit the next visit supersedes.
  async function decide(trip: Trip): Promise<void> {
    const controller = attempt(trip);
    await routing;
    if (trip.controller !== controller) return;
    if (owned(trip.target, trip.how.trigger)) return navigate(trip);
    leaveFor(trip.target.href, trip);
    close(trip);
  }

  // Ask again for a visit the mutations it waits for left in place, so the page shows
  // what they wrote. A failed one keeps the visitor on the page of its message, but for a
  // pop, whose address moved already, and a prefetched shell, which never stays one.
  function proceed(trip: Trip): void {
    const { act, ended, how, landed } = trip;
    const { layers } = kernel.partial;
    const left = ended.includes(LEFT);
    // What asked to leave may end in a download, so the shell loads by itself then.
    if (left && landed) kernel.once("");
    const failed = !how.pop && ended.some((status) => status !== "ok");
    if (left || (!landed && (failed || !act.leads()))) return close(trip);
    // A pop moved the address at once, and a filter over its snapshot may have since.
    if (landed || how.pop) {
      trip.target = new URL(location.href);
      if (layers.size() > 0)
        trip.target = new URL(layers.urlFor(doc.body), location.href);
      trip.replace = true;
    }
    void start(trip.passed, trip);
  }

  // Set out at once for a page known to be one, else once the route table tells.
  const start = (known: boolean | undefined, trip: Trip): Promise<void> =>
    (known ? navigate : decide)(trip);

  // Stop the attempt of a visit for the mutations around it.
  function hold(trip: Trip): void {
    halt(trip);
    trip.waits.clear();
    trip.ended = [];
  }

  // A mutation stops the visit whose page has not come, which waits for it and for those
  // that start before the first of them ends. A page asked for beside a mutation that
  // wrote meanwhile is asked for again too, but never once it is on screen, where its
  // scripts and the visitor may have changed it.
  function onMutation(act: Act | undefined): (outcome: Outcome) => void {
    writes += 1;
    changes += 1;
    if (act) {
      acts.add(act);
      if (going && !going.whole) {
        if (going.controller && !going.held) {
          hold(going);
          going.held = true;
        }
        if (!going.controller && !going.ended[0]) going.waits.add(act);
      }
    }
    flush();
    return ({ status }) => {
      writes -= 1;
      flush(!act?.left);
      const trip = going;
      if (!act || !acts.delete(act) || !trip?.waits.delete(act) || trip.whole) return;
      if (act.left) trip.ended.push(LEFT);
      else if (status !== "dropped") trip.ended.push(status);
      if (trip.waits.size > 0) return;
      if (trip.controller) {
        if (trip.ended.includes(LEFT) || !trip.ended.includes("ok")) return;
        hold(trip);
        trip.redone = true;
      }
      proceed(trip);
    };
  }

  const entryKey = (): string =>
    (host.state() as Partial<Entry> | null | undefined)?.key ?? "";

  const stampEntry = (): void => host.replace(entry("nav", key), location.href);

  // The runtime asks the router first on popstate. A pop it owns restores the snapshot
  // or revisits the entry, and a hash move on the same document only scrolls.
  function popped(): Answer | undefined {
    const entry = host.state() as Partial<Entry> | null | undefined;
    const from = key;
    // A traversal leaves the visit whose scroll may still wait for the page to grow.
    unscroll();
    if (entry?.next === 1) key = entry.key ?? "";
    if (pathOf(location) === shown) {
      if (location.hash) history.top(location.hash);
      return undefined;
    }
    if (entry?.next !== 1) return undefined;
    const path = (shown = pathOf(location));
    const land = (): void => {
      const fresh = history.pop(from, key, snap, path);
      const how = { pop: true, scroll: fresh === undefined };
      const trip = setOut(new URL(location.href), how);
      // Until its page lands the screen shows a stale copy or the page of another entry.
      snap = fresh === true;
      if (!snap) return void navigate(trip);
      attempt(trip);
      trip.act.land();
      close(trip);
    };
    return [path, land];
  }

  const seams: HistoryHost = {
    ...kernel,
    settings: () => cfg,
    region,
    chain: (list) => (chain = list ?? chain),
    key: () => key,
    ask: requestPage,
    owned,
    plain: (path) => history.plain(path),
    going: () => bare(going?.target.href ?? ""),
    epoch,
    flush: clear,
  };
  const history = makeHistory(seams, listening);

  const onActivation = (event: Event): void => {
    const el = event.target instanceof Element ? event.target : null;
    let trigger = el;
    let url: URL | undefined;
    if (event.type === "submit")
      url = getUrl(event, kernel, kernel.partial.layers.urlFor, false);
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
    void start(claimed, setOut(url, how));
  };

  const refreshKey = (): void => {
    if (kernel.partial.layers.size() === 0) key = entryKey() || key;
  };

  // The progress bar rides the router, so a page the router does not serve has none.
  const style = (): void => {
    if (styled || !cfg.progress) return;
    styled = true;
    const sheet = doc.createElement("style");
    if (kernel.nonce) sheet.nonce = kernel.nonce;
    sheet.textContent = PROGRESS;
    doc.head.append(sheet);
  };

  const boot = (): void => {
    const context = kernel.context();
    cfg = isRecord(context.$router) ? context.$router : {};
    chain = layoutsOf(doc);
    snap = cfg.snapshot !== false;
    shown = pathOf(location);
    const entry = host.state() as Partial<Entry> | null | undefined;
    const kept = entry?.next === 1 ? (entry.key ?? "") : "";
    key = kept || kernel.uid();
    if (!entry || entry.next === 1) stampEntry();
    style();
    // A bundle that landed before the router booted is built at once.
    intent();
    // A reload of an entry the router wrote returns to its scroll.
    if (kept) settle(() => history.place(kept));
    stop();
    stop = host.listen(onActivation);
    const { routes } = cfg;
    if (routes)
      routing = loadTable(routes).finally(() => {
        routing = undefined;
      });
    emitRouter("end", { url: location.href, status: "complete", initial: true });
    // The intent chunk marks the active links of the containers no render marked, so a
    // page holding one fetches it at once rather than once idle.
    if (unmarked(cfg).length > 0) void loadIntent();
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
    clear();
    snap = false;
    // A visit asked for before the session changed goes on as a document, unless its page
    // is on screen or is the one landing now, as an answer never stops itself.
    const trip = going;
    const { whole } = trip ?? {};
    if (!trip?.controller || (whole && (trip.shown || whole === response))) return;
    halt(trip);
    trip.act.over = true;
    if (passes(trip)) leaveFor(trip.target.href, trip);
    close(trip);
  });
  kernel.serve("mutation", onMutation);
  doc.addEventListener("partial:layer-accepted", refreshKey, listening);
  doc.addEventListener("partial:layer-dismissed", refreshKey, listening);
  addEventListener(
    "hashchange",
    () => {
      if (host.state()) return;
      key = kernel.uid();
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
      const claimed = claim(url);
      if (claimed !== false) return start(claimed, setOut(url, options));
      if (jumps(url)) host.jump(target);
      else kernel.leave(target);
    },
    async prefetch(href) {
      const target = kernel.webUrl(href, doc);
      if (target === undefined) return;
      const made = await loadIntent();
      // Without the table no page is known to be one, so nothing would be fetched.
      await routing;
      await made?.prefetch(target);
    },
    flush: () => flush(true),
    configure(options) {
      focus = options.focus ?? focus;
      announce = options.announce ?? announce;
      if (options.host) {
        stop();
        host = options.host;
        stop = host.listen(onActivation);
      }
    },
  };
}
