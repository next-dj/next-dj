// Modal layers over the native <dialog> with accept/dismiss semantics, the layers chunk.
// Targets resolve top layer down, so a zone inside the modal wins over the same-named
// page zone underneath. The native modality lives behind an injectable adapter.

import { FOCUSABLE, focusQuietly, focusable } from "./events";
import { readHead, writeHead } from "./head";
import type { Head, HeadPatch } from "./head";
import { fireRemoved } from "./morph";
import type { Navigation } from "./navigation";
import {
  ATTR_ACCEPTED,
  ATTR_BUSY,
  ATTR_CLOSE,
  ATTR_DIALOG,
  ATTR_DISMISS,
  ATTR_ZONE,
  HEADER_ORIGIN,
  absolute,
  currentUrl as pageUrl,
  fire,
  matching,
  pageKey,
  pageOf,
} from "./protocol";
import type { PageUrl, markBusy } from "./protocol";
import type { SendAdapter } from "./wire";

const ACCEPTED_ATTR = ATTR_ACCEPTED;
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
  // The dismiss reason ("escape", "backdrop", "dialog", server text), absent on accept.
  reason?: string;
  dismiss?: boolean;
}

/** Ends the dialog from the runtime side without re-firing dismiss. */
export type DialogControl = () => void;

/** The native dialog modality behind a seam, open traps focus and wires dismiss. */
export interface DialogAdapter {
  open(dialog: HTMLDialogElement, onDismiss: (reason: string) => void): DialogControl;
}

/** The popstate seam, listen registers the Back handler and returns its teardown. */
export interface PopStateAdapter {
  listen(handler: () => void): () => void;
}

interface Layer {
  dialog: HTMLDialogElement;
  root: HTMLElement;
  // The opener link, or null for a server-initiated open. Takes focus on close.
  opener: HTMLElement | null;
  close: DialogControl;
  returnFocus: Element | null;
  // The opening page URL, captured at open time. Sent as X-Next-Origin, the page the
  // server marks the links of a zone for and returns the user to after an action.
  host: string;
  // The host with its fragment, the address a close restores.
  back: PageUrl;
  // The head restored on close, kept current by a meta op of a page under the layer.
  head: Head;
  // Set once a meta op arrived for this layer's own page, so a meta op of a page
  // under it is applied on close instead of over the modal.
  titled: boolean;
  // The page key of the layer's own URL, absent for a layer with no body to fetch. It
  // scopes the body's zones and head even when the browser refused the push.
  pushedUrl?: string;
  // Set once the body envelope announced the URL, so a close announces its replace.
  committed: boolean;
  // Set once the body has mounted, a close mark before that shows the finished result.
  landed?: boolean;
  // The mark of the dialog, which names the layer in the keys of the wire. The body rides
  // a queue of that name, so a refresh meanwhile never takes the first paint away.
  key: string;
  // Drops the held push, so a layer closed before its body reverts it unannounced.
  // Absent when the layer has no history entry of its own.
  drop?: (() => void) | undefined;
}

/** The seams createLayers needs, each defaulting to a platform adapter. */
export interface LayerDeps {
  dispatch: (event: string, detail: Record<string, unknown>) => void;
  // The partial fetch, which GETs the layer body.
  fetch: (request: {
    url: PageUrl;
    zone: string;
    from: Element;
    queue?: string;
    headers?: Record<string, string>;
    turn?: "page" | undefined;
    send?: SendAdapter | undefined;
  }) => Promise<unknown>;
  // Mark comma-joined zone names stale, the zones an accepted layer changed.
  refresh: (names: string) => unknown;
  // The hand-over of a prefetched layer body, undefined until the prefetch serves it.
  take?: (href: PageUrl, zone: string) => SendAdapter | undefined;
  // Abort a queued fetch, so a closed layer drops its body in flight.
  abort?: (key: string) => void;
  // Abort the requests filling a closed dialog, so a late tick morphs no other zone.
  sweep?: (root: Element) => void;
  document?: Document;
  dialog?: DialogAdapter;
  // The navigation shared with the applier, which announces the push a layer holds.
  navigation: Navigation;
  // The busy marks of the runtime, whose state a chunk copy of protocol would not share.
  mark: typeof markBusy;
}

