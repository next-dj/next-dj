// The history of the router: slot snapshots for Back, scroll positions per entry, and
// the paths a page refused to answer as an envelope.

import type { MorphPatch, Target } from "./apply";
import type { HeadPatch } from "./head";
import type { Layout } from "./layout";
import { between } from "./morph";
import type { Bounds } from "./morph";
import type { Listed } from "./pages";
import {
  ATTR_BOUNDARY,
  ATTR_BUSY,
  ATTR_KEEP,
  ATTR_RELOAD,
  ATTR_SCROLL_REGION,
  ATTR_SNAPSHOT,
  ATTR_STATE,
  ATTR_TOKEN,
  LOADING,
  bare,
  blank,
  matching,
  nameOf,
  zonesIn,
} from "./protocol";
import type { Moment, Rest } from "./protocol";
import type { HistoryHost, Turn } from "./router";
import { createSwap, persist, retire, sheets, slice } from "./swap";

/** What the router keeps of the pages a visitor left and how it lands the next one. */
export interface History {
  /** Save the scroll of the page left and snapshot its slot when target is given. */
  leave(target?: Target): void;
  /**
   * Put back the snapshot of the page a Back goes to and tell whether it is fresh.
   *
   * It lands at once or once nothing holds it, and not at all where the visitor has gone
   * elsewhere by then, which landed is told of.
   */
  pop(keep: boolean, landed: (fresh: boolean) => void): boolean | undefined;
  /** Save the scroll ahead of a jump to a fragment, as a browser may scroll first. */
  jump(): void;
  /** Move the scroll from the entry left to the one the page on screen is at now. */
  hop(from: string, fresh?: boolean): void;
  /**
   * Restore the saved scroll of the entry, false while the page is still too short.
   *
   * One left without a saved scroll opens at its fragment or the top, as a new page
   * does, and a document the browser has just loaded stays where it is.
   */
  place(loaded?: boolean): boolean;
  /** Scroll to a fragment or the top, false while the fragment is not on the page. */
  top(hash: string): boolean;
  /** Scroll to a fragment once it is on the page, answering whether it is. */
  reveal(hash: string): boolean;
  flush(): void;
  swap(
    record: Record<string, unknown>,
    op: MorphPatch,
    bounds: Bounds,
    kind: string,
  ): Turn;
  extract(html: string, href: string): Record<string, unknown>;
  /** Whether a path answered no envelope, so the router leaves it to the browser. */
  foreign(path: string): boolean;
  remember(path: string): void;
  /** Whether a path is a shared page a navigation fetches as a plain document. */
  plain(path: string): boolean;
  share(path: string): void;
  focus(nodes: readonly Element[]): boolean;
  announce(text: string): void;
}

type Field = HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;

// The slot a visit left, enough to put the page back on Back without a request.
interface Snapshot {
  chain: Layout[];
  target: Target;
  content: HTMLTemplateElement;
  // The resting state of each busy copy in document order, put on a fresh restore only.
  rests: (Rest | undefined)[];
  head: HeadPatch;
  sheets: string[];
  context: Record<string, unknown>;
  at: number;
  // The last moment of the page, and when the answer each of its zones shows was asked for.
  moment: Moment;
  shows: (Moment | undefined)[];
}

// The scroll offsets of one entry, the window first and each scroll region after it.
type Row = [key: string, offsets: number[]];

const SCROLL = "nx:scroll";
const FOREIGN = "nx:foreign";
const FIELDS = "input:not([type=file]),textarea,select";
const TOGGLES = /^(checkbox|radio)$/;

const BUSY = `[${ATTR_BUSY}]`;
const KEPT = `[${ATTR_KEEP}]`;
const STYLED = "[style]";
const RELOADING = `[${ATTR_RELOAD}=loading][${ATTR_BUSY}]`;
const REVIVED = `[${ATTR_BOUNDARY}][${ATTR_TOKEN}][${ATTR_SNAPSHOT}=off][${ATTR_STATE}=ready]`;

type Styled = Element & Partial<ElementCSSInlineStyle>;

const isPath = (item: unknown): item is string => typeof item === "string";

const isRow = (item: unknown): item is Row =>
  Array.isArray(item) &&
  isPath(item[0]) &&
  Array.isArray(item[1]) &&
  item[1].every((offset) => typeof offset === "number");

// The list a session key holds, without the entries of another shape, and empty
// while the store cannot be read.
function stored<T>(key: string, is: (item: unknown) => item is T): T[] {
  try {
    return (JSON.parse(sessionStorage.getItem(key) ?? "[]") as unknown[]).filter(is);
  } catch {
    // What is no list at all has no filter either.
    return [];
  }
}

function keep(key: string, list: unknown[]): void {
  try {
    sessionStorage.setItem(key, JSON.stringify(list));
  } catch {
    // A full or blocked storage only costs the next page this list.
  }
}

