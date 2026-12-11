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
  duration,
  matching,
} from "./protocol";
import type { Settled } from "./wire";

const PENDING = `[${ATTR_STATE}=idle],[${ATTR_STATE}=loading]`;
const RESERVE_OFF = `[${ATTR_RESERVE}="off"]`;
// The loading copies kept per boundary key, the oldest dropped past this many.
const CAPTURED = 100;

export type ReloadHost = Pick<Kernel, "partial" | "fallbacks" | "hook" | "busy">;

// A loading UI shown in an element, the nodes it stands in for and the ones it shows.
interface Swap {
  el: HTMLElement;
  kept: Node[];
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
  { partial, fallbacks, hook, busy }: ReloadHost,
  listening: AddEventListenerOptions = {},
): void {
  const doc = document;
  const captured = new Map<string, string>();
  const reloads = new Map<string, Reload>();
  const named = new Set<string | null>();
  const opened = new Map<string, Reload>();
  // Where the nodes a loading UI stands in for wait, still part of the document.
  const box = doc.createElement("div");
  box.hidden = true;

  const keyOf = (el: Element): string => el.getAttribute(ATTR_BOUNDARY_KEY) ?? el.id;

  const stash = (name: string, adopted = false): string | undefined => {
    const template = doc.querySelector<HTMLTemplateElement>(
      `template[${ATTR_LOADING}="${CSS.escape(name)}"]`,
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
      const kept = Array.from(el.childNodes);
      const reserved = heights[index];
      if (reserved !== undefined) target.style.minHeight = `${reserved}px`;
      // A re-insert would detach and reload what another loading UI parked there.
      if (!box.isConnected) doc.documentElement.append(box);
      for (const node of kept) defaultMove(box, node, null);
      el.innerHTML = html;
      swaps.push({ el: target, kept, shown: Array.from(el.childNodes), height });
    });
  }

  // Take the loading UI out and put back what it stood in for. Where the element left
  // the page or something else rewrote it meanwhile, those nodes leave for good,
  // announced while they are still part of the document.
  function restore({ el, kept, shown, height }: Swap): void {
    el.style.minHeight = height;
    const intact = el.isConnected && shown.every((node) => node.parentNode === el);
    if (intact) for (const node of shown) (node as ChildNode).remove();
    for (const node of kept) {
      if (intact) defaultMove(el, node, null);
      else {
        if (node instanceof Element) fireRemoved(node);
        (node as ChildNode).remove();
      }
    }
    if (!box.firstChild) box.remove();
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

  // A request that settled ends the loading UI, unless the entry waits for a zone
  // that another request still holds.
  function finish(entries: Map<string, Reload>, name: string, wait: boolean): void {
    const entry = entries.get(name);
    if (entry === undefined || (wait && busy(entry.zone))) return;
    entries.delete(name);
    clearTimeout(entry.timer);
    entry.swaps.forEach(restore);
  }

  // An answer that lands first leaves the root filled or released, so nothing shows.
  function onOpened(event: Event): void {
    const { opener, root } = (event as CustomEvent<LayerOpened>).detail;
    const name = root.getAttribute(ATTR_ZONE);
    const html =
      name &&
      doc.querySelector<HTMLTemplateElement>(
        `template[${ATTR_LAYER}="${CSS.escape(name)}"]`,
      )?.innerHTML;
    if (!name || !html) return;
    const entry: Reload = {
      zone: root,
      timer: setTimeout(
        () => {
          if (busy(root) && !root.firstChild) swap(entry.swaps, [[root, html]]);
        },
        duration(opener?.getAttribute(ATTR_DELAY)) ?? 150,
      ),
      swaps: [],
    };
    opened.set(name, entry);
  }

  function onRequest(event: Event): void {
    const { intent } = (event as CustomEvent<{ intent: { zone?: string } }>).detail;
    for (const part of (intent.zone ?? "").split(",")) {
      const name = part.trim();
      if (!named.has(name) || reloads.has(name)) continue;
      const zone = partial.layers.resolveZone(name, doc);
      if (zone?.getAttribute(ATTR_RELOAD) !== "loading") continue;
      const delay = duration(zone.getAttribute(ATTR_DELAY)) ?? 150;
      const entry: Reload = {
        zone,
        timer: setTimeout(() => show(name, entry), delay),
        swaps: [],
      };
      reloads.set(name, entry);
    }
  }

  partial.onMount(`[${ATTR_ZONE}][${ATTR_RELOAD}=loading]`, (zone) =>
    named.add(zone.getAttribute(ATTR_ZONE)),
  );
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
    (event) => {
      for (const name of (event as CustomEvent<Settled>).detail.zones) {
        finish(reloads, name, true);
        finish(opened, name, false);
      }
    },
    listening,
  );
}
