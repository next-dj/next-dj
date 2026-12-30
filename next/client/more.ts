// The `{% more %}` pager: the address bar follows the loaded page, and pruning drops old
// batches off the top while the "less" link learns where to page back to.

import type { Kernel } from "./kernel";
import { fireRemoved } from "./morph";
import {
  ATTR_BACK,
  ATTR_BACKS,
  ATTR_BATCH,
  ATTR_PARAM,
  ATTR_PRUNE,
  ATTR_TARGET,
  ATTR_URL,
  LESS_SUFFIX,
  MORE_SUFFIX,
  RESTORE_PARAM,
  absolute,
  asUrl,
  pageOf,
  screenKey,
} from "./protocol";
import type { PageUrl } from "./protocol";

export type MoreHost = Pick<Kernel, "partial" | "serve" | "amend">;

// The page token a batch of rows came with, null for the first page.
type Token = string | null | undefined;

export function createMore({ partial, serve, amend }: MoreHost): void {
  // The latest load of each link target still in flight, so the link its answer mounts
  // stamps no row ahead of the batch.
  const loading = new Map<string, object>();
  // The page token each batch of rows came with, read back when pruning moves the
  // "less" link to the oldest batch still on screen.
  const backs = new Map<Token, Token>();
  let batch = 0;

  // The list and its links sit on one page, so one of another page is never theirs.
  const zoneOf = (name: string, page: Element): Element | null =>
    partial.layers.resolveZone(name, page, true);

  // Mark the rows each token brought, spread evenly when one answer carries several.
  function stamp(zone: Element, tokens: Token[]): void {
    const rows = Array.from(zone.children).filter(
      (row) => !row.hasAttribute(ATTR_BATCH),
    );
    let at = -1;
    rows.forEach((row, i) => {
      const index = Math.floor((i * tokens.length) / rows.length);
      if (index !== at) {
        at = index;
        backs.set(`${++batch}`, tokens[index]);
      }
      row.setAttribute(ATTR_BATCH, `${batch}`);
    });
  }

  // Drop whole batches off the top past the limit, keeping the scroll where it was. The
  // link to them reads as the pressed one did, whose address stands on the same page.
  function prune(
    zone: Element,
    list: string,
    param: string,
    limit: number,
    pressed: PageUrl,
  ): void {
    const rows = Array.from(zone.children);
    const stamps = rows.map((row) => row.getAttribute(ATTR_BATCH));
    let cut = 0;
    for (let i = 1; i < rows.length && rows.length - cut > limit; i++)
      if (stamps[i] !== stamps[i - 1]) cut = i;
    if (cut === 0) return;
    const bottom = zone.getBoundingClientRect().bottom;
    for (const row of rows.slice(0, cut)) {
      fireRemoved(row);
      row.remove();
    }
    // The batches of the pruned rows can no longer be paged back to.
    for (const gone of new Set(stamps.slice(0, cut))) backs.delete(gone);
    scrollBy(0, zone.getBoundingClientRect().bottom - bottom);
    const back = backs.get(stamps[cut]);
    const less = zoneOf(
      `${list}${LESS_SUFFIX}`,
      pageOf(zone),
    )?.querySelector<HTMLAnchorElement>("a[href]");
    if (!less || !back) return;
    const href = asUrl(String(less.getAttribute("href")), pressed);
    if (href === undefined) return;
    href.searchParams.set(param, back);
    href.searchParams.delete(RESTORE_PARAM);
    less.href = href.href;
    if (less.hidden) {
      less.hidden = false;
      (less.parentNode as Element).replaceWith(less);
    }
  }

  // The list a link pages and the zone holding the link, as its target names them.
  const listOf = (target: string): string => target.replace(/,.*/, "");
  const pages = (target: string, suffix: string): boolean =>
    target === `${listOf(target)},${listOf(target)}${suffix}`;

  serve("page", async (link, request, send) => {
    const target = request.zone;
    const list = listOf(target);
    const less = pages(target, LESS_SUFFIX);
    const param = link.getAttribute(ATTR_PARAM) ?? "page";
    const token = new URL(request.url).searchParams.get(param);
    if ((!less && !pages(target, MORE_SUFFIX)) || typeof token !== "string")
      return send();
    // Read before the send, as the answer may morph this link into the next one.
    const back = link.getAttribute(ATTR_BACK);
    const mode = link.getAttribute(ATTR_URL);
    const limit = Number(link.getAttribute(ATTR_PRUNE));
    const page = pageOf(link);
    const run = {};
    const key = screenKey(link, target);
    loading.set(key, run);
    const outcome = await send();
    if (loading.get(key) === run) loading.delete(key);
    const zone = zoneOf(list, page);
    if (outcome.status !== "ok" || zone === null) return outcome;
    if (less) {
      const top = zone.querySelector(`:scope>[${ATTR_BATCH}]`);
      if (top) backs.set(top.getAttribute(ATTR_BATCH), token);
      stamp(zone, [null]);
      return outcome;
    }
    stamp(zone, [back]);
    if (mode !== null) {
      const url = new URL(location.href);
      url.searchParams.set(param, token);
      // The value names the pager, so the server reads back that pager alone.
      url.searchParams.set(RESTORE_PARAM, param);
      const href = absolute(url);
      // A layer over the list holds the address bar, which says nothing of the list then.
      // One in a layer adds no entry, as Back closes the layer.
      if (partial.layers.rewrite(zone, href))
        amend(href, mode === "push" && page === document.body ? mode : "replace");
    }
    if (limit > 0) prune(zone, list, param, limit, request.url);
    return outcome;
  });

  partial.onMount(`a[${ATTR_URL}],a[${ATTR_PRUNE}]`, (link) => {
    const target = link.getAttribute(ATTR_TARGET) ?? "";
    const zone = zoneOf(listOf(target), pageOf(link));
    if (!zone || !pages(target, MORE_SUFFIX) || loading.has(screenKey(link, target)))
      return;
    stamp(zone, [null, ...(link.getAttribute(ATTR_BACKS)?.split(" ") ?? [])]);
  });
}