/** The `Next.partial.layers` surface, the runtime's stack over the layers chunk. */
export interface LayerStack {
  /**
   * Resolve a selector on one page first, then top layer down, the base page last.
   *
   * The page is the dialog of a layer or the body, and with alone no other page is
   * searched. Without a page only the walk runs.
   */
  resolveSelector(
    selector: string,
    root: ParentNode,
    page?: Element,
    alone?: boolean,
  ): Element | null;
  /** Resolve a zone in the order of resolveSelector. */
  resolveZone(
    name: string,
    root: ParentNode,
    page?: Element,
    alone?: boolean,
  ): Element | null;
  /** The URL of the page that owns an element, a poll tick GETs this not the bar. */
  urlFor(el: Element): string;
  /** The host page of the layer owning an element, absent outside every layer. */
  hostFor(el: Element): string | undefined;
  /** Record a new URL for an element's page, true when the address bar shows it. */
  rewrite(el: Element, href: string): boolean;
  /** Open a layer, the href resolved against the page as the call reads it. */
  open(opener: HTMLElement | null, href?: string, zone?: string): Promise<void>;
  /**
   * Close a layer, a result accepts and a dismiss rejects with a reason.
   *
   * The layer is the one the element is in, an element of the base page closing nothing.
   * Absent, it is the one at the address of owner, and without both the top layer. The
   * layers above it are dismissed first with the reason "parent".
   */
  close(detail: LayerCloseEvent, from?: Element, owner?: string): void;
  /**
   * Sync a page's head tags, a page under a titled layer shows them once it closes.
   *
   * The page is the one at the address of owner, the given page first when several are.
   * An address no page shows drops them, and without an owner the top layer takes them.
   */
  head(patch: HeadPatch, owner?: string, page?: Element): void;
  /** The page at exactly this address, the dialog of a layer or the body. */
  showing(url: string): Element | undefined;
  /** Append a toast as textContent to the page's tray or its own, return the item. */
  toast(text: string, variant: string): Element;
  /** The number of open layers. */
  size(): number;
}

/** The layers the chunk builds, which the runtime's stack hands every call to. */
export interface Layers extends Omit<LayerStack, "toast" | "open" | "resolveZone"> {
  /** Open a layer on a same-origin href, its dialog built before the request. */
  open(opener: HTMLElement | null, href?: PageUrl, zone?: string): Promise<void>;
  /** Close every layer above the address bar's URL after a popstate. */
  popstate(): void;
  /** Settle the layers an envelope opened, once its ops have filled them. */
  applied(): void;
  /** Accept the open layer of each element a mounted root newly marks done. */
  scan(root: ParentNode): void;
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

export type LayersFactory = (deps: LayerDeps) => Layers;

// The page an address names, its fragment dropped as no request carries one.
function page(href: PageUrl): PageUrl {
  const url = new URL(href);
  url.hash = "";
  return absolute(url);
}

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

  // Top layer first, the order every lookup resolves in.
  function topDown(): Layer[] {
    return [...stack].reverse();
  }

  // The open layer holding an element, its dialog included, absent for the base page.
  function layerOf(el: Element): Layer | undefined {
    const page = pageOf(el);
    return stack.find((layer) => layer.dialog === page);
  }

  function currentUrl(): string {
    return pageUrl(doc);
  }

  function basePage(): string {
    return stack[0]?.host ?? currentUrl();
  }

