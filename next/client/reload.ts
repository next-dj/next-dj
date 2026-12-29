// The loading UI of a reload: a zone marked reload="loading" shows its skeleton, or the
// loading content of its boundaries, once the request outlives its delay, and a layer
// shows its loading template until its answer fills it. What a loading UI stands in for
// waits in a hidden box of the document and is back in place ahead of the ops of an
// answer, so the morph runs over the live nodes and none of them leaves unannounced.

import { defaultMove } from "./adapters";
import type { Kernel } from "./kernel";
import { ORDER_CAPTURE } from "./kernel";
import { fireRemoved } from "./morph";
import {
  ATTR_ADOPTED,
  ATTR_BOUNDARY,
  ATTR_BOUNDARY_KEY,
  ATTR_DELAY,
  ATTR_LAYER,
  ATTR_LOADING,
  ATTR_RELOAD,
  ATTR_RESERVE,
  ATTR_STATE,
  ATTR_ZONE,
  DEFAULT_DELAY_MS,
  LAYER,
  duration,
  holding,
  matching,
} from "./protocol";

const PENDING = `[${ATTR_STATE}=idle],[${ATTR_STATE}=loading]`;
const RESERVE_OFF = `[${ATTR_RESERVE}="off"]`;
// The loading copies kept per boundary key, the oldest dropped past this many.
const CAPTURED = 100;

export type ReloadHost = Pick<Kernel, "fallbacks" | "hook" | "busy">;

// A loading UI shown in an element, the hidden box where the nodes it stands in for wait,
// and the nodes it shows.
interface Swap {
  el: HTMLElement;
  box: Element;
  shown: Node[];
  height: string;
}

// A zone reload or an opened layer whose loading UI waits for its delay, then for the
// answer.
interface Reload {
  zone: Element;
  timer: ReturnType<typeof setTimeout>;
  swaps: Swap[];
}

interface LayerOpened {
  opener: Element | null;
  root: Element;
}

// How long a request runs before its loading UI shows.
const delayOf = (el: Element | null): number =>
  duration(el?.getAttribute(ATTR_DELAY)) ?? DEFAULT_DELAY_MS;

function changed(field: Element): boolean {
  if (field instanceof HTMLSelectElement) {
    const initial = Array.from(field.options).findIndex((o) => o.defaultSelected);
    return field.selectedIndex !== Math.max(initial, 0);
  }
  const input = field as HTMLInputElement;
  return /^(checkbox|radio)$/.test(input.type)
    ? input.checked !== input.defaultChecked
    : input.value !== input.defaultValue;
}

