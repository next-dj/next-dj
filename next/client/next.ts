// The global `Next` facade. It owns the context store, the event bus and the plugin
// hook, mounts Next.partial, and exposes the surfaces of the lazy scripts chunk.

import { createPartial } from "./partial";
import type { PartialSurface } from "./partial";
import type { BeforeApply, Envelope } from "./apply";
import { createScriptsLoader, lazyChunk } from "./chunks";
import type { ChunkDeps, Lazy, ScriptsChunk } from "./chunks";
import type { ConsentChange } from "./consent";
import { readCsrf } from "./csrf";
import type { Kernel, Modules } from "./kernel";
import type { AddressDetail, NavigatedDetail } from "./pages";
import { ATTR_STREAMED, LOADING, PROTOCOL, fire, scriptNonce } from "./protocol";
import type { Dispatch, PartialError, RequestKind } from "./protocol";
import type { Router } from "./router";
import { markBusy } from "./state";
import type { Outcome, Settled } from "./wire";

/** The client context store, shared by _init, the context op, and csrf meta. */
export type NextContext = Readonly<Record<string, unknown>>;

export type { PartialError, PartialErrorKind, RequestKind } from "./protocol";

export type {
  AddressDetail,
  HistoryAdapter,
  NavigatedDetail,
  NavigationAction,
  NavigationState,
} from "./pages";
export type { Asset, AssetLoad, BeforeApply, Envelope, FormMeta, Patch } from "./apply";
export type { ConsentChange } from "./consent";
export type { ScriptsChunk } from "./chunks";
export type { ScriptStatus } from "./scripts";
export type { StreamMeta } from "./sse";
export type { Outcome, Settled } from "./wire";
export type { SubmitAction } from "./partial";

/** The lazily fetched chunks Next.ready awaits, keyed by name. */
export interface NextChunks {
  scripts: ScriptsChunk;
}

/**
 * Payloads of the runtime events on the Next.on bus, keyed by event name.
 * The next:* events fire on the document as well.
 */
export interface NextEventMap {
  ready: NextContext;
  // changed lists only the keys that changed, so an island can skip an unrelated one.
  "context-updated": { context: NextContext; changed: string[] };
  "partial:before-request": {
    url: string;
    method: string;
    kind: RequestKind;
    // merge is set when the answer adds rows to the zone instead of replacing it.
    intent: { zone?: string; uid?: string; merge?: string };
    // The zones and boundaries on screen the request fills, none for router traffic.
    targets: readonly Element[];
  };
  "partial:before-apply": BeforeApply;
  // ok is false when any op threw or named an unknown verb, and stale when a newer
  // request superseded the envelope. nodes are the roots the mount pass ran over.
  "partial:applied": {
    envelope: Envelope;
    ok: boolean;
    nodes: readonly Element[];
    stale?: true;
  };
  "partial:error": PartialError;
  "partial:settled": Settled;
  "partial:layer-opened": { opener: HTMLElement | null; root: HTMLElement };
  "partial:layer-accepted": { result: unknown };
  "partial:layer-dismissed": { reason: string };
  "partial:submit-start": { form: HTMLFormElement; submitter: HTMLElement | null };
  // The Outcome of the request, a bare error one when the request threw.
  "partial:submit-end": Outcome & {
    form: HTMLFormElement;
    submitter: HTMLElement | null;
  };
  "next:stream-gap": { topic: string; from: number; to: number };
  "next:stream-state": {
    url: string;
    transport: "sse" | "ws";
    state: "connecting" | "open" | "closed";
    code?: string;
  };
  "next:toast": { text: string; variant: string; element: Element };
  "next:navigated": NavigatedDetail;
  // A page moved in place, as a filter moves it, which is often no page view.
  "next:address": AddressDetail;
  "next:consent": ConsentChange;
  "next:script-loaded": { name: string };
  "next:script-error": { name: string; url: string };
}

type NextListener = (payload: Record<string, unknown>) => void;
type NextPlugin<T> = (next: typeof Next) => T;