  // The container of a bare layer still to be filled wins, as the ops after its open are
  // for it. The given page comes next, then the topmost layer holding a match, the base
  // page last. A layer closed since holds no match, so the walk goes past it.
  function resolveSelector(
    selector: string,
    root: ParentNode,
    page?: Element,
    alone = false,
  ): Element | null {
    const found = Array.from(root.querySelectorAll(selector));
    const bare = topDown().find((layer) => !layer.landed && !layer.pushedUrl);
    if (bare && found.includes(bare.root)) return bare.root;
    const walk = [page, ...topDown().map(({ dialog }) => dialog), doc.body];
    for (const next of page && alone ? [page] : walk) {
      const match = found.find((el) => pageOf(el) === next);
      if (match) return match;
    }
    return null;
  }

  // An element inside a layer belongs to its pushed URL, one in no layer to the
  // base page (the bottom layer's host while any is open, else the current URL).
  function urlFor(el: Element): string {
    // A seeded layer pushed no URL, its zones belong to the opening page.
    const layer = layerOf(el);
    return layer === undefined ? basePage() : (layer.pushedUrl ?? layer.host);
  }

  // The opening page of the layer an element is in. A mutation fired there sends it as
  // X-Next-Origin, so the server returns the user to the host.
  function hostFor(el: Element): string | undefined {
    return layerOf(el)?.host;
  }

  // A filter inside a layer updates the layer's own URL with the address bar, so a
  // close still replaces it with the host. A layer that wrote no URL, and the base
  // page under one that did, leave the address bar unchanged.
  function rewrite(el: Element, href: string): boolean {
    const layer = layerOf(el);
    const page = layer?.pushedUrl ?? basePage();
    if (layer?.committed === false || page !== currentUrl()) return false;
    if (layer !== undefined) layer.pushedUrl = pageKey(href, doc);
    return true;
  }

  async function open(
    opener: HTMLElement | null,
    href?: PageUrl,
    zone?: string,
  ): Promise<void> {
    // A second open for a busy opener is dropped here, so neither path stacks a modal.
    if (opener?.hasAttribute(ATTR_BUSY) === true) return;
    // The push keeps the fragment, the page key, the fetch and the prefetch drop it.
    const seed =
      href !== undefined && zone !== undefined
        ? { href, zone, owner: pageKey(href, doc), url: page(href) }
        : undefined;
    // A layer for the page the top layer shows shares its history entry, since popstate
    // cannot tell two identical pushes apart. While that page is pending it is dropped.
    const top = topLayer();
    const sharesOwner = seed !== undefined && top?.pushedUrl === seed.owner;
    if (sharesOwner && !top.committed) return;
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
    // The opening page, captured before the request so a later navigation cannot
    // move it. The query is kept, so a filtered host comes back with its filters.
    const host = currentUrl();
    const back = absolute(new URL(doc.URL));
    // Taken while the address bar still shows the host the prefetch was asked over.
    const send = seed && deps.take?.(seed.url, seed.zone);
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
    const layer: Layer = {
      dialog,
      root,
      opener,
      close,
      returnFocus,
      host,
      back,
      head: readHead(doc),
      titled: false,
      committed: false,
      key,
    };
    stack.push(layer);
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
    // A body fetch needs both the URL and the zone. A zone-only or empty open
    // shows a bare modal for a later patch to seed, with no history entry.
    try {
      if (seed !== undefined) {
        // The pushed URL makes the modal shareable, and Back closes it while it loads.
        layer.pushedUrl = seed.owner;
        if (!sharesOwner)
          layer.drop = deps.navigation.hold(
            seed.owner,
            seed.href,
            () => (layer.committed = true),
          );
      }
      emit("partial:layer-opened", { opener, root });
      if (seed === undefined) settling.push(land);
      else {
        await deps.fetch({
          url: seed.url,
          zone: seed.zone,
          from: root,
          queue: key,
          headers: { [HEADER_ORIGIN]: host },
          // A layer the server or page code opened is no action of the visitor.
          turn: opener ? "page" : undefined,
          send,
        });
        if (sharesOwner) layer.committed = true;
        land();
      }
    } catch (e) {
      remove(layer);
      throw e;
    } finally {
      release();
    }
  }