export function createReload(
  { fallbacks, hook, busy }: ReloadHost,
  listening: AddEventListenerOptions = {},
): void {
  const doc = document;
  const captured = new Map<string, string>();
  // By zone element, as a layer and the page under it may reload zones of one name.
  const reloads = new Map<Element, Reload>();
  const opened = new Map<Element, Reload>();

  const keyOf = (el: Element): string => el.getAttribute(ATTR_BOUNDARY_KEY) ?? el.id;

  const stash = (name: string, adopted = false): string | undefined => {
    const template = doc.querySelector<HTMLTemplateElement>(
      `template${holding(ATTR_LOADING, name)}`,
    );
    return adopted
      ? template?.content.firstElementChild?.innerHTML
      : template?.innerHTML;
  };

  const held = (el: Element): boolean =>
    el.contains(doc.activeElement) ||
    matching(el, "input,select,textarea").some(changed);

  function capture(el: Element): void {
    const key = keyOf(el);
    const live = fallbacks.get(el);
    if (captured.has(key) || (live === undefined && !el.matches(PENDING))) return;
    captured.set(key, live ?? el.innerHTML);
    for (const old of captured.keys())
      if (captured.size > CAPTURED) captured.delete(old);
  }

  // Every height is read before the first loading UI goes in, so one layout serves the
  // whole zone instead of one forced layout per boundary.
  function swap(swaps: Swap[], shows: [el: Element, html: string][]): void {
    const heights = shows.map(([el]) =>
      el.closest(RESERVE_OFF) === null ? el.getBoundingClientRect().height : undefined,
    );
    shows.forEach(([el, html], index) => {
      const target = el as HTMLElement;
      const height = target.style.minHeight;
      const reserved = heights[index];
      if (reserved !== undefined) target.style.minHeight = `${reserved}px`;
      // The nodes wait on the page they are on, so an answer still finds a form there.
      const box = doc.createElement("div");
      box.hidden = true;
      (el.closest(LAYER) ?? doc.documentElement).append(box);
      for (const node of Array.from(el.childNodes)) defaultMove(box, node, null);
      el.innerHTML = html;
      swaps.push({ el: target, box, shown: Array.from(el.childNodes), height });
    });
  }

  // Take the loading UI out and put back what it stood in for. Where the element left
  // the page or something else rewrote it meanwhile, those nodes leave for good,
  // announced while they are still part of the document. Those of a closed layer left with
  // its dialog, which announced them.
  function restore({ el, box, shown, height }: Swap): void {
    el.style.minHeight = height;
    const intact = el.isConnected && shown.every((node) => node.parentNode === el);
    if (intact) for (const node of shown) (node as ChildNode).remove();
    for (const node of Array.from(box.childNodes)) {
      if (intact) defaultMove(el, node, null);
      else if (node instanceof Element && node.isConnected) fireRemoved(node);
    }
    box.remove();
  }

  // The loading UIs the ops of an answer are about to change yield to the live nodes.
  function yieldTo(targets: readonly Element[]): void {
    for (const { swaps } of [...reloads.values(), ...opened.values()])
      for (const shown of swaps.splice(0))
        if (targets.some((target) => target.contains(shown.el))) restore(shown);
        else swaps.push(shown);
  }

  function show(name: string, { zone, swaps }: Reload): void {
    const skeleton = stash(name);
    if (skeleton !== undefined && !held(zone)) {
      swap(swaps, [[zone, skeleton]]);
      return;
    }
    const shows: [Element, string][] = [];
    for (const el of matching(zone, `[${ATTR_BOUNDARY}][${ATTR_STATE}=ready]`)) {
      const key = keyOf(el);
      const html =
        captured.get(key) ??
        fallbacks.get(el) ??
        stash(key, el.hasAttribute(ATTR_ADOPTED));
      // A boundary inside one already swapped waits with it, as it is.
      const nested = shows.some(([outer]) => outer.contains(el));
      if (html !== undefined && el.isConnected && !nested && !held(el))
        shows.push([el, html]);
    }
    swap(swaps, shows);
  }

  function end(entries: Map<Element, Reload>, el: Element): void {
    const entry = entries.get(el);
    if (entry === undefined) return;
    entries.delete(el);
    clearTimeout(entry.timer);
    entry.swaps.forEach(restore);
  }

  // A request that settled ends the loading UI of every element none holds any more.
  function finish(entries: Map<Element, Reload>): void {
    for (const el of entries.keys()) if (!busy(el)) end(entries, el);
  }

  // An answer that lands first leaves the root filled or released, so nothing shows.
  function onOpened(event: Event): void {
    const { opener, root } = (event as CustomEvent<LayerOpened>).detail;
    const name = root.getAttribute(ATTR_ZONE);
    const html =
      name &&
      doc.querySelector<HTMLTemplateElement>(`template${holding(ATTR_LAYER, name)}`)
        ?.innerHTML;
    if (!name || !html) return;
    const entry: Reload = {
      zone: root,
      timer: setTimeout(() => {
        if (busy(root) && !root.firstChild) swap(entry.swaps, [[root, html]]);
      }, delayOf(opener)),
      swaps: [],
    };
    opened.set(root, entry);
  }

  function onRequest(event: Event): void {
    const { intent } = (
      event as CustomEvent<{ intent: { zone?: string; merge?: string } }>
    ).detail;
    // An answer that adds rows keeps those on the page, so nothing stands in for them,
    // the loading UI of a reload it took the zone over from included.
    const adds = intent.merge === "append" || intent.merge === "prepend";
    for (const part of (intent.zone ?? "").split(",")) {
      const name = part.trim();
      const selector = `${holding(ATTR_ZONE, name)}[${ATTR_RELOAD}=loading]`;
      // The request marks the zones it fills busy before the event names them.
      for (const zone of matching(doc, selector)) {
        if (adds) end(reloads, zone);
        if (adds || !busy(zone) || reloads.has(zone)) continue;
        const entry: Reload = {
          zone,
          timer: setTimeout(() => show(name, entry), delayOf(zone)),
          swaps: [],
        };
        reloads.set(zone, entry);
      }
    }
  }

  // The harness tears the chunk down between cases, a page keeps its timers.
  TEST: listening.signal?.addEventListener("abort", () => {
    for (const entry of [...reloads.values(), ...opened.values()])
      clearTimeout(entry.timer);
  });
  doc.addEventListener("partial:layer-opened", onOpened, listening);
  doc.addEventListener("partial:before-request", onRequest, listening);
  hook("before", ORDER_CAPTURE, ({ boundaries }) => boundaries.forEach(capture));
  hook("ops", 0, yieldTo);
  doc.addEventListener(
    "partial:settled",
    () => {
      finish(reloads);
      // The layer holds its root busy a moment longer than its request does.
      setTimeout(finish, 0, opened);
    },
    listening,
  );
}
