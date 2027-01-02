// The pages on screen, the body and the dialog of each layer over it. Each one owns its
// address, its place in the history and its head. The address bar shows the topmost one
// that has an entry, or the page a Back loads while the one it left is on screen.

import { readHead, writeHead } from "./head";
import type { Head, HeadKey, HeadPatch } from "./head";
import type { Layers } from "./layers";
import {
  ATTR_ZONE,
  ORIGIN_FIELD,
  absolute,
  asUrl,
  bare,
  entry,
  entryOf,
  holding,
  matching,
  onOrigin,
  pageKey,
  pageOf,
  uid,
} from "./protocol";
import type { Entry, Fire, PageUrl, PartialError } from "./protocol";

export type NavigationAction = "push" | "replace" | "pop" | "none";

/** The address and the title of a page, as Next.navigation.current() returns them. */
export interface NavigationState {
  url: string;
  path: string;
  title: string;
}

/** The next:navigated detail. A change of the title alone has the action none. */
export interface NavigatedDetail extends NavigationState {
  action: NavigationAction;
}

/** The next:address detail, the page that moved in place and the address it has now. */
export interface AddressDetail {
  page: Element;
  url: string;
  path: string;
}

/** The address bar and the entries behind it, one port over the browser History. */
export interface HistoryAdapter {
  /** The address of the current entry, a relative one read against the document. */
  url(): string;
  /** The state of the current entry. */
  state(): unknown;
  push(state: unknown, url: string): void;
  replace(state: unknown, url: string): void;
  /** Call back after each move the runtime did not make, returning the teardown. */
  listen(on: () => void): () => void;
}

/** A page and the history entry it was shown under last. */
export interface Page {
  // The element of a layer. The base page names none, as a swap may replace the body.
  el?: Element | undefined;
  // Absent for a layer with no address, which answers with the page under it.
  url?: PageUrl | undefined;
  // What its entries share, and the key of the one it is on, none outside the history. A
  // script may copy both to an entry of another address, so neither tells what it shows.
  page?: string | undefined;
  key?: string | undefined;
  // The paths of what the page shows now, the one it landed or moved to and those its
  // script has given it since.
  paths: Set<string>;
  // The path its entry holds, the one before where the page has moved under a layer.
  held?: string | undefined;
  // The names a layer has at its entries, each one a step it fetches again.
  steps?: Set<string> | undefined;
  // What a Back loads in place of this page, whose entry the bar shows ahead of it.
  coming?: Listed | undefined;
  // The key of the entry under the layers a page landed beneath, past which its own one
  // is still to be written.
  due?: string | undefined;
  // Set while the body of a layer is on its way, which no page view counts yet.
  opening?: boolean;
  head: HeadPatch;
}

/** A page with an entry in the history. */
export interface Listed extends Page {
  url: PageUrl;
  page: string;
  key: string;
}

/** The place a page is landed at, by a new entry or the one a Back is on already. */
export type Landing = "push" | "replace" | "pop";

