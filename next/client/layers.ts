// Modal layers over the native <dialog> with accept/dismiss semantics, the layers chunk.
// The address, the entry and the head of a layer belong to the pages of the core. The
// native modality lives behind an injectable adapter.

import { FOCUSABLE, focusQuietly, focusable } from "./events";
import { fireRemoved } from "./morph";
import type { Pages } from "./pages";
import {
  ATTR_ACCEPTED,
  ATTR_BUSY,
  ATTR_CLOSE,
  ATTR_DIALOG,
  ATTR_DISMISS,
  ATTR_HISTORY,
  ATTR_ZONE,
  bare,
  matching,
  pageOf,
} from "./protocol";
import type { Fire, Judged, PageUrl, verdictOf } from "./protocol";
import type { markBusy } from "./state";
import type { Errand, SendAdapter, WireRequest } from "./wire";

const HEADING = "h1,h2,h3,h4,h5,h6,[role=heading]";

/** Focus the autofocus control of a layer, else its heading, else its first control. */
export function focusIn(dialog: HTMLDialogElement): void {
  const pick = (selector: string): HTMLElement | null =>
    dialog.querySelector<HTMLElement>(selector);
  const heading = pick(HEADING);
  focusQuietly(
    pick("[autofocus]") ?? (heading && focusable(heading)) ?? pick(FOCUSABLE) ?? dialog,
  );
}

/** The detail passed to close, an accept result or a dismiss reason. */
export interface LayerCloseEvent {
  // The accept result, absent on a dismiss.
  result?: unknown;
  // "escape", "backdrop", "dialog", "refused" or a text of the server, absent on accept.
  reason?: string | undefined;
  dismiss?: boolean;
}

/** Ends the dialog from the runtime side without re-firing dismiss. */
export type DialogControl = () => void;

/** The native dialog modality behind a seam, open traps focus and wires dismiss. */
export interface DialogAdapter {
  open(dialog: HTMLDialogElement, onDismiss: (reason: string) => void): DialogControl;
}

interface Layer {
  dialog: HTMLDialogElement;
  // The opener link, or null for a server-initiated open. Takes focus on close.
  opener: HTMLElement | null;
  close: DialogControl;
  returnFocus: Element | null;
  // The zone its link or its op named, which a step of it is fetched for again.
  zone: string | undefined;
  // Set once the body or the step has mounted, a close mark it brings itself shows the
  // finished result.
  landed?: boolean;
  // The mark of the dialog, which names the layer in the keys of the wire. The body rides
  // a queue of that name, so a layer that closes ends it.
  key: string;
}

/** The seams createLayers needs, each defaulting to a platform adapter. */
export interface LayerDeps {
  fire: Fire;
  // The partial fetch, which GETs the layer body.
  fetch: (
    request: Pick<WireRequest, "url" | "queue" | "turn" | "send"> & {
      zone: string;
      from: Element;
    },
    errand: Pick<Errand, "land" | "leaves">,
  ) => Promise<Judged>;
  // Mark comma-joined zone names stale, the zones an accepted layer changed.
  refresh: (names: string) => void;
  // The hand-over of a prefetched layer body, undefined until the prefetch serves it.
  take: (href: PageUrl, zone: string) => SendAdapter | undefined;
  // Abort a queued fetch, so a closed layer drops its body in flight.
  abort: (key: string) => void;
  // Abort the requests filling a closed dialog, so a late tick morphs no other zone.
  sweep: (root: Element) => void;
  document?: Document;
  dialog?: DialogAdapter;
  // The pages on screen, which hold the address, the entry and the head of each layer.
  pages: Pick<Pages, "begin" | "close" | "open" | "opened">;
  // The busy marks of the runtime, whose state a chunk copy of protocol would not share.
  mark: typeof markBusy;
  // The reading of an outcome, which the runtime holds for every chunk.
  verdict: typeof verdictOf;
}