// Each element of the copy matching the selector, paired with its live original.
function pairs<T extends Element>(
  bounds: Bounds,
  content: HTMLTemplateElement,
  selector: string,
): [live: T, copy: T][] {
  const copies = content.content.querySelectorAll<T>(selector);
  return between(bounds)
    .flatMap((node) => matching(node, selector) as T[])
    .map((live, index) => [live, copies.item(index)]);
}

// A stream boundary, a zone reload still loading and a filter whose address is in the bar
// already wait for an answer the visit ends.
function unfilled(host: HistoryHost, bounds: Bounds): boolean {
  return between(bounds).some(
    (node) =>
      zonesIn(node).some((zone) => host.order().taken(zone, "ask")) ||
      matching(node, RELOADING).length > 0 ||
      matching(node, LOADING).some(
        (el) => (host.rested(el)?.[0] ?? "loading") === "loading",
      ),
  );
}

// A clone parses a style past the CSP and keeps no selection, so the copy takes the
// applied style, read before the clone Blink may share it with, and the typed value.
function freeze(bounds: Bounds): HTMLTemplateElement {
  const applied = between(bounds)
    .flatMap((node) => matching(node, STYLED) as Styled[])
    .map((live) => live.style?.cssText);
  const content = slice(bounds);
  content.content.querySelectorAll<HTMLElement>(STYLED).forEach((copy, index) => {
    const css = applied[index];
    if (css !== undefined) copy.style.cssText = css;
  });
  for (const [live, copy] of pairs<Field>(bounds, content, FIELDS)) {
    if (live instanceof HTMLSelectElement)
      [...live.options].forEach((option, at) =>
        (copy as HTMLSelectElement).options
          .item(at)
          ?.toggleAttribute("selected", option.selected),
      );
    else if (live instanceof HTMLTextAreaElement) copy.textContent = live.value;
    else if (TOGGLES.test(live.type)) copy.toggleAttribute("checked", live.checked);
    // A clone carries the live value of its field, and a typed password stays out.
    else if (live.type === "password") copy.value = "";
    else copy.setAttribute("value", live.value);
  }
  return content;
}

