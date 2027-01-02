// Shared test doubles for the seams more than one suite drives. Imported only
// from *.test.ts files, so the bundle built from next.ts never ships them.

import { vi } from "vitest";
import { defaultClock, defaultHistory, defaultMove } from "./adapters";
import { Applier } from "./apply";
import type { ApplyDeps, LayerBridge } from "./apply";
import { lazyChunk } from "./chunks";
import type { Lazy, LazyModule } from "./chunks";
import { mintCsrf } from "./csrf";
import { createDirtyTracker } from "./dirty";
import type { Fill } from "./drain";
import { createForms } from "./forms";
import type { Forms, FormsDeps } from "./forms";
import { createLayers } from "./layers";
import type { DialogAdapter, LayerDeps } from "./layers";
import { createLeaves } from "./leave";
import type { Leaves, LeavesDeps, SessionStore } from "./leave";
import { createOrder } from "./order";
import type { Order, OrderDeps, Place } from "./order";
import { createPages } from "./pages";
import type { HistoryAdapter, Pages, PagesDeps } from "./pages";
import { createPartial } from "./partial";
import type { PartialAdapters, PartialDeps, PartialRequest } from "./partial";
import {
  CONTENT_TYPE,
  HEADER_ZONE,
  NEVER,
  PROTOCOL,
  REQUEST_TIMEOUT_MS,
  absolute,
  fire,
  holding,
  verdictOf,
} from "./protocol";
import type { Dispatch, Fire, PageUrl } from "./protocol";
import type { HistoryHost } from "./router";
import { createSse } from "./sse";
import { createStack } from "./stack";
import type { Stack } from "./stack";
import { markBusy } from "./state";
import type { Position, Transport, TransportSink } from "./stream";
import { createTriggers } from "./triggers";
import type { Sent, TriggerDeps, TriggerRequest, Triggers } from "./triggers";
import { Wire, waitOut } from "./wire";
import { createWebSocketTransport } from "./ws";
import { createZones } from "./zones";
import type { SseDeps, VisibilityAdapter } from "./sse";
import type { Clock, Errand, FetchAdapter, Outcome, WireDeps } from "./wire";

// A URL as a producer resolves it on the page now, a leading `/` a path on its origin.
export const resolved = (url: string): PageUrl =>
  absolute(
    new URL(url.startsWith("/") ? location.origin + url : url, document.baseURI),
  );