// The bus is an EventTarget, which snapshots its listeners per dispatch and handles
// removal. deliver logs a listener's exception instead of passing it to the global
// error handler, and the ready replay, which calls a listener directly, uses it too.
function deliver(listener: NextListener, payload: Record<string, unknown>): void {
  try {
    listener(payload);
  } catch (e) {
    console.error("[next] listener threw", e);
  }
}

class NextBus extends EventTarget {
  emit(event: string, payload: Record<string, unknown>): void {
    this.dispatchEvent(new CustomEvent(event, { detail: payload }));
  }

  subscribe(event: string, listener: NextListener): () => void {
    const controller = new AbortController();
    this.addEventListener(
      event,
      (received) =>
        deliver(listener, (received as CustomEvent<Record<string, unknown>>).detail),
      { signal: controller.signal },
    );
    return () => controller.abort();
  }
}

// Read during module evaluation, the only time document.currentScript is set.
const NONCE = scriptNonce(document);

// The outcome of each script tag that settles from here on, so Next.scripts.load of a
// server-rendered tag that loaded before the scripts chunk arrived resolves at once.
const SETTLED = new WeakMap<EventTarget, boolean>();
const record = ({ target, type }: Event): void => {
  if (target instanceof HTMLScriptElement) SETTLED.set(target, type === "load");
};
document.addEventListener("load", record, true);
document.addEventListener("error", record, true);

/** The window-exposed runtime facade, a static class since there is one per page. */
class Next {
  static #context: Record<string, unknown> = {};
  static #bus = new NextBus();
  static #ready = false;

  static #dispatch: Dispatch = (event, payload) => Next.#bus.emit(event, payload);

  // The dependencies shared by every chunk loader.
  static #chunk: ChunkDeps = {
    fire: (...args) => fire(document, Next.#dispatch, ...args),
    nonce: NONCE,
    context: () => Next.#context,
  };

  // One loader per chunk. The dev chunk is fetched only when the payload has $dev.
  static #modules = Object.fromEntries(
    [
      "scripts",
      "stream",
      "ws",
      "csrf",
      "zones",
      "dev",
      "forms",
      "layers",
      "boundaries",
      "reload",
      "more",
      "router",
      "intent",
    ].map((key) => [key, lazyChunk(Next.#chunk, key)]),
  ) as { [K in keyof Modules]: Lazy<Modules[K]> };

  static {
    addEventListener("load", () => {
      if (
        document.querySelector(`[${ATTR_STREAMED}]`) &&
        !Next.#modules.boundaries.landed()
      )
        markBusy([...document.querySelectorAll(LOADING)])("incomplete");
    });
  }

  static #runtime = createPartial({
    dispatch: Next.#dispatch,
    mergeContext: (data) => Next.#mergeContext(data),
    context: Next.#chunk.context,
    stream: Next.#modules.stream,
    ws: Next.#modules.ws,
    csrf: Next.#modules.csrf,
    zones: Next.#modules.zones,
    forms: Next.#modules.forms,
    layers: Next.#modules.layers,
    load: (name, src) => Next.#modules[name].load(src),
    module: (name) => Next.#modules[name].get(),
    scripts: () => Next.ready("scripts"),
    nonce: NONCE,
  });

  static partial: PartialSurface = Next.#runtime.partial;

  /** Consent per category, set once the scripts chunk has loaded. */
  static consent: ScriptsChunk["consent"] | undefined;

  /** Third-party scripts, set once the scripts chunk has loaded. */
  static scripts: ScriptsChunk["scripts"] | undefined;