export function createHistory(
  host: HistoryHost,
  listening: AddEventListenerOptions = {},
): History {
  const { pages, partial } = host;
  const doc = document;
  const snapshots = new Map<string, Snapshot>();
  const plain = new Set<string>();
  const bound = (): number => host.settings().snapshots ?? 10;
  const foreign = new Set(stored(FOREIGN, isPath));
  const write = (): void => keep(FOREIGN, [...foreign]);

  const regions = (): Element[] => [...doc.querySelectorAll(`[${ATTR_SCROLL_REGION}]`)];
  // Read once, as only this page writes the scroll rows of its tab while it lives.
  let rows = stored(SCROLL, isRow);
  // The entry whose scroll a press on a fragment link has saved.
  let jumped: string | undefined;
  const save = (key = pages.base().key): void => {
    rows = [
      ...rows.filter((row) => row[0] !== key),
      [key, [scrollY, ...regions().map((el) => el.scrollTop)]],
    ];
    rows.splice(0, rows.length - bound());
    keep(SCROLL, rows);
  };
  // The element a fragment names, written or percent-decoded, as a browser finds it.
  const named = (hash: string): HTMLElement | null => {
    const id = hash.slice(1);
    let decoded = id;
    try {
      decoded = decodeURIComponent(id);
    } catch {
      // A malformed escape names the element as written.
    }
    return doc.getElementById(id) ?? doc.getElementById(decoded);
  };
  const reveal = (hash: string): boolean => {
    const target = named(hash);
    target?.scrollIntoView();
    return target !== null;
  };
  const top = (hash: string): boolean => {
    if (reveal(hash)) return true;
    scrollTo(0, 0);
    return !hash;
  };
  const hashOf = (): string => new URL(pages.base().url).hash;
  const place = (loaded?: boolean): boolean => {
    const { key } = pages.base();
    const saved = rows.find((row) => row[0] === key)?.[1];
    if (!saved) return loaded ?? top(hashOf());
    const [y = 0, ...offsets] = saved;
    regions().forEach((el, index) => (el.scrollTop = offsets[index] ?? el.scrollTop));
    scrollTo(0, y);
    return scrollY >= y;
  };

  // What a snapshot shows, a page at one address. Two entries of it, a fragment or a
  // closed layer apart, share the snapshot, and one from before a filter has its own.
  const shown = ({ page, url }: Listed): string => page + bare(url);
  const store = (target: Target, bounds: Bounds): void => {
    const page = shown(pages.base());
    snapshots.delete(page);
    const context = Object.entries(host.context()).filter(
      ([name]) => !name.startsWith("$"),
    );
    const content = freeze(bounds);
    snapshots.set(page, {
      chain: host.chain(),
      target,
      content,
      rests: pairs(bounds, content, BUSY).map(([live]) => host.rested(live)),
      head: pages.tags(),
      sheets: sheets(),
      context: Object.fromEntries(context),
      at: unfilled(host, bounds) ? 0 : Date.now(),
      moment: host.now(),
      shows: zonesIn(...between(bounds)).map((el) => host.order().shows(el)),
    });
    for (const old of snapshots.keys())
      if (snapshots.size > bound()) snapshots.delete(old);
  };

  // Close the zones around a restored slot to what the page left has on its way, and name
  // the ones it has written since or was about to.
  const strays = (bounds: Bounds, since: Moment): string[] => {
    const inside = zonesIn(...between(bounds));
    const outside = zonesIn(doc.body).filter((el) => !inside.includes(el));
    const { close, written } = host.order();
    const ended = close(outside);
    return outside
      .filter((el) => ended.includes(el) || written(el) > since)
      .map(nameOf);
  };

  // The boundaries a fresh restore fetches again, read once it lands behind any apply.
  const revived = (bounds: Bounds): Element[] =>
    between(bounds).flatMap((node) => matching(node, REVIVED));

  addEventListener("pagehide", () => save(pages.key()), listening);
  addEventListener(
    "pageshow",
    (event) => {
      if (!event.persisted) return;
      snapshots.clear();
      // The pages shown while this one sat in the back-forward cache wrote rows too.
      rows = stored(SCROLL, isRow);
    },
    listening,
  );

  return {
    ...createSwap(host, listening),
    flush() {
      snapshots.clear();
      foreign.clear();
      write();
    },
    foreign: (path) => foreign.has(path),
    remember(path) {
      foreign.delete(path);
      foreign.add(path);
      for (const old of foreign) if (foreign.size > 50) foreign.delete(old);
      write();
    },
    plain: (path) => plain.has(path),
    share: (path) => void plain.add(path),
    leave(target) {
      save();
      const bounds = target && host.region(target);
      if (target && bounds) store(target, bounds);
    },
    jump() {
      // One in a layer adds an entry of that layer, which moves no scroll of the page.
      if (pages.over()) return;
      save();
      jumped = pages.base().key;
    },
    hop(from, fresh) {
      if (from === pages.base().key) return;
      if (!fresh || from !== jumped) save(from);
      // A later step may leave the entry again, and from another place.
      jumped = undefined;
      // One that was never left and names no place stays where it is, as a script that
      // wrote it owns what it shows.
      place(!hashOf() || undefined);
    },
    pop(keep, landed) {
      save();
      const coming = pages.base(true);
      const saved = snapshots.get(shown(coming));
      const bounds = saved && host.region(saved.target);
      if (!saved || !bounds) return undefined;
      const { chain, target, content, rests, head } = saved;
      const { sheets: kept, context, at, moment, shows } = saved;
      const fresh = Date.now() - at < (host.settings().prefetch_ttl ?? 30) * 1000;
      if (keep) store(target, bounds);
      const depth = (list: Layout[]): number =>
        list.findIndex((layout) => layout[0] === target.slot) + 1;
      const [before, placePersisted] = persist(bounds, host.move);
      // A stale copy stays busy, so it fetches nothing the fresh render replaces.
      const nodes = content.content.cloneNode(true) as DocumentFragment;
      // One in a kept node gets no fresh render, so no answer would take its mark off.
      nodes.querySelectorAll(BUSY).forEach((copy, index) => {
        const resting = rests[index];
        if (resting && (fresh || copy.closest(KEPT))) host.rest(copy, resting);
      });
      partial.apply(
        {
          version: "",
          ops: [
            { op: "context", data: blank({ ...context }, host.context()) },
            // Nodes, as markup would parse a style a script set as one a CSP refuses.
            { op: "morph", target, content: nodes },
          ],
        },
        {
          before,
          land() {
            pages.land("pop");
            pages.head(head, doc.body);
            // A stale restore declares no inner layout, so the fresh render redraws the
            // slot.
            const current = host.chain();
            const inner = fresh ? chain.slice(depth(chain)) : [];
            host.chain(current.slice(0, depth(current)).concat(inner));
            landed(fresh);
          },
          page: doc.body,
          styled: true,
          // A stale copy owes nothing, as the fresh render on its way brings it all.
          place: host.order().place({
            kind: "page",
            at: fresh ? moment : host.now(),
            live: () => pages.base().coming === coming,
            // By the copies themselves, as a kept node on the page may hold other zones.
            shows: fresh
              ? new Map(zonesIn(nodes).map((el, index) => [el, shows[index]]))
              : undefined,
          }),
          // Read before the persisted nodes return, as those never left the page.
          done: ({ ok, stale }) => {
            // The visitor has gone elsewhere while something held it.
            if (stale) return;
            const again = fresh && ok ? revived(bounds) : [];
            placePersisted();
            const fetch = host.served("fetch");
            for (const el of again) if (el.isConnected) void fetch?.(el);
            const zones = strays(bounds, moment).join();
            if (fresh && ok && zones) partial.refresh(zones);
            // Not as the apply is asked for, which a listener or a stylesheet may hold.
            retire(kept);
            place();
          },
        },
      );
      return fresh;
    },
    place,
    reveal,
    top,
  };
}
