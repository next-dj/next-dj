// The layer stack as the runtime sees it. Modal layers ship in the layers chunk, so a
// page without a layer link never fetches them, and until the chunk loads every lookup
// answers for the base page alone. Toasts stay here, since any page may receive one.

import { defaultPopState } from "./adapters";
import type { BeforeApply } from "./apply";
import type { LazyModule } from "./chunks";
import { isPlainActivation } from "./events";
import { writeHead } from "./head";
import type { HeadPatch } from "./head";
import type { Layers, LayersFactory, LayerStack, PopStateAdapter } from "./layers";
import type { Navigation } from "./navigation";
import {
  ATTR_BUSY,
  ATTR_LAYER,
  ATTR_TOAST,
  ATTR_TOASTS,
  ATTR_ZONE,
  currentUrl,
  holding,
  linkUrl,
  matching,
  pageKey,
  sameOrigin,
} from "./protocol";
import type { Fire, PartialError } from "./protocol";

/** The seams of the stack, the chunk factory and what the chunk is built with. */
export interface StackDeps {
  fire: Fire;
  document?: Document;
  chunk: LazyModule<LayersFactory>;
  build: (factory: LayersFactory) => Layers;
  // A popstate with no layer open is still announced, the router may own it.
  navigation: Pick<Navigation, "popped">;
  // The full visit a layer link falls back to when the chunk cannot load.
  navigate: (href: string) => void;
}

/** The stack the runtime shares, its layers chunk behind it once loaded. */
export interface Stack extends LayerStack {
  /** Hold an envelope that opens a layer until the chunk has loaded. */
  before(detail: BeforeApply): void;
  /** Tell the layers the ops of an envelope have run. */
  applied(): void;
  /** Load the chunk once a mount finds a layer link, then close the layers it marks. */
  scan(root: ParentNode): void;
  /** Bind the layer link clicks and the popstate, returning the teardown. */
  install(doc: Document, popstate?: PopStateAdapter): () => void;
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

/** Build the runtime's stack, the chunk's layers taking over every call once built. */
export function createStack(deps: StackDeps): Stack {
  const doc = deps.document ?? document;
  const { navigation } = deps;
  const factory = deps.chunk.get();
  let layers = factory && deps.build(factory);
  let built: Element | undefined;
  let detach: (() => void) | undefined;

  const load = async (): Promise<Layers | undefined> => {
    const loaded = deps.chunk.get() ?? (await deps.chunk.load());
    return (layers ??= loaded && deps.build(loaded));
  };

  const resolveSelector: Stack["resolveSelector"] = (...lookup) =>
    layers ? layers.resolveSelector(...lookup) : doc.querySelector(lookup[0]);

  const showing: Stack["showing"] = (url) =>
    layers
      ? layers.showing(url)
      : pageKey(url, doc) === currentUrl(doc)
        ? doc.body
        : undefined;

  // A tray of the page wins top layer down, so the runtime builds one only as a fallback.
  function tray(): Element {
    const found = resolveSelector(`[${ATTR_TOASTS}]`);
    if (found !== null) return found;
    built = doc.createElement("div");
    built.setAttribute(ATTR_TOASTS, "");
    built.setAttribute("aria-live", "polite");
    doc.body.append(built);
    return built;
  }

  function onClick(event: Event): void {
    const target = event.target;
    const opener = target instanceof Element ? target.closest(`[${ATTR_LAYER}]`) : null;
    if (!(opener instanceof HTMLElement)) return;
    const zone = opener.getAttribute(ATTR_LAYER);
    const raw = opener.getAttribute("href");
    // No zone or no href is a plain navigation, the no-JS path is untouched.
    if (!zone || !raw || !isPlainActivation(event, opener)) return;
    // Resolved as the browser would follow it, so a link off this origin stays native.
    const href = linkUrl(raw, doc);
    if (href === undefined || sameOrigin(href, doc) === undefined) return;
    event.preventDefault();
    // A second click while the first is in flight is dropped, no double dialog.
    if (!opener.hasAttribute(ATTR_BUSY)) void open(opener, href, zone);
  }

  // Loaded layers open in the same task, so a second click finds the opener busy. A chunk
  // that cannot load leaves a link the full visit it is without scripts.
  async function open(
    opener: HTMLElement | null,
    href?: string,
    zone?: string,
  ): Promise<void> {
    // Resolved before the chunk loads, an href naming no page of this origin refused.
    const url = href === undefined ? undefined : sameOrigin(href, doc);
    if (href !== undefined && url === undefined) {
      deps.fire("partial:error", {
        kind: "op",
        op: "layer.open",
        error: new TypeError(`refused URL ${href}`),
      } satisfies PartialError);
      return;
    }
    const loaded = layers ?? (await load());
    if (loaded) await loaded.open(opener, url, zone);
    else if (url !== undefined) deps.navigate(url);
  }

  const stack: Omit<Stack, "_reset"> = {
    resolveZone: (name, ...page) => resolveSelector(holding(ATTR_ZONE, name), ...page),
    resolveSelector,
    showing,
    urlFor: (el) => layers?.urlFor(el) ?? currentUrl(doc),
    hostFor: (el) => layers?.hostFor(el),
    rewrite: (el, href) => layers?.rewrite(el, href) ?? true,
    open,
    close: (detail, from, owner) => layers?.close(detail, from, owner),
    // With no layer open the tags of the page on screen are written as they come.
    head(patch: HeadPatch, owner?: string, page?: Element) {
      if (layers) layers.head(patch, owner, page);
      else if (owner === undefined || showing(owner)) writeHead(doc, patch);
    },
    // textContent, never innerHTML, so a server toast string cannot smuggle markup.
    toast(text, variant) {
      const item = doc.createElement("div");
      item.setAttribute(ATTR_TOAST, variant);
      item.textContent = text;
      tray().append(item);
      deps.fire("next:toast", { text, variant, element: item });
      return item;
    },
    size: () => layers?.size() ?? 0,
    before(detail) {
      if (layers || !detail.envelope.ops.some((op) => op.op === "layer.open")) return;
      void load().finally(detail.hold());
    },
    applied: () => layers?.applied(),
    // No layer is open before the chunk loads, so only a loaded one has any to close.
    scan(root) {
      if (layers) layers.scan(root);
      else if (matching(root, `[${ATTR_LAYER}]`).length > 0) void load();
    },
    install(target, popstate = defaultPopState()) {
      detach?.();
      const controller = new AbortController();
      const { signal } = controller;
      target.addEventListener("click", onClick, { signal });
      const stop = popstate.listen(() =>
        layers ? layers.popstate() : navigation.popped(() => undefined),
      );
      signal.addEventListener("abort", stop, { once: true });
      detach = () => controller.abort();
      return detach;
    },
  };

  TEST: (stack as Stack)._reset = () => {
    layers?._reset();
    built?.remove();
    built = undefined;
    // Drop the click and popstate listeners install bound, so a reset leaves none.
    detach?.();
  };

  return stack as Stack;
}
