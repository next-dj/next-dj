// Assembly of the `Next.partial` surface from the wire and apply modules, and of the
// kernel the chunks install against.

import { Applier, mountNodes } from "./apply";
import type {
  Applied,
  ApplyDeps,
  ApplyHooks,
  ApplyOptions,
  Envelope,
  MountCallback,
  OpHandler,
} from "./apply";
import { Wire } from "./wire";
import type {
  Clock,
  CsrfPayload,
  EnvelopeOptions,
  Errand,
  FetchAdapter,
  Navigate,
  Outcome,
  ParseHook,
  WireDeps,
  WireRequest,
} from "./wire";
import { createDirtyTracker } from "./dirty";
import { inPlace, isPlainActivation } from "./events";
import type { FormsFactory } from "./forms";
import type { DialogAdapter, LayerStack, LayersFactory } from "./layers";
import { createStack } from "./stack";
import { createAssets } from "./assets";
import type { LinkLoader } from "./assets";
import { createLeaves } from "./leave";
import type { LeavesDeps, SessionStore } from "./leave";
import { submitZones } from "./submit";
import { createTriggers } from "./triggers";
import type { ConfirmAdapter, IntersectionAdapter, PageRequest } from "./triggers";
import type { Sse, SseFactory, VisibilityAdapter } from "./sse";
import type {
  SocketTransport,
  WebSocketAdapter,
  WsTransportDeps,
  WsTransportFactory,
} from "./ws";
import { createCsrf } from "./csrf";
import type { CsrfMint } from "./csrf";
import type { LazyModule } from "./chunks";
import { createPages } from "./pages";
import type { HistoryAdapter, Pages, PagesDeps } from "./pages";
import {
  defaultHistory,
  defaultMove,
  defaultNavigate,
  defaultReload,
  defaultSession,
} from "./adapters";
import type { Handlers, Hooks, Kernel } from "./kernel";
import { ORDER_LAYERS, ORDER_SETTLE } from "./kernel";
import type { Order } from "./order";
import {
  ATTR_MERGE,
  ATTR_PRUNE,
  ATTR_STREAM,
  ATTR_URL,
  CONTENT_TYPE,
  ECHO_LIMIT,
  MAX_DURATION_MS,
  ORIGIN_FIELD,
  asString,
  bounded,
  duration,
  fire,
  matching,
  none,
  pageKey,
  requestTimeout,
  rest,
  verdictOf,
  webUrl,
} from "./protocol";
import type { Diagnostics, Dispatch, Fire, PageUrl, WireTransport } from "./protocol";
import { isBusy, markBusy, now, rested } from "./state";
import type { StreamMeta, Transport } from "./stream";
import type { ZonesFactory } from "./zones";

// The pagination links whose list the pager chunk keeps.
const PAGED = `[${ATTR_MERGE}]:is([${ATTR_URL}],[${ATTR_PRUNE}])`;

// The ms of a refresh window. The server takes the same texts, each with a unit, from one
// ms to a day, and differs in an exact half alone, which it rounds to the even ms.
function windowMs(within: unknown): number {
  const exact =
    typeof within === "string" && within.endsWith("s") ? (duration(within) ?? 0) : 0;
  if (exact >= 1 && exact <= MAX_DURATION_MS) return Math.round(exact);
  throw new TypeError('within takes text like "1s" or "500ms", 1ms to one day');
}

/** The core seams the applier and the fetch layer read from. */
export interface PartialDeps {
  dispatch: Dispatch;
  mergeContext: (data: Record<string, unknown>) => void;
  context: () => Record<string, unknown>;
  // The stream bridge, the CSRF token fetch, the zone re-GETs, the forms and the modal
  // layers, each in its own lazy chunk.
  stream: LazyModule<SseFactory>;
  ws?: LazyModule<WsTransportFactory>;
  csrf: LazyModule<CsrfMint>;
  zones: LazyModule<ZonesFactory>;
  forms?: LazyModule<FormsFactory>;
  layers: LazyModule<LayersFactory>;
  // What the kernel draws from the facade, which names all three. A harness that leaves
  // one out gets a stand-in, under which a chunk loads nothing more.
  load?: Kernel["load"];
  module?: Kernel["module"];
  scripts?: Kernel["scripts"];
  nonce?: string | undefined;
}

