// The layer stack as the runtime sees it. Modal layers ship in the layers chunk, which a
// page without a layer link never fetches. Toasts stay here, as any page may get one.

import type { BeforeApply } from "./apply";
import type { LazyModule } from "./chunks";
import { isPlainActivation } from "./events";
import type { Layers, LayersFactory, LayerStack } from "./layers";
import type { Pages } from "./pages";
import {
  ATTR_BUSY,
  ATTR_LAYER,
  ATTR_TOAST,
  ATTR_TOASTS,
  matching,
  sameOrigin,
} from "./protocol";
import type { Fire, PartialError } from "./protocol";

/** The seams of the stack, the chunk factory and what the chunk is built with. */
export interface StackDeps {
  fire: Fire;
  document?: Document;
  chunk: LazyModule<LayersFactory>;
  build: (factory: LayersFactory) => Layers;
  // The pages on screen, which hold the tray of a toast and resolve a layer link.
  pages: Pick<Pages, "find" | "link">;
  // The full visit a layer link falls back to when the chunk cannot load.
  navigate: (href: string) => void;
}

/** The stack the runtime shares, its layers chunk behind it once loaded. */
export interface Stack
  extends LayerStack, Pick<Layers, "applied" | "dismiss" | "step"> {
  /** Append a toast as textContent to the page's tray or its own, return the item. */
  toast(text: string, variant: string): Element;
  /** Hold an envelope that opens a layer until the chunk has loaded. */
  before(detail: BeforeApply): void;
  /** Load the chunk once a mount finds a layer link, then close the layers it marks. */
  scan(root: ParentNode): void;
  /** Bind the layer link clicks, returning the teardown. */
  install(doc: Document): () => void;
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

/** Build the runtime's stack, the chunk's layers taking over every call once built. */
export function createStack(deps: StackDeps): Stack {
  const doc = deps.document ?? document;
  const { pages } = deps;
  const factory = deps.chunk.get();
  let layers = factory && deps.build(factory);
  let built: Element | undefined;
  let detach: (() => void) | undefined;

  const load = async (): Promise<Layers | undefined> => {
    const loaded = deps.chunk.get() ?? (await deps.chunk.load());
    return (layers ??= loaded && deps.build(loaded));
  };

  // A tray of the page wins top layer down, so the runtime builds one only as a fallback.
  function tray(): Element {
    const found = pages.find(`[${ATTR_TOASTS}]`);
    if (found) return found;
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
    // No zone or no href is a plain navigation, the no-JS path is untouched.
    if (!zone || !opener.getAttribute("href") || !isPlainActivation(event, opener))
      return;
    // A link off this origin stays native.
    const href = pages.link(opener);
    if (!href || !sameOrigin(href, doc)) return;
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
    // Resolved on the page of the opener before the chunk loads, an href naming no page
    // of this origin refused.
    const at = href === undefined ? href : pages.link(opener ?? undefined, href, true);
    const url = at && sameOrigin(at, doc);
    if (href !== undefined && !url) {
      deps.fire("partial:error", {
        kind: "op",
        op: "layer.open",
        error: new TypeError(`refused URL ${href}`),
      } satisfies PartialError);
      return;
    }
    const loaded = layers ?? (await load());
    if (loaded) await loaded.open(opener, url, zone);
    else if (url) deps.navigate(url);
  }

  const stack: Omit<Stack, "_reset"> = {
    open,
    close: (detail, from) => layers?.close(detail, from),
    dismiss: (el) => layers?.dismiss(el),
    step: (el, url) => layers?.step(el, url),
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
      else if (matching(root, `[${ATTR_LAYER}]`).length) void load();
    },
    install(target) {
      // A page installs it once, a harness as often as it builds one.
      TEST: detach?.();
      const controller = new AbortController();
      target.addEventListener("click", onClick, { signal: controller.signal });
      return (detach = () => controller.abort());
    },
  };

  TEST: (stack as Stack)._reset = () => {
    layers?._reset();
    built?.remove();
    built = undefined;
    // Drop the click listener install bound, so a reset leaves none.
    detach?.();
  };

  return stack as Stack;
}