  static #scripts = createScriptsLoader(
    {
      ...Next.#chunk,
      host: {
        fire: Next.#chunk.fire,
        nonce: NONCE,
        mount: (nodes) => Next.partial.mount(nodes),
        settled: (el) => SETTLED.get(el),
        reload: () => Next.#runtime.kernel.leave(),
      },
      install: (chunk) => {
        Next.consent = chunk.consent;
        Next.scripts = chunk.scripts;
      },
    },
    Next.#modules.scripts,
  );

  static #chunks: { [K in keyof NextChunks]: () => Promise<NextChunks[K]> } = {
    scripts: () => Next.#scripts.ready(),
  };

  /** The addresses of the pages on screen and the history they are kept in. */
  static navigation = Next.#runtime.navigation;

  /** The client router, undefined until its bundle has evaluated. */
  static get router(): Router | undefined {
    return Next.#modules.router.get();
  }

  static get context(): Readonly<Record<string, unknown>> {
    return Object.freeze({ ...Next.#context });
  }

  /** Bootstrap called once per page, seeding context and mounting before ready runs. */
  static _init(context: Record<string, unknown>): void {
    // Stored first, since the chunk loaders below read $chunks from it.
    Next.#context = context;
    // A cached runtime from another release must not read this server's formats.
    if ((context.$protocol ?? PROTOCOL) !== PROTOCOL) Next.#runtime.kernel.release();
    // Only the boolean true enables the dev channel, a "true" string does not. It is
    // enabled before the initial trigger scan, and the diagnostics are attached once
    // the dev chunk has loaded, unless a later payload turned the channel off.
    if (context.$dev === true) {
      Next.#runtime.dev();
      Next.#modules.dev.whenLoaded((diagnostics) => {
        if (Next.#context.$dev === true) Next.#runtime.dev(diagnostics);
      });
    }
    // A page that cannot mint a token carries no $csrf, so an absent key keeps a
    // token an envelope already rotated in. The dev chunk warns about a malformed one.
    const csrf = readCsrf(context.$csrf);
    if (csrf !== undefined) Next.partial.setCsrf(csrf);
    Next.#ready = true;
    // Every seeded key counts as changed on the initial seed.
    Next.#bus.emit("context-updated", { context, changed: Object.keys(context) });
    // Mount before ready listeners run, so a ready handler sees a mounted document.
    Next.partial.ready();
    Next.#bus.emit("ready", context);
    // Last, so a next:consent listener bound in a ready handler gets the first event.
    Next.#scripts.init(context);
  }

  /**
   * Resolve with the surfaces of a lazy chunk once it has loaded and been configured.
   *
   * Fetches the chunk if needed. Rejects when it cannot load or the page had no init.
   */
  static ready<K extends keyof NextChunks>(chunk: K): Promise<NextChunks[K]> {
    return Next.#chunks[chunk]();
  }

  /**
   * Install a chunk, called by its bundle as it evaluates.
   *
   * A second copy of a bundle installs nothing, and a bundle of another build than the
   * runtime installs nothing and has the page load again.
   */
  static _extend<K extends keyof Modules>(
    name: K,
    install: (kernel: Kernel) => Modules[K],
    build: string,
  ): void {
    const chunk = Next.#modules[name] as Lazy<Modules[K]> | undefined;
    if (build !== __BUILD__) Next.#runtime.kernel.release();
    else if (chunk && !chunk.landed()) chunk.land(install(Next.#runtime.kernel));
  }

  /** Subscribe to a runtime event, returning an unsubscribe function. */
  // The overloads only narrow the payload type. Every listener is added to one bus.
  static on<K extends keyof NextEventMap>(
    event: K,
    listener: (payload: NextEventMap[K]) => void,
  ): () => void;
  static on(event: string, listener: (payload: unknown) => void): () => void;
  static on(event: string, listener: NextListener): () => void {
    const off = Next.#bus.subscribe(event, listener);
    // ready describes a state, not a moment, so a late subscriber is called at once.
    if (event === "ready" && Next.#ready) deliver(listener, { ...Next.#context });
    return off;
  }

  static use<T>(plugin: NextPlugin<T>): T {
    return plugin(Next);
  }

  // A merge replaces the store with a new object, leaving earlier snapshots intact.
  // JSON has no undefined, so a merge reads an undefined value as a deletion.
  static #mergeContext(data: Record<string, unknown>): void {
    const changed = Object.keys(data);
    const all = Object.entries({ ...Next.#context, ...data });
    Next.#context = Object.fromEntries(all.filter(([, value]) => value !== undefined));
    Next.#bus.emit("context-updated", { context: Next.#context, changed });
  }
}

declare global {
  interface Window {
    Next: typeof Next;
  }
}

window.Next = Next;
