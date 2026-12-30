// The state several modules of the runtime share, the clock of the moments and the busy
// marks. One copy serves the page, in next.min.js alone, so a chunk reads it through the
// kernel or its deps.

import { ATTR_BUSY, ATTR_ERROR, ATTR_PENDING, ATTR_STATE, put } from "./protocol";
import type { Moment, Rest } from "./protocol";

let tick = 0;
/** The next moment of the clock that orders requests, answers and refreshes. */
export const step = (): Moment => ++tick as Moment;
export const now = (): Moment => tick as Moment;

type Hold = [count: number, state: string | null, error: string | null];

const holds = new WeakMap<Element, Hold>();

export const isBusy = (el: Element): boolean => holds.has(el);

/** The resting state of a busy element, none while no request holds it. */
export function rested(el: Element): Rest | undefined {
  const held = holds.get(el);
  return held && [held[1], held[2]];
}

/**
 * Take the state a new render gave a busy element as the one its request goes back to.
 *
 * The state the request itself wrote is no render, so an op past the attributes keeps it.
 */
export function rebase(el: Element): void {
  const held = holds.get(el);
  const state = el.getAttribute(ATTR_STATE);
  if (held && state !== "loading")
    [held[1], held[2]] = [state, el.getAttribute(ATTR_ERROR)];
}

export function markBusy(
  elements: readonly (Element | null)[],
  quiet?: boolean,
): (fault?: string | null) => void {
  const marked = elements.flatMap((el): [Element, Hold][] => {
    if (el === null) return [];
    let held = holds.get(el);
    if (held === undefined) {
      held = [0, el.getAttribute(ATTR_STATE), el.getAttribute(ATTR_ERROR)];
      holds.set(el, held);
      // A render may have put a held element back to rest ahead of this request.
    } else rebase(el);
    el.removeAttribute(ATTR_ERROR);
    if (held[1] !== null && held[1] !== "ready") el.setAttribute(ATTR_STATE, "loading");
    held[0] += 1;
    el.setAttribute(ATTR_BUSY, "");
    if (!quiet) el.setAttribute("aria-busy", "true");
    return [[el, held]];
  });
  return (fault) => {
    for (const [el, held] of marked.splice(0)) {
      if ((held[0] -= 1) > 0) continue;
      holds.delete(el);
      el.removeAttribute(ATTR_BUSY);
      // A form whose submit is still pending stays busy to assistive technology.
      if (!el.hasAttribute(ATTR_PENDING)) el.removeAttribute("aria-busy");
      // A render has put a boundary that waits to be asked for in this element meanwhile.
      if (el.getAttribute(ATTR_STATE) === "idle") continue;
      if (fault === undefined) put(el, held[1], held[2]);
      else {
        const kind = el.getAttribute(ATTR_ERROR) ?? fault;
        put(el, kind === null ? "ready" : "error", kind);
      }
    }
  };
}