  function close(detail: LayerCloseEvent, from?: Element, owner?: string): void {
    const page = from ?? (owner === undefined ? topLayer()?.dialog : showing(owner));
    const layer = page && layerOf(page);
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
    emit("partial:layer-accepted", { result: detail.result });
    // The zones the opener names are stale now, so the list under the modal morphs.
    const accepted = layer.opener?.getAttribute(ACCEPTED_ATTR);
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
  function dismissFrom(dialog: HTMLDialogElement, reason: string): void {
    const layer = layerOf(dialog);
    if (layer === undefined) return;
    remove(layer);
    emit("partial:layer-dismissed", { reason });
  }

  // Splice the layer out, end its dialog, and return focus to the opener.
  function remove(layer: Layer): void {
    const index = stack.indexOf(layer);
    // remove can run twice for one layer. A dismiss gesture removes it while the body
    // fetch is in flight, and the rejection of open calls it again, as a no-op.
    if (index === -1) return;
    const commit = deps.navigation.begin();
    try {
      stack.splice(index, 1);
      layer.drop?.();
      deps.abort?.(layer.key);
      deps.sweep?.(layer.dialog);
      layer.close();
      // Fire next:removed on the detaching root so an island inside the modal
      // unmounts before the subtree leaves the document, the apply verbs' contract.
      fireRemoved(layer.dialog);
      layer.dialog.remove();
      if (layer.returnFocus instanceof HTMLElement) layer.returnFocus.focus();
      // After a programmatic close the URL is still the pushed one, so the owner of the
      // entry replaces it with the host. After Back the browser has already changed it.
      if (
        layer.drop !== undefined &&
        layer.committed &&
        currentUrl() === layer.pushedUrl
      )
        commit.write({ href: layer.back, action: "replace" });
      // The saved head passes to the layer above, or is written when none is above.
      const above = stack[index];
      if (above !== undefined) above.head = layer.head;
      else writeHead(doc, layer.head);
    } finally {
      commit.end();
    }
  }

  // A page's tags update the saved head of each layer above it up to the first titled
  // one, and are written to the document only when no titled layer covers the page. The
  // tags of an address no page shows any more are stale.
  function head(patch: HeadPatch, owner?: string, page?: Element): void {
    const at =
      owner === undefined ? (topLayer()?.dialog ?? doc.body) : showing(owner, page);
    if (at === undefined) return;
    const own = layerOf(at);
    if (own !== undefined) own.titled = true;
    for (const layer of stack.slice(own ? stack.indexOf(own) + 1 : 0)) {
      layer.head = { ...layer.head, ...patch };
      if (layer.titled) return;
    }
    writeHead(doc, patch);
  }

  // Back closes every layer above the bar's URL and answers the page left on screen.
  function popstate(): void {
    const base = stack[0]?.host;
    deps.navigation.popped(() => {
      for (;;) {
        const layers = topDown();
        const anchor = layers.find((layer) => layer.drop !== undefined);
        if (anchor === undefined) return base;
        if (anchor.pushedUrl === currentUrl()) return anchor.pushedUrl;
        for (const layer of layers) {
          dismissFrom(layer.dialog, "popstate");
          if (layer === anchor) break;
        }
      }
    });
  }

  function emit(event: string, detail: Record<string, unknown>): void {
    fire(doc, deps.dispatch, event, detail);
  }

  // A layer may show the very address of the page under it, so the page asking wins. A
  // layer with no address of its own shows none, and its zones answer for its host.
  function showing(url: string, asking?: Element): Element | undefined {
    const address = pageKey(url, doc);
    const shown: Element[] = topDown()
      .filter(({ pushedUrl }) => pushedUrl === address)
      .map(({ dialog }) => dialog);
    if (address === basePage()) shown.push(doc.body);
    return shown.find((page) => page === asking) ?? shown[0];
  }

  const exposed = {
    showing,
    resolveSelector,
    urlFor,
    hostFor,
    rewrite,
    open,
    close,
    head,
    size: () => stack.length,
    popstate,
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
