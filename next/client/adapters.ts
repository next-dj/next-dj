// Default platform adapters over the browser globals jsdom cannot drive. Each seam is
// injectable so callers run against mocks, and its own suite drives it over stubs.

import type { HistoryAdapter } from "./apply";
import type { PopStateAdapter } from "./layers";
import type { SessionStore } from "./leave";
import type { RouterHost } from "./router";
import type { Move } from "./morph";
import type { VisibilityAdapter } from "./sse";
import type { WebSocketAdapter } from "./ws";
import type { ConfirmAdapter, IntersectionAdapter } from "./triggers";
import type { Clock, FetchAdapter, Navigate } from "./wire";

/** The fetch seam, a real fetch would hit the network in tests. */
export function defaultFetch(): FetchAdapter {
  return (input, init) => globalThis.fetch(input, init);
}

// The gap between the two clocks of a browser past which one of them has jumped.
const JUMP_MS = 1000;

/**
 * The clock seam every span of the runtime is measured by, over the window timers.
 *
 * It never goes back, as `Date` does once someone sets it, and runs on while the device
 * sleeps, as `performance` does not on most systems.
 */
export function defaultClock(): Clock {
  const gap = (): number => Date.now() - performance.now();
  let seen = gap();
  let slept = 0;
  return {
    now() {
      const jump = gap() - seen;
      if (Math.abs(jump) > JUMP_MS) {
        seen += jump;
        slept += Math.max(jump, 0);
      }
      return performance.now() + slept;
    },
    setTimeout: (handler, ms) => window.setTimeout(handler, ms),
    clearTimeout: (handle) => window.clearTimeout(handle),
  };
}

/**
 * Append a script or a sheet and call done once, on its load, its error or the timeout.
 *
 * The first outcome is the only one, as a browser is free to fire load after the timeout
 * or load and error both. The teardown it returns calls nothing.
 */
export function appendTag(
  el: HTMLLinkElement | HTMLScriptElement,
  nonce: string | undefined,
  ms: number,
  done: (loaded: boolean) => void,
  clock = defaultClock(),
): () => void {
  const cancel = (): void => {
    clock.clearTimeout(timer);
    el.onload = el.onerror = null;
  };
  const end = (loaded: boolean): void => {
    cancel();
    done(loaded);
  };
  el.onload = () => end(true);
  el.onerror = () => end(false);
  if (nonce !== undefined) el.nonce = nonce;
  el.ownerDocument.head.append(el);
  const timer = clock.setTimeout(() => end(false), ms);
  return cancel;
}

/** The document load seam, jsdom does not implement location.assign. */
export function defaultNavigate(): Navigate {
  return (url) => {
    const { location } = globalThis;
    location.assign(url);
    // An address that moved at once named a place on the page, so nothing loaded.
    if (url.includes("#") && location.href === url) location.reload();
  };
}

/** The reload seam, jsdom does not implement location.reload. */
export function defaultReload(): () => void {
  return () => globalThis.location.reload();
}

/** The history seam the navigation writes through, over the History global. */
export function defaultHistory(): HistoryAdapter {
  return {
    push: (href, state = null) => globalThis.history.pushState(state, "", href),
    replace: (href, state = null) => globalThis.history.replaceState(state, "", href),
  };
}

/** The popstate seam, the Back gesture is a browser global jsdom does not drive. */
export function defaultPopState(): PopStateAdapter {
  return {
    listen(handler) {
      const fn = (): void => handler();
      window.addEventListener("popstate", fn);
      return () => window.removeEventListener("popstate", fn);
    },
  };
}

/** The confirm gate for data-next-confirm, window.confirm blocks on a native dialog. */
export function defaultConfirm(): ConfirmAdapter {
  return (text) => globalThis.confirm(text);
}