export interface Pages {
  /** Listen to the history, returning the teardown. */
  install(): () => void;
  configure(options: { history?: HistoryAdapter }): void;
  /** The page a page view counts, the top one in the history, or the one of an element. */
  current(el?: Element): NavigationState;
  /** The address of the page an element is on, of the top one without it. */
  urlFor(el?: Element): PageUrl;
  /** The path and query of that address. */
  pathFor(el?: Element): string;
  /** The path and query of the page under the layer of an element, if it is in one. */
  hostPathFor(el: Element): string | undefined;
  /** Whether the page an element is on has an address of its own, as most layers do. */
  addressed(el: Element): boolean;
  /**
   * Resolve an address on the page an element is on, the top one without an element.
   *
   * It is the href of the element unless another one is given, and an empty one names the
   * page. One that a caller or the server spelled never leaves the origin by a leading
   * `//`, which the browser reads as a host in markup.
   */
  link(el: Element | undefined, raw?: string, spelled?: boolean): PageUrl | undefined;
  /** The body, or the dialog of the top layer, shown at exactly this address. */
  showing(url: string): Element | undefined;
  /**
   * Watch the page an element is on now, answering its body or dialog once it is gone.
   *
   * That of a layer goes as the layer closes or another step takes its place, the same one
   * fetched anew included. The base page stays, as it keeps its layout between visits.
   */
  gone(el?: Element): () => Element | undefined;
  /**
   * Find a selector on one page first, then top layer down, or on that page alone.
   *
   * The dialog of a page that is gone is passed over, as it shows another one by now.
   */
  find(
    selector: string,
    page?: Element,
    alone?: boolean,
    gone?: Element,
  ): Element | null;
  /** Find a zone in the order of find. */
  zone(name: string, page?: Element, alone?: boolean, gone?: Element): Element | null;
  /** Add the page of a layer, under an entry of its own unless it takes none. */
  open(el: Element, url?: PageUrl, unlisted?: boolean): void;
  /** Count the page of a layer as seen, its body or the step a Back loads in place. */
  opened(el: Element): void;
  /** Take the page of a layer away and give the bar back to the page under it. */
  close(el: Element): void;
  /**
   * Move the address of the page an element is on, the top one without an element.
   *
   * The bar follows only while it shows that page, and the entry of a page under a
   * layer once the layer is gone. A push in a layer is a step of it, which Back fetches
   * again. A quiet move is no page view and adds no step to a layer.
   */
  move(
    el: Element | undefined,
    href: PageUrl,
    action: "push" | "replace",
    quiet?: boolean,
  ): void;
  /** Put a new page in place of the base one. */
  land(how: Landing, href?: PageUrl): void;
  /** The base page on screen, or with next the one a Back is loading in its place. */
  base(next?: boolean): Listed;
  /** Name the entry the document was loaded on and answer whether it had a name. */
  name(): boolean;
  /**
   * The key of the base page without a look at the history.
   *
   * While a page hides, WebKit shows the state of the entry it goes to already.
   */
  key(): string;
  /** Whether the bar shows a layer. */
  over(): boolean;
  /** The head tags of the base page, which a layer over it may hide. */
  tags(): HeadPatch;
  /**
   * Set head tags of a page, hidden while a layer over it sets its own.
   *
   * Without an element it is the page on top of the others, a layer without an address
   * included. Tags that come with a move go to the page that moves.
   */
  head(patch: HeadPatch, el?: Element, moves?: boolean): void;
  /** Gather the moves until the returned end, which announces them as one. */
  begin(): () => void;
}

export interface PagesDeps {
  fire: Fire;
  document?: Document;
  history: HistoryAdapter;
  /** Close the layer of a dialog that Back has left. */
  dismiss: Layers["dismiss"];
  /** Fill a layer with the step at an address, without one end the fill on its way. */
  step: Layers["step"];
  /** Bring the page of the entry a Back or Forward went to, its base(true). */
  pop: () => void;
  /** Move between entries of the page on screen, to one the browser added if fresh. */
  hop: (from: string, fresh?: boolean) => void;
  /** Load the document under the bar. */
  reload: () => void;
}

