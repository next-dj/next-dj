// Delegated listeners stamp touched elements with a monotonic counter. A field is
// dirty relative to a response when its stamp is later than the snapshot taken at
// fetch time, so an answer for one field never wipes what the user typed elsewhere.

/** Tracks which elements the user touched, keyed against per-request snapshots. */
export interface DirtyTracker {
  /** The current counter, captured at fetch time. */
  snapshot(): number;
  /** An element is dirty when its stamp is later than the request snapshot. */
  isDirtySince(snapshot: number): (el: Element) => boolean;
  // A <details> open state has no focus-like "user is here" signal, so once
  // toggled its openness belongs to the user for the life of the page.
  isTouched(el: Element): boolean;
  install(doc: Document): void;
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

const TOUCH_EVENTS = ["input", "change", "toggle"];

export function createDirtyTracker(): DirtyTracker {
  let last = 0;
  let stamps = new WeakMap<Element, number>();
  // One controller per install, so no teardown drifts from the capture flag it set.
  let controller: AbortController | undefined;

  function install(doc: Document): void {
    // A page installs once, only the harness moves the tracker to another document.
    TEST: controller?.abort();
    controller = new AbortController();
    const signal = controller.signal;
    const listener = (event: Event): void => {
      const el = event.target;
      if (el instanceof Element) stamps.set(el, ++last);
    };
    // The capture phase reaches a toggle on <details>, which does not bubble.
    for (const name of TOUCH_EVENTS) {
      doc.addEventListener(name, listener, { capture: true, signal });
    }
  }

  const exposed = {
    snapshot: () => last,
    isDirtySince(snapshot) {
      return (el) => {
        const at = stamps.get(el);
        return at !== undefined && at > snapshot;
      };
    },
    isTouched: (el) => stamps.has(el),
    install,
  } satisfies Omit<DirtyTracker, "_reset"> as DirtyTracker;

  TEST: {
    exposed._reset = () => {
      // Also drop the capture-phase listeners so a reset leaves nothing bound.
      controller?.abort();
      stamps = new WeakMap();
      last = 0;
    };
  }

  return exposed;
}