/** The store of the loop guard, as sessionStorage throws in private mode. */
export function defaultSession(): SessionStore {
  return {
    get(key) {
      try {
        return globalThis.sessionStorage.getItem(key);
      } catch {
        return null;
      }
    },
    set(key, value) {
      try {
        globalThis.sessionStorage.setItem(key, value);
      } catch {
        // A full or disabled store keeps nothing, which the loop guard reads back.
      }
    },
  };
}

/** The reveal geometry, jsdom fires no IntersectionObserver callbacks. */
export function defaultObserver(): IntersectionAdapter {
  // One shared observer per distinct root margin. An infinite scroll arms a sentinel
  // per page, and a per-element observer would outlive its target.
  const callbacks = new WeakMap<Element, (visible: boolean) => void>();
  const observers = new Map<string, IntersectionObserver>();
  const report: IntersectionObserverCallback = (entries) => {
    for (const entry of entries) callbacks.get(entry.target)?.(entry.isIntersecting);
  };
  const shared = (rootMargin: string): IntersectionObserver => {
    let made = observers.get(rootMargin);
    if (made === undefined) {
      try {
        made = new IntersectionObserver(report, { rootMargin });
      } catch {
        made = shared("");
      }
      observers.set(rootMargin, made);
    }
    return made;
  };
  return {
    observe(el, onView, margin) {
      const joined = shared(margin);
      callbacks.set(el, onView);
      joined.observe(el);
      return () => {
        callbacks.delete(el);
        joined.unobserve(el);
      };
    },
  };
}

// moveBefore moves a node atomically, so an iframe, video, focus, and CSS
// animation survive the move without a disconnect/connect cycle. The probe is
// marked pure so the lazy chunks that import other adapters drop it.
const HAS_MOVE_BEFORE = /* @__PURE__ */ (() => "moveBefore" in Element.prototype)();

/** The atomic-move seam over moveBefore, falling back to insertBefore. */
export const defaultMove: Move = (parent, node, before) => {
  if (HAS_MOVE_BEFORE) {
    try {
      parent.moveBefore(node, before);
      return;
    } catch {
      // A cross-document or hierarchy error falls back to insertBefore.
    }
  }
  parent.insertBefore(node, before);
};

/** The native WebSocket seam, kept injectable for deterministic transport tests. */
export function defaultWebSocket(): WebSocketAdapter {
  return {
    open(url, onOpen, onMessage, onClose) {
      const socket = new WebSocket(url);
      socket.onopen = () => onOpen((data) => socket.send(data));
      socket.onmessage = (event) => onMessage(event.data);
      socket.onclose = (event) => onClose(event.code);
      socket.onerror = () => undefined;
      return { close: () => socket.close() };
    },
  };
}

/** Visibility over document.visibilityState, a background tab pauses the streams. */
export function defaultVisibility(): VisibilityAdapter {
  return {
    hidden: () => document.visibilityState === "hidden",
    onChange(listener) {
      document.addEventListener("visibilitychange", listener);
      return () => document.removeEventListener("visibilitychange", listener);
    },
  };
}

export function defaultRouterHost(): RouterHost {
  return {
    listen(on) {
      const controller = new AbortController();
      const { signal } = controller;
      globalThis.history.scrollRestoration = "manual";
      document.addEventListener("click", on, { signal });
      document.addEventListener("submit", on, { signal });
      return () => controller.abort();
    },
    grown(on, signal) {
      const root = document.documentElement;
      let height = root.scrollHeight;
      const grew = (): void => {
        if (height !== (height = root.scrollHeight)) on();
      };
      const observer = new MutationObserver(grew);
      observer.observe(root, { childList: true, subtree: true });
      signal.addEventListener("abort", () => observer.disconnect());
      document.addEventListener("load", grew, { capture: true, signal });
    },
    state: () => globalThis.history.state as unknown,
    replace: (state, href) => globalThis.history.replaceState(state, "", href),
    jump: (href) => globalThis.location.assign(href),
  };
}