/** Build the owner of every address, which alone reads and writes the history. */
export function createPages(deps: PagesDeps): Pages {
  const doc = deps.document ?? document;
  const { fire } = deps;
  let { history } = deps;
  let stop = (): void => undefined;
  // The address of the entry after the last move the runtime knows of, and the key of the
  // last one it knows by name, none where it names no entry.
  let seen: PageUrl;
  let named: string | undefined;

  const where = (): PageUrl => absolute(new URL(history.url(), doc.URL));
  const path = (url: string): string => pageKey(url, doc);
  const fresh = (url: PageUrl) => {
    const key = uid();
    const held = path(url);
    return { url, page: key, key, paths: new Set([held]), held };
  };
  const entered = () => {
    const state = entryOf(history.state());
    seen = where();
    named = state?.key;
    return { ...fresh(seen), ...state };
  };

  // The base page first and each layer over it in the order they opened.
  const stack: [Listed, ...Page[]] = [{ ...entered(), head: {} }];
  // The page whose entry the bar shows.
  let at: Listed = stack[0];
  // Whether the document shows another page or address than it was loaded with, by a write
  // of the runtime or by a page that Back brings, which writes none. Until then an entry
  // without a name, one a script wrote, changes nothing on screen. From then on it is a
  // fragment of a page on screen where it has the path and query of that page, and loads
  // its document where it has another one.
  let changed = false;
  // The path last announced, and the open commit.
  let known = path(at.url);
  let depth = 0;
  let title = "";
  let how: NavigationAction | undefined;

  const topDown = (pages: Page[] = stack): Page[] => [...pages].reverse();
  // The place of the page a dialog holds, and the one of the page any element is on.
  const placeOf = (el?: Element): number => stack.findIndex((one) => one.el === el);
  const indexOf = (el: Element): number => Math.max(placeOf(pageOf(el)), 0);
  type Addressed = Page & { url: PageUrl };
  // The top page is the topmost one with an address, which answers for a layer without.
  const top = (count?: number): Addressed =>
    topDown(stack.slice(0, count)).find(({ url }) => url) as Addressed;
  const of = (el?: Element): Addressed => {
    heed();
    return top(el && indexOf(el) + 1);
  };
  // The page a page view counts, the topmost one in the history, a layer once its body
  // has come.
  const view = (): Listed =>
    topDown().find((page) => page.key && !page.opening) as Listed;

  // The head of the first pages of the stack, full once the document has been read.
  const merged = (count?: number): Head =>
    Object.assign({}, ...stack.slice(0, count).map(({ head }) => head)) as Head;
  // A script writes the bar or a tag by itself, a tag of the page on top of the others,
  // the one of a layer without an address included.
  function learn(): void {
    heed();
    const was = merged();
    const page = stack.at(-1) as Page;
    for (const [key, value] of Object.entries(readHead(doc)))
      if (value !== was[key as HeadKey]) page.head = { ...page.head, [key]: value };
  }

  // A script of the page writes the history by itself, which moves the page the bar
  // shows. An entry of another name is a Back whose popstate is still to come.
  function heed(): void {
    const url = where();
    if (url === seen) return;
    const key = entryOf(history.state())?.key;
    if ((key ?? named) !== named) return;
    const to = path(url);
    if (to !== path(seen)) {
      // The page stays the one it is, as its script owns what it shows at each address.
      at.key = key ?? uid();
      at.paths.add((at.held = to));
      // It is no page view by itself, and part of the one of a commit that has moved.
      if (view() === at && !(depth && how)) known = to;
    }
    at.url = seen = url;
  }

  // What a script keeps in the state of the entry, which a write in place leaves there.
  const kept = (): object | undefined => {
    const state = history.state() ?? {};
    return typeof state === "object" ? state : undefined;
  };

  // A browser may refuse a write, a rate limit for one, and the bar stays behind.
  function write(
    action: "push" | "replace",
    page: Entry & Pick<Page, "held" | "due">,
    url: string,
    state?: object,
  ): boolean {
    try {
      history[action]({ ...state, ...entry(page) }, url);
    } catch (error) {
      fire("partial:error", { kind: "op", op: "url", error } satisfies PartialError);
      return false;
    }
    // An entry that gets its name keeps its address, which changes nothing.
    changed ||= action === "push" || url !== seen;
    seen = where();
    named = page.key;
    page.held = path(seen);
    page.due = undefined;
    return true;
  }

  // Name the entry the bar shows, so Back finds its page. One whose state holds no name
  // leaves Back a page load.
  function sign(): boolean {
    const state = kept();
    return (
      !state ||
      (state as Partial<Entry>).key === at.key ||
      write("replace", at, seen, state)
    );
  }

  const replace = (page: Listed, state?: object): boolean =>
    write("replace", page, page.url, state);

  const push = (page: Entry & { url: PageUrl }): boolean =>
    sign() && write("push", page, page.url);

  // A push or a pop anywhere in a commit names it, even when a replace follows.
  function note(action: NavigationAction): void {
    if (how !== "push" && how !== "pop") how = action;
  }

  // Give a page another address, past which it shows none of those before it.
  const relocate = (page: Page, url: PageUrl): unknown =>
    Object.assign(page, { url, paths: new Set([path(url)]) });

  const tell = (page: Addressed): NavigationState => {
    learn();
    return {
      url: page.url,
      path: path(page.url),
      title: merged(stack.indexOf(page) + 1).title ?? "",
    };
  };

  function begin(): () => void {
    if (!depth++) {
      how = undefined;
      title = tell(view()).title;
    }
    return () => {
      heed();
      // A page that is still to come is announced as it lands.
      if (--depth || !stack.includes(at)) return;
      const now = tell(view());
      const same = now.path === known;
      known = now.path;
      if (!same || now.title !== title)
        fire("next:navigated", {
          ...now,
          action: same ? "none" : (how ?? "push"),
        } satisfies NavigatedDetail);
    };
  }

  // The server renders the page at the origin a form posts, so a form that rendered at
  // the address its page leaves takes the new query.
  function follow(page: Addressed, from: string, to: string): void {
    if (from.split("?")[0] !== to.split("?")[0]) return;
    for (const field of matching(doc, `[name=${ORIGIN_FIELD}]`) as HTMLInputElement[])
      if (field.value === from && of(field) === page) field.value = to;
  }

  // Whether an entry is a place on a page on screen. One with a name is by that name and
  // its address, one the page shows or the one its own entry still holds.
  const holds = (page: Page, state: Entry | undefined, to: string): unknown => {
    if (state)
      return page.page === state.page && (page.paths.has(to) || page.held === to);
    return changed ? page.page && path((page as Listed).url) === to : page === at;
  };

  // Close the layers from a place of the stack up, the top one first.
  function dismiss(from: number): void {
    const layers = topDown(stack.slice(from)) as (Page & { el: Element })[];
    for (const { el } of layers) deps.dismiss(el);
  }

  function popped(): void {
    const state = entryOf(history.state());
    const url = where();
    const to = path(url);
    seen = url;
    named = state?.key ?? named;
    const end = begin();
    const [base] = stack;
    const from = base.key;
    let next: (() => void) | undefined;
    try {
      const page = [at, ...topDown()].find((one) => holds(one, state, to));
      if (page) {
        // The same page at another entry, the one on screen or the one a Back brings.
        const { el, coming, paths } = page;
        at = page as Listed;
        at.key = state?.key ?? uid();
        // It has moved since the bar left its entry, which is behind by that address.
        if (state && !paths.has(to)) replace(at, kept());
        else {
          paths.add((at.held = to));
          at.url = url;
          if (named) sign();
        }
        const index = stack.indexOf(page);
        if (index >= 0) {
          page.coming = undefined;
          // A layer with no entry of its own stays over the page it was opened on.
          const left = stack.findIndex((one, place) => place > index && one.key);
          if (left > 0) dismiss(left);
          // The visitor is back at the step on screen ahead of the one on its way.
          if (!el) next = () => deps.hop(from, !state);
          else if (coming) next = () => deps.step(el);
        }
      } else if (state && !base.coming && base.due === state.key) {
        // The entries ahead are those of the layers over the page that landed.
        at = base;
        dismiss(1);
        write("push", base, base.url);
      } else {
        const one =
          (state && stack.find(({ steps }) => steps?.has(state.page))) ?? base;
        const { el, steps } = one;
        // A layer with a step has pushed its entry in this document, a change by itself.
        changed = true;
        at = one.coming = { ...fresh(url), ...state, el, steps, head: {} };
        dismiss(stack.indexOf(one) + 1);
        next = el ? () => deps.step(el, url) : state ? deps.pop : deps.reload;
      }
      note("pop");
    } finally {
      end();
    }
    next?.();
  }

  const find: Pages["find"] = (selector, page, alone, gone) => {
    const found = matching(doc, selector);
    const walk = topDown().map(({ el }) => el ?? doc.body);
    for (const next of page && alone ? [page] : [page, ...walk]) {
      const match = next !== gone && found.find((el) => pageOf(el) === next);
      if (match) return match;
    }
    return null;
  };

  return {
    install() {
      stop = history.listen(popped);
      return () => stop();
    },
    configure({ history: port }) {
      if (!port) return;
      for (const name of ["url", "state", "push", "replace", "listen"] as const)
        if (typeof port[name] !== "function")
          throw new TypeError(`the history has no ${name}()`);
      stop();
      history = port;
      stop = port.listen(popped);
      Object.assign(at, entered());
      known = path(seen);
    },
    current: (el) => tell(el ? of(el) : view()),
    urlFor: (el) => of(el).url,
    pathFor: (el) => path(of(el).url),
    hostPathFor(el) {
      heed();
      const index = indexOf(el);
      if (index) return path(top(index).url);
      return undefined;
    },
    addressed: (el) => !!stack[indexOf(el)]?.url,
    link(el, raw = el?.getAttribute("href") ?? "", spelled) {
      const { url } = of(el);
      if (!raw) return url;
      // A document without a base of its own reads by its address, which a page under a
      // layer does not share.
      const base = bare(doc.baseURI) === bare(doc.URL) ? url : doc.baseURI;
      return absolute(spelled ? onOrigin(raw, doc, base) : asUrl(raw, base));
    },
    showing(url) {
      heed();
      const found = topDown().find((one) => one.url && path(one.url) === path(url));
      return found && (found.el ?? doc.body);
    },
    gone(el) {
      const own = el && pageOf(el);
      const page = stack[placeOf(own)] as Page;
      return () => (own === doc.body || stack.includes(page) ? undefined : own);
    },
    find,
    zone: (name, ...page) => find(holding(ATTR_ZONE, name), ...page),
    open(el, url, unlisted) {
      learn();
      const page: Page = { el, url, paths: new Set(), head: {}, opening: true };
      stack.push(page);
      if (!url || unlisted) return;
      const next = fresh(url);
      // A layer whose entry the browser refuses keeps its address out of the history.
      if (push(next)) at = Object.assign(page, next, { steps: new Set([next.page]) });
    },
    opened(el) {
      const index = placeOf(el);
      const page = stack[index] as Page;
      const { coming } = page;
      page.opening = false;
      note(coming ? "pop" : "push");
      if (!coming) return;
      stack[index] = coming;
      // The tags of the step before it go, ahead of those its answer sets.
      writeHead(doc, merged());
    },
    close(el) {
      heed();
      stack.splice(placeOf(el), 1);
      if (at.el === el) {
        at = topDown().find(({ key }) => key) as Listed;
        at = at.coming ?? at;
        replace(at);
      }
      note("replace");
      writeHead(doc, merged());
    },
    move(el, href, action, quiet) {
      const end = begin();
      const page = of(el);
      const { url } = page;
      const pushes = page === at && action === "push" && !(page.el && quiet);
      relocate(page, href);
      if (pushes) {
        const next = fresh(href);
        if (push(next)) {
          at.steps?.add(next.page);
          Object.assign(at, next);
        }
      } else if (page === at) replace(at, kept());
      follow(page, path(url), path(href));
      if (!quiet) note(pushes ? action : "replace");
      else if (!how && page === view()) known = path(href);
      end();
      if (href !== url)
        fire("next:address", {
          page: page.el ?? doc.body,
          url: href,
          path: path(href),
        } satisfies AddressDetail);
    },
    land(landing, href) {
      const old = stack[0];
      const back = landing === "pop" ? old.coming : undefined;
      const { head } = old;
      const page: Listed = Object.assign(back ?? fresh(href ?? old.url), { head });
      stack[0] = page;
      // A fragment the visitor went to while the page was loading stays.
      if (back && href && path(href) !== path(back.url)) relocate(page, href);
      note(landing);
      // Under a layer the entry waits for the layer to close.
      if (at.el) {
        if (!back) page.due = old.due ?? (old.coming ?? old).key;
        return;
      }
      if (back && path(seen) === path(page.url)) return;
      // The entry of a Back belongs to the page it loads, so another page adds its own.
      if (!back && (landing === "push" || at === old.coming)) push(page);
      else replace(page, back && kept());
      at = page;
    },
    base(next) {
      heed();
      const [page] = stack;
      return next ? (page.coming ?? page) : page;
    },
    name() {
      heed();
      const state = history.state();
      if (!state) sign();
      return !!entryOf(state);
    },
    key: () => stack[0].key,
    over: () => !!at.el,
    tags: () => (learn(), stack[0].head),
    head(patch, el, moves) {
      learn();
      const page = moves ? of(el) : (stack.at(el ? indexOf(el) : -1) as Page);
      page.head = { ...page.head, ...patch };
      writeHead(doc, merged());
    },
    begin,
  };
}