/** The `Next.partial.layers` surface. */
export interface LayerStack {
  /** Open a layer, the href resolved against the page as the call reads it. */
  open(opener: HTMLElement | null, href?: string, zone?: string): Promise<void>;
  /**
   * Close a layer, a result accepts and a dismiss rejects with a reason.
   *
   * The layer is the one the element is in, an element of the base page closing none,
   * and the top one without an element. Those above it are dismissed first, each with
   * the reason "parent".
   */
  close(detail: LayerCloseEvent, from?: Element): void;
  /** The number of open layers. */
  size(): number;
}

/** The layers the chunk builds, which the runtime's stack hands every call to. */
export interface Layers extends Omit<LayerStack, "open"> {
  /** Open a layer on a same-origin href, its dialog built before the request. */
  open(opener: HTMLElement | null, href?: PageUrl, zone?: string): Promise<void>;
  /** Dismiss the layer of a dialog that Back has left. */
  dismiss(el: Element): void;
  /** Fill a layer with the step at an address, without one end the fill on its way. */
  step(el: Element, url?: PageUrl): void;
  /** Settle the layers an envelope opened, once its ops have filled them. */
  applied(): void;
  /** Accept the open layer of each element a mounted root newly marks done. */
  scan(root: ParentNode): void;
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

export type LayersFactory = (deps: LayerDeps) => Layers;

/** The layer stack over the seams in deps, defaulting each to a platform adapter. */
export function createLayers(deps: LayerDeps): Layers {
  const doc = deps.document ?? document;
  const dialogAdapter = deps.dialog ?? nativeDialog();
  const stack: Layer[] = [];
  const settling: (() => void)[] = [];
  // The elements a scan met carrying a readable close mark, each closing once.
  const marked = new Set<Element>();
  let serial = 0;

  function topLayer(): Layer | undefined {
    return stack[stack.length - 1];
  }

  // Top layer first, the order the layers close in.
  function topDown(): Layer[] {
    return [...stack].reverse();
  }

  // The open layer holding an element, its dialog included, absent for the base page.
  function layerOf(el: Element): Layer | undefined {
    const page = pageOf(el);
    return stack.find((layer) => layer.dialog === page);
  }

  // GET the body of a layer, or a step of it. An answer that loads a page closes the
  // layer first, so Back from that page shows the host and no address without a page.
  function fill(
    { dialog, key, zone }: Layer,
    url: PageUrl,
    request: Pick<WireRequest, "turn" | "send">,
    land: () => void,
    leaves: (href: string | undefined) => boolean,
  ): Promise<Judged> {
    return deps.fetch(
      { url, zone: String(zone), from: dialog, queue: key, ...request },
      {
        land() {
          land();
          deps.pages.opened(dialog);
        },
        leaves(href) {
          dismissFrom(dialog, "refused");
          return leaves(href);
        },
      },
    );
  }

  async function open(
    opener: HTMLElement | null,
    href?: PageUrl,
    zone?: string,
  ): Promise<void> {
    // A second open for a busy opener is dropped here, so neither path stacks a modal.
    if (opener?.hasAttribute(ATTR_BUSY) === true) return;
    // The entry keeps the fragment, the fetch and the prefetch drop it.
    const seed =
      href !== undefined && zone !== undefined ? { zone, url: bare(href) } : undefined;
    const dialog = doc.createElement("dialog");
    const key = `layer:${++serial}`;
    dialog.setAttribute(ATTR_DIALOG, key);
    const root = doc.createElement("div");
    // A seeded zone names the container before the request, so the first morph
    // resolves the target normally. An empty open leaves the shell unnamed.
    if (zone !== undefined) root.setAttribute(ATTR_ZONE, zone);
    dialog.append(root);
    doc.body.append(dialog);
    const returnFocus = doc.activeElement;
    // Taken while the top page is still the host the prefetch was asked over.
    const send = seed && deps.take(seed.url, seed.zone);
    // A browser dismiss gesture (Esc, backdrop, dialog form) reaches the same
    // close path as a server dismiss, so the reason flows through one channel.
    const close = dialogAdapter.open(dialog, (reason) => dismissFrom(dialog, reason));
    // A dismiss control needs no <form method="dialog">, so a close button keeps the
    // place a UI kit positions it in, a direct child of the modal header.
    dialog.addEventListener("click", (event) => {
      const reason =
        event.target instanceof Element
          ? event.target.closest(`[${ATTR_DISMISS}]`)?.getAttribute(ATTR_DISMISS)
          : null;
      if (typeof reason !== "string" || event.defaultPrevented) return;
      event.preventDefault();
      dismissFrom(dialog, reason === "" ? "dialog" : reason);
    });
    const layer: Layer = { dialog, opener, close, returnFocus, key, zone };
    stack.push(layer);
    // A body fetch needs both the URL and the zone. A zone-only or empty open shows a
    // bare modal for a later patch to seed, which has no address. That of any other one
    // makes it shareable, and Back closes it while it loads, unless its link says no.
    deps.pages.open(dialog, seed && href, opener?.matches(`[${ATTR_HISTORY}=off]`));
    // Focus moves in at once and again as the body lands, only while it sits where the
    // last move left it and no layer opened above, so a user who moved it keeps it.
    let placed: Element | null = null;
    const settle = (): void => {
      if (topLayer() !== layer || (placed && doc.activeElement !== placed)) return;
      focusIn(dialog);
      placed = doc.activeElement;
    };
    settle();
    // The body lands once the envelope filling it has mounted, the one seeding a bare
    // modal included, so a close mark the body brings itself closes nothing.
    const land = (): void => {
      layer.landed = true;
      settle();
    };
    // Both ends go busy before the request, and the opener's flag is what the
    // double-click guard above reads. Nothing awaits before this line.
    const release = deps.mark([opener, root]);
    try {
      deps.fire("partial:layer-opened", { opener, root });
      if (seed === undefined) settling.push(land);
      else {
        // A layer the server or page code opened is no action of the visitor.
        const turn = opener ? "page" : undefined;
        const outcome = await fill(
          layer,
          seed.url,
          { turn, send },
          () => undefined,
          () => true,
        );
        const { envelope, error } = outcome;
        // Nothing asks for the body again, so an overload is as final here as a refusal.
        const overload = !envelope && error?.kind === "http" && error.status === 429;
        if (overload || deps.verdict(outcome) === "refusal")
          return dismissFrom(dialog, "refused");
        land();
      }
    } catch (e) {
      remove(layer);
      throw e;
    } finally {
      release();
    }
  }

  // Back or Forward went to another step of a layer. The bar names it already, so the
  // layer closes where the content of the step does not come.
  async function step(el: Element, url?: PageUrl): Promise<void> {
    const layer = layerOf(el);
    if (!layer) return;
    deps.abort(layer.key);
    if (!url) return;
    const { dialog } = layer;
    const at = bare(url);
    const outcome = await fill(
      layer,
      at,
      { turn: "page" },
      () => {
        // A mark the step brings itself shows a finished result, as in a body. One that
        // comes ahead of it is of the step on screen.
        layer.landed = false;
        // Another step is another page, so no text typed in this one passes to it.
        for (const body of dialog.children) {
          for (const child of Array.from(body.children)) fireRemoved(child);
          body.replaceChildren();
        }
      },
      // The visitor asked for a step of the layer, not for the document at its address.
      (href) => href !== at,
    );
    layer.landed = true;
    if (outcome.status === "dropped" || !dialog.isConnected) return;
    if (deps.verdict(outcome) !== "answer") return dismissFrom(dialog, "refused");
    if (topLayer() === layer && !dialog.contains(doc.activeElement)) focusIn(dialog);
  }

  function close(detail: LayerCloseEvent, from?: Element): void {
    const layer = from ? layerOf(from) : topLayer();
    if (layer === undefined) return;
    // The layers above go first, as Back dismisses every layer above its anchor.
    for (const above of topDown()) {
      if (above === layer) break;
      dismissFrom(above.dialog, "parent");
    }
    if (detail.dismiss === true) {
      dismissFrom(layer.dialog, detail.reason ?? "dismissed");
      return;
    }
    remove(layer);
    deps.fire("partial:layer-accepted", { result: detail.result });
    // The zones the opener names are stale now, so the list under the modal morphs.
    const accepted = layer.opener?.getAttribute(ATTR_ACCEPTED);
    if (accepted) deps.refresh(accepted);
  }

  // A zone whose render marks the work done accepts the landed layer holding it, once
  // per mark that appears. Morph keeps an element, so a tick that keeps the mark closes
  // nothing, and a mark the body brought shows the finished result instead. An element
  // that lost the mark or left the document counts as unmarked again.
  function scan(root: ParentNode): void {
    for (const el of marked)
      if (!el.isConnected || !el.hasAttribute(ATTR_CLOSE)) marked.delete(el);
    for (const el of matching(root, `[${ATTR_CLOSE}]`)) {
      let result: unknown;
      // An unreadable value counts as no mark, the dev diagnostics report it.
      try {
        result = JSON.parse(String(el.getAttribute(ATTR_CLOSE)));
      } catch {
        continue;
      }
      if (marked.has(el)) continue;
      marked.add(el);
      if (layerOf(el)?.landed === true) close({ result }, el);
    }
  }

  // A browser dismiss gesture finds its own layer by dialog and rejects it.
  function dismissFrom(dialog: Element, reason: string): void {
    const layer = layerOf(dialog);
    if (layer === undefined) return;
    remove(layer);
    deps.fire("partial:layer-dismissed", { reason });
  }

  // Splice the layer out, end its dialog, and return focus to the opener.
  function remove(layer: Layer): void {
    const index = stack.indexOf(layer);
    // remove can run twice for one layer. A dismiss gesture removes it while the body
    // fetch is in flight, and the rejection of open calls it again, as a no-op.
    if (index === -1) return;
    const end = deps.pages.begin();
    try {
      stack.splice(index, 1);
      deps.abort(layer.key);
      deps.sweep(layer.dialog);
      layer.close();
      // Fire next:removed on the detaching root so an island inside the modal
      // unmounts before the subtree leaves the document, the apply verbs' contract.
      fireRemoved(layer.dialog);
      layer.dialog.remove();
      if (layer.returnFocus instanceof HTMLElement) layer.returnFocus.focus();
    } finally {
      deps.pages.close(layer.dialog);
      end();
    }
  }

  const exposed = {
    open,
    close,
    size: () => stack.length,
    dismiss: (el) => dismissFrom(el, "popstate"),
    step: (el, url) => void step(el, url),
    scan,
    applied() {
      for (const settle of settling.splice(0)) settle();
    },
  } satisfies Omit<Layers, "_reset"> as Layers;

  TEST: exposed._reset = () => {
    for (const layer of topDown()) remove(layer);
  };

  return exposed;
}

/** The default modality over the native <dialog>, showModal traps focus for us. */
export function nativeDialog(): DialogAdapter {
  return { open: openNativeDialog };
}

// Kept beside the layers rather than among the platform adapters, since the dismiss
// gestures are runtime logic. Only showModal and close belong to the browser.
function openNativeDialog(
  dialog: HTMLDialogElement,
  onDismiss: (reason: string) => void,
): DialogControl {
  const controller = new AbortController();
  const signal = controller.signal;
  dialog.addEventListener(
    "cancel",
    (event) => {
      event.preventDefault();
      onDismiss("escape");
    },
    { signal },
  );
  // <form method="dialog"> closes with returnValue as the reason. A runtime close
  // aborts these listeners first, so it never comes back through here.
  dialog.addEventListener("close", () => onDismiss(dialog.returnValue || "dialog"), {
    signal,
  });
  // A click whose target is the dialog itself hit the backdrop, since children
  // receive the inner clicks, so element identity is the hit test.
  dialog.addEventListener(
    "click",
    (event) => {
      if (event.target === dialog) onDismiss("backdrop");
    },
    { signal },
  );
  dialog.showModal();
  return (): void => {
    controller.abort();
    if (dialog.open) dialog.close();
  };
}