// Lets every promise already settled run its callbacks.
export async function flush(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

// jsdom times every frame of a window by one timer, and a timer left on the fake clock
// stops each later frame, so the clock runs one frame more before the real one is back.
export function restoreTimers(): void {
  if (vi.isFakeTimers()) vi.advanceTimersByTime(17);
  vi.useRealTimers();
}

// The store of the loop guard over a map, which a suite hands from page to page.
export function memorySession(): SessionStore {
  const store = new Map<string, string>();
  return {
    get: (key) => store.get(key) ?? null,
    set: (key, value) => void store.set(key, value),
  };
}

// The same store, which takes nothing more once a suite fills it up.
export function fillingSession(): SessionStore & { fill(): void } {
  const store = memorySession();
  let full = false;
  return {
    get: (key) => store.get(key),
    set(key, value) {
      if (!full) store.set(key, value);
    },
    fill() {
      full = true;
    },
  };
}

const nothing = (): undefined => undefined;
const no = (): boolean => false;
const yes = (): boolean => true;

// The fire a module takes, over the recorder a suite reads as the bus.
export const fireOf =
  (dispatch: Dispatch = nothing, doc: Document = document): Fire =>
  (...args) =>
    fire(doc, dispatch, ...args);

// The owner of the leaves over quiet loads. No leave counts as under way by default, so
// a suite reads every load the runtime asks for.
export function leavesOf(over: Partial<LeavesDeps> = {}): Leaves {
  return createLeaves({
    navigate: nothing,
    reload: nothing,
    session: memorySession(),
    timeout: () => -1,
    backoff: (_attempt, cap) => cap,
    unsaved: no,
    ...over,
  });
}

// The pages of a screen with no layer over the history of jsdom, loading no document.
export function pagesOf({
  dispatch,
  ...over
}: Partial<Omit<PagesDeps, "fire">> & { dispatch?: Dispatch | undefined } = {}): Pages {
  const { reload = nothing } = over;
  return createPages({
    fire: fireOf(dispatch, over.document),
    history: defaultHistory(),
    dismiss: nothing,
    step: nothing,
    pop: reload,
    hop: nothing,
    ...over,
    reload,
  });
}

// A history kept in memory, as a shell of its own keeps it, whose steps land at once.
export function memoryHistory(
  url = location.href,
): HistoryAdapter & { go(steps: number): void; urls(): string[] } {
  const entries: [state: unknown, url: string][] = [[null, url]];
  const heard = new Set<() => void>();
  let at = 0;
  const shown = () => entries[at] as [state: unknown, url: string];
  return {
    url: () => shown()[1],
    state: () => structuredClone(shown()[0]),
    push(state, to) {
      entries.splice((at += 1), entries.length, [state, to]);
    },
    replace(state, to) {
      entries[at] = [state, to];
    },
    listen(on) {
      heard.add(on);
      return () => void heard.delete(on);
    },
    go(steps) {
      at += steps;
      for (const on of heard) on();
    },
    urls: () => entries.map(([, to]) => to),
  };
}

// The pages the wire asks about on a screen with no layer and no zone.
export const basePageOnly = (
  over: Partial<WireDeps["pages"]> = {},
): WireDeps["pages"] => ({
  zone: () => null,
  showing: nothing,
  gone: (el) => () => (el?.isConnected ? undefined : el),
  pathFor: () => location.pathname + location.search,
  hostPathFor: nothing,
  ...over,
});

type WireSeams = "fetch" | "onEnvelope" | "csrf";

// The wire of a page with no version, stream, tunnel or layer. It takes a request as a
// caller spells it, so a suite writes its paths plainly, and its events reach the
// recorder alone.
export class PlainWire extends Wire {
  constructor({
    dispatch,
    ...over
  }: Partial<Omit<WireDeps, "fire">> &
    Pick<WireDeps, WireSeams> & { dispatch: Dispatch }) {
    super({
      fire(event, detail) {
        dispatch(event, detail);
        return true;
      },
      timeout: () => REQUEST_TIMEOUT_MS,
      leaves: leavesOf(),
      mutation: nothing,
      version: () => "",
      dirty: { snapshot: () => 0, sent: nothing },
      renew: yes,
      echo: { remember: nothing, forget: nothing },
      tunnel: nothing,
      pages: basePageOnly(),
      look: nothing,
      reader: nothing,
      ...over,
    });
  }

  override fetch(request: PartialRequest, errand?: Errand): Promise<Outcome> {
    return super.fetch({ ...request, url: resolved(request.url) }, errand);
  }
}

// Holds every pending timer with a working clearTimeout, so a duplicate chain
// shows up as pending() above one. tick() drains the due set before re-arms.
export function manualPollClock(): Clock & {
  tick(): void;
  pending(): number;
  setNow(ms: number): void;
  intervals: number[];
} {
  let now = 0;
  let handles = 0;
  const timers = new Map<number, () => void>();
  const intervals: number[] = [];
  return {
    now: () => now,
    setTimeout: (handler, ms) => {
      handles += 1;
      timers.set(handles, handler);
      intervals.push(ms);
      return handles;
    },
    clearTimeout: (handle) => {
      timers.delete(handle);
    },
    tick() {
      const due = Array.from(timers.values());
      timers.clear();
      for (const handler of due) handler();
    },
    pending: () => timers.size,
    setNow(ms) {
      now = ms;
    },
    intervals,
  };
}

// Holds every onChange subscriber, since the SSE bridge and poll triggers share it.
export function manualVisibility(): VisibilityAdapter & {
  setHidden(v: boolean): void;
} {
  let hidden = false;
  const listeners = new Set<() => void>();
  return {
    hidden: () => hidden,
    onChange(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    setHidden(v) {
      hidden = v;
      for (const listener of listeners) listener();
    },
  };
}

/** A pipe a suite plays by hand, over the sink its owner gave it. */
export interface PlayedPipe {
  url: string;
  position: Position;
  sink: TransportSink;
  closed: boolean;
  open(): void;
  message(data: string): void;
  // A control frame by the name an event stream gives it.
  control(name: string, data: string): void;
}

// A transport that answers nothing by itself, with every pipe it opened.
export function playedTransport(name = "sse"): {
  adapter: Transport;
  opened: PlayedPipe[];
} {
  const opened: PlayedPipe[] = [];
  const adapter: Transport = {
    name,
    open(url, sink, position) {
      const pipe: PlayedPipe = {
        url,
        position,
        sink,
        closed: false,
        open: () => sink.open(0),
        message: (data) => sink.patches(data),
        control(event, data) {
          if (event === "next-hello") sink.hello(data);
          else if (event === "next-skip") sink.skip(data);
        },
      };
      opened.push(pipe);
      return { close: () => void (pipe.closed = true) };
    },
  };
  return { adapter, opened };
}

const noPause = (): number => 0;

// What a transport and the owner of a stream ask of the wire, all of it at rest, and of
// the pages, which are those of the document as it stands.
export const streamSeams = {
  get pages() {
    return pagesOf();
  },
  wire: {
    now: () => performance.now(),
    heed: nothing,
    report: nothing,
    after: noPause,
    named: noPause,
    grown: noPause,
    backoff: noPause,
  },
} satisfies Partial<SseDeps>;

// The lookup of a page with no layer, the first match of the document.
export const selectorIn: Pages["find"] = (selector) => document.querySelector(selector);
export const zoneIn: Pages["zone"] = (name) =>
  selectorIn(holding("data-next-zone", name));

export function stubBridge(overrides: Partial<LayerBridge> = {}): LayerBridge {
  return {
    open: vi.fn<LayerBridge["open"]>(() => Promise.resolve()),
    close: vi.fn<LayerBridge["close"]>(),
    toast: vi.fn<LayerBridge["toast"]>(() => document.createElement("div")),
    ...overrides,
  };
}

// The marks of a page with no layer, whose zones no refresh asks about by default.
export const orderOf = (look: OrderDeps["look"] = nothing): Order =>
  createOrder({ pages: { zone: zoneIn }, look });

// The place of an answer that may write everything.
export const placeOf = (over: Partial<Place> = {}): Place => ({
  page: false,
  live: yes,
  read: nothing,
  admits: yes,
  pair: yes,
  landed: nothing,
  ...over,
});

// The applier of a page with no layer, asset, address bar or chunk behind it.
export function applierOf({
  dev = false,
  ...over
}: Partial<Omit<ApplyDeps, "dev" | "fire">> & { dev?: boolean } = {}): Applier {
  const doc = over.document ?? document;
  const bridge = stubBridge();
  return new Applier({
    fire: fireOf(over.dispatch, doc),
    dispatch: nothing,
    mergeContext: nothing,
    dev: () => dev,
    diagnostics: nothing,
    dirty: createDirtyTracker(),
    layers: () => bridge,
    pages: pagesOf({ document: doc }),
    assets: () => ({
      loadCss: (_manifest, done) => done(),
      loadJs: nothing,
      stale: no,
      renew: no,
    }),
    visit: nothing,
    mount: { run: nothing },
    refresh: nothing,
    slot: nothing,
    rotate: nothing,
    hooks: { before: [], ops: [], applied: [] },
    ...over,
  });
}

// The forms of a page with no layer.
export const formsOf = (
  over: Partial<FormsDeps> & Pick<FormsDeps, "fetch" | "abort">,
): Forms => createForms({ clock: defaultClock(), pages: pagesOf(), ...over });

// What the runtime gives the layers beside their fetch, dialog and pages.
export const layerSeams = {
  refresh: nothing,
  take: nothing,
  abort: nothing,
  sweep: nothing,
  mark: markBusy,
  verdict: verdictOf,
} satisfies Partial<LayerDeps>;

// A modality that only sets and drops the open mark, as the native one does.
export const markingDialog: DialogAdapter = {
  open(dialog) {
    dialog.setAttribute("open", "");
    return () => dialog.removeAttribute("open");
  },
};

/** The layers and the pages of one screen, wired as the runtime wires them. */
export interface Screen {
  pages: Pages;
  layers: Stack;
  /** Bind both to the document, returning the teardown. */
  install(): () => void;
}

// A screen whose layer bodies land at once, unless the suite answers a fetch itself.
export function screenOf({
  dispatch,
  document: doc = document,
  history,
  ...seams
}: Partial<Omit<LayerDeps, "fire" | "pages">> &
  Partial<Pick<PagesDeps, "history">> & { dispatch?: Dispatch } = {}): Screen {
  const pages = pagesOf({
    dispatch,
    document: doc,
    dismiss: (el) => layers.dismiss(el),
    step: (...step) => layers.step(...step),
    ...(history && { history }),
  });
  const fire = fireOf(dispatch, doc);
  const layers = createStack({
    fire,
    document: doc,
    chunk: landed(createLayers),
    build: (factory) =>
      factory({
        ...layerSeams,
        dialog: markingDialog,
        fetch(_request, errand) {
          const end = pages.begin();
          errand.land?.();
          end();
          return Promise.resolve({ status: "ok" });
        },
        ...seams,
        document: doc,
        fire,
        pages,
      }),
    pages,
    navigate: nothing,
  });
  return {
    pages,
    layers,
    install() {
      const ends = [layers.install(doc), pages.install()];
      return () => {
        for (const end of ends) end();
      };
    },
  };
}

// An envelope as the server answers it at url, which a constructed Response lacks.
export function patchesAt(url: string, ops: unknown[]): Response {
  const response = new Response(
    JSON.stringify({ version: "", ops, assets: [], form: null }),
    { headers: { "content-type": CONTENT_TYPE } },
  );
  Object.defineProperty(response, "url", { value: url });
  return response;
}

// The header of an answer that is a document and no envelope.
export const HTML = { "content-type": "text/html" };

// The frames of a streamed answer, the first one naming the protocol it speaks.
export const sse = (event: string, data: unknown): string =>
  `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
export const HELLO = sse("hello", { protocol: PROTOCOL, streamed: true });

/** A request a suite answers by hand, each answer settled once its page has taken it. */
export interface HeldRequest {
  get: string;
  // The address it is answered from, another one where a redirect led it.
  url: string;
  headers: Headers;
  body: BodyInit | null | undefined;
  signal: AbortSignal;
  /** Answer an envelope of the ops. */
  answer(...ops: unknown[]): Promise<void>;
  /** Answer a status with an envelope of the parts, or with a body as it is given. */
  reply(
    status: number,
    wire?: Record<string, unknown> | string | ReadableStream,
    headers?: Record<string, string>,
  ): Promise<void>;
  fail(error: Error): Promise<void>;
}

// A fetch that holds every request in sent until the suite answers it.
export function heldFetch(sent: HeldRequest[]): FetchAdapter {
  return (url, init) =>
    new Promise((resolve, reject) => {
      const { pathname, search } = new URL(url);
      const { signal } = init as RequestInit & { signal: AbortSignal };
      const headers = new Headers(init.headers);
      const zones = headers.get(HEADER_ZONE) ?? "";
      const reply: HeldRequest["reply"] = (status, wire = {}, extra = {}) => {
        const body =
          typeof wire === "string" || wire instanceof ReadableStream
            ? wire
            : JSON.stringify({ version: "v1", ops: [], form: null, ...wire });
        const response = new Response(status === 204 ? null : body, {
          status,
          headers: { "content-type": CONTENT_TYPE, ...extra },
        });
        Object.defineProperty(response, "url", { value: held.url });
        resolve(response);
        return flush();
      };
      const held: HeldRequest = {
        get: `${init.method} ${pathname}${search} ${zones}`.trim(),
        url,
        headers,
        body: init.body,
        signal,
        answer: (...ops) => reply(200, { ops }),
        reply,
        fail(error) {
          reject(error);
          return flush();
        },
      };
      sent.push(held);
    });
}

// A clock that runs its timers in the order of their time as a suite moves it on.
export function virtualClock(): Clock & {
  advance(ms: number): Promise<void>;
  pending(): number;
} {
  let time = 0;
  let handles = 0;
  const timers = new Map<number, [at: number, run: () => void]>();
  return {
    now: () => time,
    setTimeout(run, ms) {
      timers.set(++handles, [time + ms, run]);
      return handles;
    },
    clearTimeout: (handle) => void timers.delete(handle),
    pending: () => timers.size,
    async advance(ms) {
      const end = time + ms;
      for (;;) {
        const [next] = [...timers].sort((a, b) => a[1][0] - b[1][0]);
        if (!next || next[1][0] > end) break;
        timers.delete(next[0]);
        time = next[1][0];
        next[1][1]();
        await flush();
      }
      time = end;
      await flush();
    },
  };
}

// The markup of a zone, and the op that morphs it.
export const zoneHtml = (name: string, body: string, attrs = ""): string =>
  `<div data-next-zone="${name}" ${attrs}>${body}</div>`;
export const zoneOp = (name: string, body: string, attrs = "") => ({
  op: "morph",
  target: { zone: name },
  html: zoneHtml(name, body, attrs),
});

// The mark that makes the link of a list a sentinel.
export const VISIBLE = 'data-next-defer="visible"';
// The link that pages the feed to a number, past the query of a filter when given.
export const moreHtml = (number: number, attrs = "", query = ""): string =>
  `<a href="/feed/?${query}page=${number}" data-next-key="feed-more" ${attrs} ` +
  `data-next-target="feed,feed-more" data-next-merge="append">More</a>`;
// A list with its link, the ops that write both anew, and those of a batch it loads.
export const listHtml = (rows: string, link = ""): string =>
  zoneHtml("feed", rows) + zoneHtml("feed-more", link);
export const listOps = (rows: string, link = "", attrs = "") => [
  zoneOp("feed", rows, attrs),
  { ...zoneOp("feed-more", link), target: { zone: "feed-more", list: "feed" } },
];
export const batchOps = (rows: string, link: string) => [
  { op: "append", target: { zone: "feed" }, html: rows },
  { op: "append", target: { zone: "feed-more" }, html: link },
];
// The form that filters the zones to q=pear, at the address of the page or another one.
export const filterHtml = (zones = "feed,feed-more", action = "/feed/"): string =>
  `<form method="get" action="${action}" data-next-target="${zones}">` +
  '<input name="q" value="pear" data-next-trigger="input"></form>';

/**
 * The whole runtime over the page on screen, each of its requests held in `sent`.
 *
 * Every chunk has loaded but those a suite installs itself over `kernel`.
 */
export function livePage(
  adapters: Partial<PartialAdapters> = {},
  deps: Partial<PartialDeps> = {},
) {
  const sent: HeldRequest[] = [];
  const loads: string[] = [];
  const events: { event: string; detail: Record<string, unknown> }[] = [];
  const views = new Map<Element, (visible: boolean) => void>();
  const clock = virtualClock();
  const visibility = manualVisibility();
  const { partial, kernel, navigation } = createPartial(
    {
      ...chunkModules,
      dispatch: (event, detail) => void events.push({ event, detail }),
      mergeContext: nothing,
      ...deps,
    },
    {
      document,
      clock,
      visibility,
      navigate: (href) => void loads.push(href),
      reload: () => void loads.push("reload"),
      session: memorySession(),
      dialog: markingDialog,
      observer: {
        observe(el, onView) {
          views.set(el, onView);
          return () => void views.delete(el);
        },
      },
      fetch: heldFetch(sent),
      ...adapters,
    },
  );
  const last = (): HeldRequest => sent.reduce((_older, held) => held);
  // Post an action that names the feed as its zone, or the one given, null for none.
  const send = (zone: string | null = "feed", url = "/act/"): void =>
    void partial.fetch({ url, method: "POST", uid: url, zone: zone ?? undefined });
  return {
    partial,
    kernel,
    navigation,
    sent,
    loads,
    views,
    clock,
    visibility,
    show(html: string): void {
      document.body.innerHTML = html;
      partial.ready();
    },
    text: (name: string) =>
      document.querySelector(holding("data-next-zone", name))?.textContent,
    details: (event: string) =>
      events.filter((fired) => fired.event === event).map(({ detail }) => detail),
    // A navigation names no method, which the browser reads as a GET.
    gets: () => sent.map(({ get }) => get.replace("undefined", "GET")),
    aborted: () => sent.map(({ signal }) => signal.aborted),
    last,
    send,
    // Submit the filter on the page as the Enter key does.
    async filter(): Promise<void> {
      for (const form of document.querySelectorAll("form")) submit(form);
      await flush();
    },
    // Show an element to the observer that watches it.
    async reveal(el: Element): Promise<void> {
      (views.get(el) as (visible: boolean) => void)(true);
      await flush();
    },
    // Mark zones stale as a frame of a stream does.
    async refresh(names: string, within?: unknown): Promise<void> {
      const ops = names.split(",").map((zone) => ({ op: "refresh", zone, within }));
      partial.apply({ version: "", ops });
      await flush();
    },
    // Answer a request and let what waited for its end go on.
    async answer(held: HeldRequest, ...ops: unknown[]): Promise<void> {
      await held.answer(...ops);
      await clock.advance(1);
    },
    // Post an action that names no zone and answer it.
    async act(...ops: unknown[]): Promise<void> {
      send(null);
      await flush();
      await last().answer(...ops);
      await clock.advance(1);
    },
  };
}

export type LivePage = ReturnType<typeof livePage>;

// The live page at /feed/, and its end, which puts the address back.
export function feedPage(...seams: Parameters<typeof livePage>): LivePage {
  history.replaceState(null, "", "/feed/");
  return livePage(...seams);
}
export function closePage(page: LivePage): void {
  page.partial._reset();
  history.replaceState(null, "", "/");
}

// The triggers of a page with no layer, pager or dev channel. A fetch names as much of
// its outcome as the case reads, and one that only records its request ends ok.
export function triggersOf({
  dispatch,
  fetch,
  ...over
}: Partial<Omit<TriggerDeps, "fire" | "fetch">> &
  Pick<TriggerDeps, "abort" | "zones"> & {
    fetch: (request: TriggerRequest) => Sent;
    dispatch?: Dispatch;
  }): Triggers {
  const doc = over.document ?? document;
  const { clock = defaultClock(), backoff = () => 0 } = over;
  return createTriggers({
    fetch: async (request) => ({
      status: "ok",
      applied: true,
      ...(await fetch(request)),
    }),
    page: (_link, request) => fetch(request),
    locked: no,
    backoff,
    calm: (...wait) => waitOut(clock, backoff, ...wait),
    order: () => ({ taken: no, shows: () => NEVER, pay: nothing }),
    pages: pagesOf({ document: doc }),
    diagnostics: nothing,
    fire: fireOf(dispatch, doc),
    ...over,
  });
}

// A chunk module that has already loaded, so a suite runs the runtime synchronously.
export function landed<T>(value: T): LazyModule<T> {
  return {
    get: () => value,
    load: () => Promise.resolve(value),
    whenLoaded: (fn) => fn(value),
  };
}

// A chunk not fetched yet, whose tag lands in the head. The test lands its module.
export function unloaded<T>(key: string): Lazy<T> & { tags(): number } {
  const chunk = lazyChunk<T>(
    {
      fire: fireOf(),
      nonce: undefined,
      context: () => ({ $chunks: { [key]: `/static/next/next.${key}.min.js` } }),
    },
    key,
  );
  const tags = (): number =>
    document.head.querySelectorAll(`script[src$="next.${key}.min.js"]`).length;
  return { ...chunk, tags };
}

// The modules of the chunks createPartial takes, each one already loaded.
export const chunkModules = {
  context: () => ({}),
  stream: landed(createSse),
  ws: landed(createWebSocketTransport),
  csrf: landed(mintCsrf),
  zones: landed(createZones),
  forms: landed(createForms),
  layers: landed(createLayers),
};

// The seams the router hands its chunks, each a quiet default a suite overrides.
export function historyHost(over: Partial<HistoryHost> = {}): HistoryHost {
  return {
    partial: {} as HistoryHost["partial"],
    exchange: vi.fn<HistoryHost["exchange"]>().mockRejectedValue(new Error("offline")),
    arm: vi.fn<HistoryHost["arm"]>(),
    backoff: vi.fn<HistoryHost["backoff"]>().mockReturnValue(0),
    order: vi.fn<HistoryHost["order"]>(),
    asked: vi.fn<HistoryHost["asked"]>().mockReturnValue(NEVER),
    now: vi.fn<HistoryHost["now"]>().mockReturnValue(NEVER),
    move: defaultMove,
    version: vi.fn<HistoryHost["version"]>().mockReturnValue(""),
    parse: vi.fn<HistoryHost["parse"]>(),
    serve: vi.fn<HistoryHost["serve"]>(),
    served: vi.fn<() => undefined>(),
    hook: vi.fn<HistoryHost["hook"]>(),
    scripts: vi.fn<HistoryHost["scripts"]>(() => Promise.reject(new Error("none"))),
    nonce: undefined,
    rested: vi.fn<HistoryHost["rested"]>(),
    rest: vi.fn<HistoryHost["rest"]>(),
    settings: vi.fn<HistoryHost["settings"]>().mockReturnValue({}),
    context: vi.fn<HistoryHost["context"]>().mockReturnValue({}),
    region: vi.fn<HistoryHost["region"]>(),
    chain: vi.fn<HistoryHost["chain"]>().mockReturnValue([]),
    pages: pagesOf(),
    ask: vi.fn<HistoryHost["ask"]>().mockRejectedValue(new Error("offline")),
    owned: vi.fn<HistoryHost["owned"]>().mockReturnValue(true),
    plain: vi.fn<HistoryHost["plain"]>().mockReturnValue(false),
    going: vi.fn<HistoryHost["going"]>().mockReturnValue(""),
    epoch: vi.fn<HistoryHost["epoch"]>().mockReturnValue(0),
    flush: vi.fn<HistoryHost["flush"]>(),
    ...over,
  };
}

// Holds every requested animation frame until paint() runs the ones queued so far.
export function manualFrames(): { queued: FrameRequestCallback[]; paint(): void } {
  const queued: FrameRequestCallback[] = [];
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) =>
    queued.push(callback),
  );
  return {
    queued,
    paint() {
      for (const callback of queued.splice(0)) callback(0);
    },
  };
}

// Submits a form as a press of the button does, or the Enter key without one, and tells
// whether a listener took the submit from the browser.
export function submit(form: Element, submitter: HTMLElement | null = null): boolean {
  const event = new SubmitEvent("submit", {
    bubbles: true,
    cancelable: true,
    submitter,
  });
  form.dispatchEvent(event);
  return event.defaultPrevented;
}

const FIELD = '<input name="q" value="a">';
const ZONE = 'data-next-target="list"';
const press = (attrs: string): string => `${FIELD}<button ${attrs}>Go</button>`;
const form = (attrs: string, body = FIELD): string => `<form ${attrs}>${body}</form>`;

/** The page every submit of the table below is made on. */
export const SUBMIT_PAGE = "/list/?old=1";

/**
 * Who takes a submit, with the URL it goes to unless the browser sends it.
 *
 * The router and the forms suites both walk the table, so each submit has one owner. A
 * button in the form is the one pressed.
 */
export const SUBMITS: [
  name: string,
  owner: "browser" | "forms" | "router",
  markup: string,
  url?: string,
][] = [
  ["a filter without an action", "forms", form(ZONE), "/list/?q=a"],
  ["a filter to its own page", "forms", form(`${ZONE} action="/list/"`), "/list/?q=a"],
  [
    "a filter whose action has a query and a fragment",
    "forms",
    form(`${ZONE} action="/list/?tab=1#top"`),
    "/list/?q=a#top",
  ],
  [
    "a filter with a trigger",
    "forms",
    form(`${ZONE} data-next-trigger="input"`),
    "/list/?q=a",
  ],
  [
    "a filter that names its own frame",
    "forms",
    form(`${ZONE} target="_self"`),
    "/list/?q=a",
  ],
  ["a filter that spells out GET", "forms", form(`${ZONE} method="GET"`), "/list/?q=a"],
  [
    "a filter that validates inline",
    "forms",
    form(`${ZONE} data-next-validate`),
    "/list/?q=a",
  ],
  [
    "a filter by a named button",
    "forms",
    form(ZONE, press('name="sort" value="new"')),
    "/list/?q=a&sort=new",
  ],
  [
    "a filter by a button that spells out the defaults",
    "forms",
    form(ZONE, press('formmethod="get" formtarget="_self" formaction="/list/"')),
    "/list/?q=a",
  ],
  [
    "a filter of another page by a button to its own",
    "forms",
    form(`${ZONE} action="/find/"`, press('formaction=""')),
    "/list/?q=a",
  ],
  [
    "a zone form that posts by a button that asks for a GET",
    "forms",
    form(`${ZONE} method="post"`, press('formmethod="get"')),
    "/list/?q=a",
  ],
  [
    "a form whose field names the zone",
    "forms",
    form("", `<input name="q" value="a" ${ZONE} data-next-trigger="input">`),
    "/list/?q=a",
  ],
  [
    "a form under an ancestor that names the zone",
    "forms",
    `<div ${ZONE}>${form("")}</div>`,
    "/list/?q=a",
  ],
  ["a plain form", "router", form(""), "/list/?q=a"],
  ["a plain form to another page", "router", form('action="/find/"'), "/find/?q=a"],
  ["a filter to another page", "router", form(`${ZONE} action="/find/"`), "/find/?q=a"],
  [
    "a filter by a button to another page",
    "router",
    form(ZONE, press('formaction="/find/"')),
    "/find/?q=a",
  ],
  [
    "a form whose trigger names no zone",
    "router",
    form('data-next-trigger="input"'),
    "/list/?q=a",
  ],
  [
    "a form that names an empty zone",
    "router",
    form('data-next-target=""'),
    "/list/?q=a",
  ],
  [
    "a form around a pagination link",
    "router",
    form("", `${FIELD}<a href="?page=2" ${ZONE} data-next-merge="append">more</a>`),
    "/list/?q=a",
  ],
  [
    "a form that validates inline",
    "router",
    form('action="/find/" data-next-validate'),
    "/find/?q=a",
  ],
  ["a filter that posts", "browser", form(`${ZONE} method="post"`)],
  ["a filter of a dialog", "browser", form(`${ZONE} method="dialog"`)],
  ["a filter aimed elsewhere", "browser", form(`${ZONE} target="_blank"`)],
  [
    "a filter to another site",
    "browser",
    form(`${ZONE} action="https://host.example/"`),
  ],
  ["a filter to no URL", "browser", form(`${ZONE} action="https://[::1"`)],
  [
    "a filter by a button that posts",
    "browser",
    form(ZONE, press('formmethod="post"')),
  ],
  [
    "a filter by a button aimed elsewhere",
    "browser",
    form(ZONE, press('formtarget="_blank"')),
  ],
  [
    "an action form by a button that asks for a GET",
    "browser",
    form(`${ZONE} data-next-action="u"`, press('formmethod="get"')),
  ],
];

// An error fill, which the server sends as the whole wrapper in place of the loading one.
export function failure(id: string, html: string, extra: Partial<Fill> = {}): Fill {
  const digest = extra.g === undefined ? "" : `data-next-error-digest="${extra.g}"`;
  const wrapper =
    `<div id="${id}" data-next-boundary="${id}" data-next-boundary-key="k-${id}" ` +
    `data-next-state="error" data-next-error="${extra.k ?? "error"}" ${digest}>` +
    `${html}</div>`;
  const op = { op: "replace", target: { boundary: id }, html: wrapper };
  return { z: id, s: "error", e: { ops: [op], assets: [] }, ...extra };
}

// A ready fill of one boundary, the shape a stream pushes onto $nx or sends as a patch.
export function fill(id: string, html: string, extra: Partial<Fill> = {}): Fill {
  return {
    z: id,
    s: "ready",
    e: { ops: [{ op: "inner", target: { boundary: id }, html }], assets: [] },
    ...extra,
  };
}