/** The injectable platform seams, each overridable by the test harness. */
export interface PartialAdapters {
  fetch?: FetchAdapter;
  clock?: Clock;
  navigate?: Navigate;
  document?: Document;
  dev?: boolean;
  // The dev diagnostics, set once next.dev.min.js has loaded.
  diagnostics?: Diagnostics;
  dialog?: DialogAdapter;
  history?: HistoryAdapter;
  reload?: () => void;
  loadLink?: LinkLoader;
  observer?: IntersectionAdapter;
  session?: SessionStore;
  confirm?: ConfirmAdapter;
  cssTimeoutMs?: number;
  transports?: readonly Transport[];
  websocket?: WebSocketAdapter;
  visibility?: VisibilityAdapter;
}

export type StreamSurface = Omit<Sse, "renew"> & {
  send(
    topic: string,
    name: string,
    data: unknown,
    options?: { ack?: boolean },
  ): Promise<boolean>;
};

type SubmitValue = string | number | boolean | Blob;

/** An action POST built without a form, the `{% action_url %}` URL and its fields. */
export interface SubmitAction {
  action: string;
  data?: FormData | Record<string, SubmitValue>;
  zone?: string;
  transport?: WireTransport;
  key?: string;
  navigate?: boolean;
  background?: boolean;
  from?: Element;
}

/** A request as a caller spells it, its url resolved on the page of from on the call. */
export type PartialRequest = Omit<WireRequest, "url"> & { url: string };

/** The public `Next.partial` surface. */
export interface PartialSurface {
  apply(raw: unknown, options?: ApplyOptions): Envelope;
  fetch(request: PartialRequest | Element): Promise<Outcome>;
  submit(target: HTMLFormElement | SubmitAction): Promise<Outcome>;
  /**
   * Mark comma-joined zones stale, as the `refresh` op of the server does.
   *
   * The calls inside `within`, a text like "1s" or "500ms", share one GET. Any other
   * window throws a TypeError, as the server refuses it.
   */
  refresh(zone: string, options?: { within?: string }): void;
  defineOp(name: string, handler: OpHandler): void;
  parseHook(contentType: string, hook: ParseHook): void;
  setCsrf(csrf: CsrfPayload | undefined): void;
  /** Run the post-morph mount pass over markup inserted outside an envelope. */
  mount(nodes: readonly Element[]): void;
  /** Register a mount callback, returning a teardown that unregisters it. */
  onMount(selector: string, callback: (el: Element) => void): () => void;
  layers: LayerStack;
  /** Transport-neutral API over the live stream bridge. */
  stream: StreamSurface;
  /** Run the on-`ready` work, called by the core from the inline `_init`. */
  ready(): void;
  /** Harness seam, absent from the shipped bundle: swap the adapters and rebuild. */
  _configure(adapters: PartialAdapters): void;
  /** Harness seam, absent from the shipped bundle: drop every piece of page state. */
  _reset(): void;
}

/** The partial surface, the kernel of the chunks and the controls of the facade. */
export interface Runtime {
  partial: PartialSurface;
  kernel: Kernel;
  /** Open the dev channel, attaching the diagnostics once their chunk has loaded. */
  dev(diagnostics?: Diagnostics): void;
  /** The public half of the pages on screen, Next.navigation. */
  navigation: Pick<Pages, "configure" | "current">;
}

type HarnessSeam = "_configure" | "_reset";

/**
 * Build the partial surface and the kernel, wiring the modules onto the shared deps.
 *
 * A harness names its adapters here, so no part of it is ever built on the browser.
 */
