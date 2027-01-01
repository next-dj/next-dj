// Delegated listeners stamp touched elements with a monotonic counter. A field is
// dirty relative to a response when its stamp is later than the snapshot taken at
// fetch time, so an answer for one field never wipes what the user typed elsewhere.

/** The element a field left and the one it stands on now, undefined once it is gone. */
export type Handover = readonly [from: Element, to: Element | undefined];

/** Tracks which elements the user touched, keyed against per-request snapshots. */
export interface DirtyTracker {
  /** The current counter, captured at fetch time. */
  snapshot(): number;
  /** An element is dirty when its stamp is later than the request snapshot. */
  isDirtySince(snapshot: number): (el: Element) => boolean;
  // Whether the user touched an element at all, whatever the snapshot. A toggled
  // <details> has no focus to tell it by, so its open state stays theirs for good.
  isTouched(el: Element): boolean;
  /** Move the stamps along with their fields, all at once as two fields may swap. */
  carry(moves: readonly Handover[]): void;
  /**
   * Take the fields of a form sent at a snapshot as saved, until they are touched again.
   *
   * One of -1 marks a form the server refused, whose answer may have made what the visitor
   * typed its default, so every field they touched is saved nowhere.
   */
  sent(form: Element, snapshot: number): void;
  /**
   * Whether a load would lose what the visitor put in a field, one they touched since its
   * form was sent and that holds something else than its markup gave it.
   *
   * A value a script set is none, and neither is one in a GET form, as a filter is.
   */
  unsaved: () => boolean;
  install(doc: Document): void;
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

const TOUCH_EVENTS = ["input", "change", "toggle"];

type Field = HTMLInputElement & Partial<Pick<HTMLSelectElement, "selectedOptions">>;

const read = ({ value, checked, selectedOptions }: Field): string =>
  [value, checked, Array.from(selectedOptions ?? [], (el) => el.index)].join();

/**
 * Whether a field holds something else than its markup gives it.
 *
 * The browser itself puts a copy back to that, as the markup of a select, a range or a
 * color need not name the value the field starts on.
 */
export function changed(field: Element): boolean {
  const form = document.createElement("form");
  const copy = field.cloneNode(true) as Field;
  form.append(copy);
  form.reset();
  return read(field as Field) !== read(copy);
}

export function createDirtyTracker(): DirtyTracker {
  let last = 0;
  let shown = document;
  let stamps = new WeakMap<Element, number>();
  // The snapshot each answered form was sent at.
  const sends = new WeakMap<Element, number>();
  // One controller per install, so no teardown drifts from the capture flag it set.
  let controller: AbortController | undefined;

  function install(doc: Document): void {
    // A page installs once, only the harness moves the tracker to another document.
    TEST: controller?.abort();
    TEST: shown = doc;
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
      return (el) => (stamps.get(el) ?? -1) > snapshot;
    },
    isTouched: (el) => stamps.has(el),
    carry(moves) {
      const taken = moves.map(([from, to]) => [to, stamps.get(from)] as const);
      for (const [from] of moves) stamps.delete(from);
      for (const [to, at] of taken) if (to && at) stamps.set(to, at);
    },
    sent: (form, snapshot) => void sends.set(form, snapshot),
    unsaved: () =>
      [
        ...shown.querySelectorAll<HTMLInputElement>(
          "input:not([type=hidden]),textarea,select",
        ),
      ].some((el) => {
        const { form } = el;
        const sent = sends.get(form as Element) ?? 0;
        return (
          form?.method !== "get" &&
          (stamps.get(el) ?? -1) > sent &&
          (sent < 0 || changed(el))
        );
      }),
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