export function createPartial(
  deps: PartialDeps,
  adapters: PartialAdapters = {},
): Runtime {
  // The adapters every module is built with, the ones of the harness configured last.
  let configured = adapters;
  // The document the listeners and the wire run on, the one a caller's url resolves on.
  let shown = adapters.document ?? document;
  // The one place a document is bound to the events of the modules composed here.
  const announce: Fire = (event, detail, cancelable) =>
    fire(shown, deps.dispatch, event, detail, cancelable);
  // Live closure state the applier and triggers read through a call. The channel
  // opens from inside the inline `_init`, where a rebuild would take the CSP
  // nonce off that script and drop ops and parse hooks registered before boot.
  let dev = false;
  const readDev = (): boolean => dev;
  let diagnostics: Diagnostics | undefined;
  const readDiagnostics = (): Diagnostics | undefined => diagnostics;
  // Diagnostics that arrive after the ready scan check the already mounted page.
  const diagnose = (enabled: boolean, attached?: Diagnostics): void => {
    dev = enabled;
    const previous = diagnostics;
    diagnostics = enabled ? (attached ?? previous) : undefined;
    if (mounted && diagnostics !== previous) diagnostics?.attrs(document);
  };

  // Read per request, so the $timeout of the _init payload applies once it lands.
  const timeout = (): number => requestTimeout(deps.context().$timeout);

  // The handlers the chunks serve and the apply hooks they register, each list kept
  // in the order of the hooks, so the arrival of a bundle never decides it.
  const handlers: Partial<Handlers> = {};
  const orders: { [K in keyof Hooks]: number[] } = { before: [], ops: [], applied: [] };
  const hooks: { [K in keyof Hooks]: Hooks[K][] } = {
    before: [],
    ops: [],
    applied: [],
  };
  const readies: (() => void)[] = [];

  const dirty = createDirtyTracker();
  dirty.install(shown);

  // Shared by onMount and triggers. The `mounted` flag records whether the
  // initial `ready` pass has run, so a late callback catches up over the DOM.
  const mounts: { selector: string; callback: (el: Element) => void }[] = [];
  let mounted = false;
  const runMount: MountCallback = (root) => {
    for (const entry of mounts) {
      for (const el of matching(root, entry.selector)) entry.callback(el);
    }
    // A layer marked done closes first, so a root it removed arms no poll or stream.
    layers.scan(root);
    if (!root.isConnected) return;
    if (!handlers.page && matching(root, PAGED).length) void kernel.load("more");
    triggers.scan(root);
    stream.scan(root);
  };

  // One owner for every leave of the page, the wire's, the assets' and a chunk's.
  let leaves = createLeaves(leavesDeps());
  let assets = createAssets(assetsDeps());
  const rotated = (token: string | undefined): void => bridge?.renew(token);
  let csrf = createCsrf(csrfDeps());
  let pages = createPages(pagesDeps());
  let layers = createStack(stackDeps());
  let triggers = createTriggers(triggerDeps());
  // The SSE bridge once its chunk has loaded.
  let bridge: Sse | undefined;
  let wsTransport: SocketTransport | undefined;
  // The request ids sent before the bridge is built. A stream that opens once its
  // chunk lands can still carry their echoes, so the bridge takes them over.
  let unbridged: string[] = [];
  // Bumped on every reset of the bridge, so a chunk landing late scans no stale root.
  let epoch = 0;
  const live = (factory: SseFactory): Sse => {
    if (!bridge) {
      bridge = factory(sseDeps());
      for (const id of unbridged) bridge.remember(id);
      unbridged = [];
    }
    return bridge;
  };
  const realtime = () =>
    deps.context().$realtime as
      { content_type?: string; transports?: unknown[] } | undefined;
  const socketFirst = (): boolean => realtime()?.transports?.includes("ws") === true;
  // Fetched together, and the bridge waits on ws since it reads that factory once.
  const withBridge = (callback: (factory: SseFactory) => void): void => {
    const ws = socketFirst() ? deps.ws?.load() : undefined;
    deps.stream.whenLoaded((factory) =>
      ws ? void ws.then(() => callback(factory)) : callback(factory),
    );
  };
  const tag = <T extends StreamMeta | undefined>(meta: T): T =>
    wsTransport?.tag(meta) ?? meta;
  // A page with no stream never fetches the bridge.
  const stream = {
    scan(root) {
      if (!matching(root, `[${ATTR_STREAM}]:not([${ATTR_STREAM}=""])`).length) return;
      // Fetched beside the bridge, so the first live refresh waits for no chunk.
      void deps.zones.load();
      const started = epoch;
      withBridge((factory) => {
        TEST: if (started !== epoch) return;
        live(factory).scan(root);
      });
    },
    remember(id) {
      if (bridge) bridge.remember(id);
      else unbridged = [...unbridged, id].slice(-ECHO_LIMIT);
    },
    forget(id) {
      bridge?.forget(id);
      unbridged = unbridged.filter((kept) => kept !== id);
    },
    size: () => bridge?.size() ?? 0,
    now: () => bridge?.now() ?? Date.now(),
    offset: () => bridge?.offset() ?? 0,
    on(topic, name, callback) {
      const started = epoch;
      let active = true;
      let unsubscribe: (() => void) | undefined;
      withBridge((factory) => {
        TEST: if (started !== epoch) return;
        if (active) {
          unsubscribe = live(factory).on(topic, name, (detail, meta) =>
            callback(detail, tag(meta)),
          );
        }
      });
      return () => {
        active = false;
        unsubscribe?.();
      };
    },
    meta: () => tag(bridge?.meta()),
    send: (topic, name, data, options) =>
      wsTransport?.up(topic, name, data, options?.ack !== false) ??
      Promise.resolve(false),
  } satisfies Omit<StreamSurface, "_reset"> as StreamSurface;
  TEST: stream._reset = () => {
    bridge?._reset();
    unbridged = [];
    epoch += 1;
  };
  let wireGeneration = 0;
  let applier = new Applier(applyDeps());
  let wire = new Wire(wireDeps());
  let detach = install();

  // Bind the modules to the document on screen, returning what lets go of it.
  function install(): () => void {
    const detachers = [
      layers.install(shown),
      pages.install(),
      triggers.install(shown),
      csrf.install(shown),
    ];
    return () => {
      for (const undo of detachers) undo();
    };
  }

  // Shared by the refresh op, a script, an accepted layer and a stream gap.
  function refresh(names: string, within?: number): void {
    triggers.refresh(names, within);
  }

  // The seams of the wire, for the modules composed here and the chunks.
  function calm(...wait: Parameters<Wire["calm"]>): Promise<boolean> {
    return wire.calm(...wait);
  }
  function backoff(...asked: Parameters<Wire["backoff"]>): number {
    return wire.backoff(...asked);
  }
  function order(): Order {
    return wire.order;
  }
  function abort(queue: string | Element): void {
    wire.order.abort(queue);
  }

  function hook<K extends keyof Hooks>(phase: K, order: number, run: Hooks[K]): void {
    const at = orders[phase].filter((held) => held <= order).length;
    orders[phase].splice(at, 0, order);
    hooks[phase].splice(at, 0, run);
  }

  hook("before", ORDER_LAYERS, (detail) => layers.before(detail));
  hook("applied", ORDER_SETTLE, () => layers.applied());

  // Each deps object spreads the adapters first, since a module reads only the seams
  // it names, and the runtime's own keys follow so an adapter cannot shadow them.
  function leavesDeps(): LeavesDeps {
    return {
      navigate: defaultNavigate(),
      reload: defaultReload(),
      session: defaultSession(),
      ...configured,
      timeout,
      backoff,
      unsaved: dirty.unsaved,
    };
  }

  function csrfDeps() {
    return { ...configured, mint: deps.csrf, rotated };
  }

  function pagesDeps(): PagesDeps {
    const reload = (): void => leaves.leave();
    return {
      history: defaultHistory(),
      ...configured,
      reload,
      fire: announce,
      dismiss: (el) => layers.dismiss(el),
      step: (...step) => layers.step(...step),
      pop: () => (handlers.pop ?? reload)(),
      hop: (...hop) => handlers.hop?.(...hop),
    };
  }

  function assetsDeps() {
    return { ...configured, leaves, fire: announce };
  }

  function applyDeps(): ApplyDeps {
    return {
      ...configured,
      fire: announce,
      dispatch: deps.dispatch,
      mergeContext: deps.mergeContext,
      dev: readDev,
      diagnostics: readDiagnostics,
      dirty,
      pages,
      // Every other seam _configure rebuilds is read through a call, so the order in
      // which it rebuilds the stack and the applier cannot decide what this one sees.
      layers: () => layers,
      assets: () => assets,
      // The server moves the screens of a stream as it likes, so its visits never loop.
      visit: (href) => void leaves.once("", href),
      mount: { run: runMount },
      refresh,
      slot: (target) => handlers.slot?.(target),
      rotate: (token) => surface.setCsrf(token),
      hooks: hooks satisfies ApplyHooks,
    };
  }

  function stackDeps() {
    return {
      ...configured,
      fire: announce,
      chunk: deps.layers,
      build: (factory: LayersFactory) =>
        factory({
          ...configured,
          fire: announce,
          pages,
          fetch: (...sent: Parameters<Wire["fetch"]>) => wire.fetch(...sent),
          refresh,
          abort,
          sweep: (root: Element) => wire.order.sweep(root),
          take: (href: PageUrl, zone: string) => handlers.take?.(href, zone),
          mark: markBusy,
          verdict: verdictOf,
        }),
      pages,
      navigate: (href: string) => leaves.leave(href),
    };
  }

  // A pagination link the pager keeps sends at once. Its answer waits for the chunk, as
  // that reads the link ahead of the answer, and applies as it is without one.
  async function paginate(
    link: Element,
    request: PageRequest,
    errand: Errand,
  ): Promise<Outcome> {
    let send = () => wire.fetch(request, errand);
    if (!handlers.page && link.matches(PAGED)) {
      const chunk = kernel.load("more");
      const sent = wire.fetch(
        {
          ...request,
          send: async (input, init, get) =>
            (await Promise.all([get(input, init), chunk]))[0],
        },
        errand,
      );
      await chunk;
      send = () => sent;
    }
    return handlers.page ? handlers.page(link, request, send) : send();
  }

  function triggerDeps() {
    return {
      ...configured,
      fetch: (request: WireRequest, errand?: Errand) => wire.fetch(request, errand),
      page: paginate,
      locked: (request: WireRequest) => wire.locked(request),
      abort,
      backoff,
      calm,
      order,
      pages,
      diagnostics: readDiagnostics,
      fire: announce,
      zones: deps.zones,
      forms: deps.forms,
    };
  }

  function sseDeps() {
    const contentType = realtime()?.content_type ?? CONTENT_TYPE;
    const wsFactory = socketFirst() ? deps.ws?.get() : undefined;
    return {
      ...configured,
      websocket:
        wsFactory &&
        ((ask: WsTransportDeps) =>
          (wsTransport = wsFactory({ ...ask, socket: configured.websocket }))),
      wire,
      token: csrf.current()?.token,
      // A stream event carries no dirty snapshot, so the server value wins.
      apply: (raw: unknown, options: ApplyOptions) => void applier.apply(raw, options),
      parse: (body: string) => wire.parseStream(contentType, body),
      refresh,
      fire: announce,
      pages,
      release: assets.release,
    };
  }

  function wireDeps(): WireDeps {
    const made: WireDeps = {
      // The fetch, the document and the clock.
      ...configured,
      leaves,
      mutation: (act) => handlers.mutation?.(act),
      fire: announce,
      onEnvelope: (raw: unknown, options: EnvelopeOptions) =>
        new Promise<Applied>((done) => {
          applier.apply(raw, { ...options, done });
        }),
      version: () => assets.version(),
      timeout,
      csrf,
      dirty,
      renew: assets.renew,
      echo: stream,
      tunnel: (...sent) => wsTransport?.http(...sent),
      pages,
      look: (zone?: Element) => triggers.look(zone),
      reader: () => (deps.context().$stream === true ? handlers.read : undefined),
    };
    TEST: {
      // A reply from the outgoing seams must not apply to the replacement runtime.
      const generation = wireGeneration;
      made.active = () => wireGeneration === generation;
    }
    return made;
  }

  // Resolves a url on the page of its sender, refusing one that parses as none.
  function send(request: PartialRequest): Promise<Outcome> {
    const url = pages.link(request.from, request.url, true);
    return url ? wire.fetch({ ...request, url }) : wire.refuse(request);
  }

  function fields(data: SubmitAction["data"], origin: string): FormData {
    const body = new FormData();
    for (const [name, value] of data instanceof FormData
      ? data
      : Object.entries(data ?? {}))
      body.append(name, value instanceof Blob ? value : String(value));
    if (!body.has(ORIGIN_FIELD)) body.set(ORIGIN_FIELD, origin);
    return body;
  }

  const surface = {
    apply(raw, options) {
      return applier.apply(raw, options);
    },
    fetch(request) {
      if (!(request instanceof Element)) return send(request);
      const served = handlers.fetch;
      if (served) return served(request);
      // An element is fetched by the boundaries bundle, which this page did not load.
      diagnostics?.unserved(request);
      return Promise.resolve(none("dropped"));
    },
    async submit(target) {
      if (target instanceof HTMLFormElement)
        return triggers.pending(target, null, () =>
          send({ ...triggers.submission(target), wait: true }),
        );
      try {
        const { data, ...action } = target;
        const { from } = target;
        // An unparsable action stays as it is spelled, which the sender refuses.
        const url = pages.link(from, action.action, true) ?? action.action;
        return await send({
          ...action,
          url,
          method: "POST",
          uid: pageKey(url, shown),
          body: fields(data, pages.pathFor(from)),
          wait: action.key === undefined || "latest",
        });
      } catch (error) {
        return { ...none("error"), error: { kind: "network", error } };
      }
    },
    refresh(zone, { within } = {}) {
      refresh(zone, within === undefined ? within : windowMs(within));
    },
    defineOp(name, handler) {
      applier.defineOp(name, handler);
    },
    parseHook(contentType, hook) {
      wire.parseHook(contentType, hook);
    },
    setCsrf(next) {
      csrf.set(next);
      rotated(next?.token);
    },
    mount(nodes) {
      mountNodes(nodes, { run: runMount });
    },
    onMount(selector, callback) {
      const entry = { selector, callback };
      mounts.push(entry);
      // A callback registered after `ready` catches up over the present DOM,
      // mirroring `Next.on("ready")` for late subscribers.
      if (mounted) {
        for (const el of matching(document, selector)) callback(el);
      }
      return () => {
        const index = mounts.indexOf(entry);
        if (index !== -1) mounts.splice(index, 1);
      };
    },
    layers: {
      open: (...open) => layers.open(...open),
      close: (...close) => layers.close(...close),
      size: () => layers.size(),
    },
    get stream() {
      return stream;
    },
    ready() {
      assets.pin(asString(deps.context().$version) ?? "");
      assets.seed();
      runMount(document);
      mounted = true;
      for (const listener of readies) listener();
    },
  } satisfies Omit<PartialSurface, HarnessSeam> as PartialSurface;

  const { load, module, scripts } = deps as Required<PartialDeps>;

  const kernel: Kernel = {
    partial: surface,
    context: deps.context,
    nonce: deps.nonce,
    onReady(listener) {
      readies.push(listener);
      if (mounted) listener();
    },
    scripts,
    load,
    module,
    serve(name, handler) {
      (handlers as Partial<Record<typeof name, typeof handler>>)[name] ??= handler;
    },
    served: (name) => handlers[name],
    hook,
    fire: announce,
    mark: markBusy,
    busy: isBusy,
    rested,
    rest,
    now,
    activation: isPlainActivation,
    inPlace,
    submitZones,
    bounded,
    move: defaultMove,
    verdict: verdictOf,
    webUrl,
    version: () => assets.version(),
    arm: (controller) => wire.arm(controller),
    exchange: (url, exchange) => wire.exchange(url, exchange),
    order,
    asked: (answer) => wire.asked(answer),
    backoff,
    calm,
    parse: (contentType, body) => wire.parseStream(contentType, body),
    sweep() {
      triggers.sweep();
      wire.order.sweep();
    },
    get pages() {
      return pages;
    },
    abort,
    act: () => leaves.act(),
    leave: (href) => leaves.leave(href),
    leaving: () => leaves.leaving(),
    once: (...load) => leaves.once(...load),
    touched: () => dirty.snapshot(),
    release: () => assets.release(),
    watch: (el, send) => triggers.watch(el, send),
    fallbacks: new WeakMap(),
    diagnostics: readDiagnostics,
  };

  TEST: {
    kernel.load = deps.load ?? (() => Promise.resolve(undefined));
    kernel.module = deps.module ?? (() => undefined);
    kernel.scripts =
      deps.scripts ?? (() => Promise.reject(new Error("[next] no scripts")));
    diagnose(adapters.dev ?? false, adapters.diagnostics);
    // A dev-only adapter object swaps nothing in, so it must not cost a rebuild.
    const devKeys = new Set(["dev", "diagnostics"]);
    surface._configure = (next) => {
      diagnose(next.dev ?? false, next.diagnostics);
      if (Object.keys(next).every((key) => devKeys.has(key))) return;
      configured = next;
      shown = next.document ?? document;
      // A reply from the outgoing seams must not apply to the replacement runtime.
      wireGeneration += 1;
      wire._reset();
      csrf.cancelPending();
      if (next.document !== undefined) dirty.install(next.document);
      // The outgoing registry may still watch the old document's parse.
      assets._reset();
      leaves._reset();
      leaves = createLeaves(leavesDeps());
      assets = createAssets(assetsDeps());
      detach();
      // Stop the old pollers and observers, or they orphan onto the live wire.
      triggers._reset();
      stream._reset();
      // The token outlives the rebuild, only the fetch seam it mints through changes.
      const token = csrf.current();
      csrf = createCsrf(csrfDeps());
      csrf.set(token);
      pages = createPages(pagesDeps());
      layers = createStack(stackDeps());
      triggers = createTriggers(triggerDeps());
      bridge = undefined;
      wsTransport = undefined;
      applier = new Applier(applyDeps());
      wire = new Wire(wireDeps());
      detach = install();
    };
    surface._reset = () => {
      wireGeneration += 1;
      wire._reset();
      wire = new Wire(wireDeps());
      leaves._reset();
      applier._reset();
      dirty._reset();
      layers._reset();
      detach();
      triggers._reset();
      assets._reset();
      stream._reset();
      bridge = undefined;
      wsTransport = undefined;
      mounts.length = 0;
      readies.length = 0;
      mounted = false;
      csrf._reset();
    };
  }

  return {
    partial: surface,
    kernel,
    dev: (attached) => diagnose(true, attached),
    navigation: {
      current: (el) => pages.current(el),
      configure: (options) => pages.configure(options),
    },
  };
}
