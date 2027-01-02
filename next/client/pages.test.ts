import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defaultHistory } from "./adapters";
import type { HistoryAdapter, Landing, Pages, PagesDeps } from "./pages";
import { LAYER, pageKey } from "./protocol";
import type { PageUrl } from "./protocol";
import {
  applierOf,
  formsOf,
  memoryHistory,
  pagesOf,
  resolved,
  screenOf,
  submit,
} from "./test-doubles";
import { jumpTo, traverse } from "./testing/session";

type Detail = Record<string, unknown>;

const bar = (): string => location.pathname + location.search + location.hash;
const { body } = document;

let events: [name: string, detail: Detail][];
let ends: (() => void)[];
const dispatch = (name: string, detail: Detail): void =>
  void events.push([name, detail]);
const fired = (name: string): Detail[] =>
  events.filter(([event]) => event === name).map(([, detail]) => detail);
const navigated = (): unknown[] =>
  fired("next:navigated").map(({ path, action }) => [path, action]);

// The pages of a fresh document at an address, listening to the session history. Its
// entry is the last one, as a push takes those ahead of it away.
function start(
  url = "/list/",
  over: Partial<Omit<PagesDeps, "fire">> = {},
  state: unknown = null,
): Pages {
  history.pushState(state, "", url);
  const pages = pagesOf({ dispatch, ...over });
  ends.push(pages.install());
  return pages;
}

let serial = 0;
function dialog(html = ""): Element {
  const el = document.createElement("dialog");
  el.setAttribute("data-next-dialog", `layer:${++serial}`);
  el.innerHTML = html;
  body.append(el);
  return el;
}

// A layer over the pages, its body landed.
function layer(pages: Pages, url?: string, unlisted?: boolean): Element {
  const el = dialog();
  pages.open(el, url === undefined ? undefined : resolved(url), unlisted);
  pages.opened(el);
  return el;
}

// The pages of a document whose layers close and fill as the callbacks say.
function layered(url = "/list/", state: unknown = null) {
  const steps: [el: Element, url: PageUrl | undefined][] = [];
  const hops: unknown[][] = [];
  const pops: string[] = [];
  const pages: Pages = start(
    url,
    {
      dismiss(el) {
        el.remove();
        pages.close(el);
      },
      step: (el, to) => void steps.push([el, to]),
      hop: (...hop) => void hops.push(hop),
      pop: () => void pops.push(pages.base(true).url),
      reload: () => void pops.push("reload"),
    },
    state,
  );
  return { pages, steps, hops, pops };
}

// Land a page as its envelope does, the address in one commit with the ops.
function land(pages: Pages, how: Landing, url: string): void {
  const end = pages.begin();
  pages.land(how, resolved(url));
  end();
}

const close = (pages: Pages, el: Element): void => {
  el.remove();
  pages.close(el);
};

beforeEach(() => {
  events = [];
  ends = [];
  body.innerHTML = "";
  document.head.innerHTML = "<title>List</title>";
});

afterEach(() => {
  for (const end of ends) end();
  body.innerHTML = "";
  history.replaceState(null, "", "/");
});

describe("the page the document loaded", () => {
  it("names its address and its title", () => {
    const pages = start("/list/?q=a#top");
    expect(pages.current()).toEqual({
      url: `${location.origin}/list/?q=a#top`,
      path: "/list/?q=a",
      title: "List",
    });
    expect(pages.pathFor(body)).toBe("/list/?q=a");
    expect(pages.hostPathFor(body)).toBeUndefined();
  });

  it("keeps its names through a reload", () => {
    const first = start();
    expect(first.name()).toBe(false);
    const { page, key } = first.base();
    expect(history.state).toEqual({ next: 1, page, key });
    const second = pagesOf({ dispatch });
    expect(second.name()).toBe(true);
    expect(second.base()).toMatchObject({ page, key });
  });

  it("leaves the entry of a script unnamed until the page moves", () => {
    const pages = start("/list/", {}, { tab: 2 });
    expect(pages.name()).toBe(false);
    expect(history.state).toEqual({ tab: 2 });
    pages.move(body, resolved("/list/?q=a"), "push");
    expect(history.state).toMatchObject({ next: 1 });
  });
});

describe("a move in place", () => {
  it.each(["push", "replace"] as const)("announces a %s once", (action) => {
    const pages = start();
    const { length } = history;
    pages.move(body, resolved("/list/?q=a"), action);
    expect(bar()).toBe("/list/?q=a");
    expect(history.length - length).toBe(action === "push" ? 1 : 0);
    expect(navigated()).toEqual([["/list/?q=a", action]]);
    expect(fired("next:address")).toEqual([
      { page: body, url: `${location.origin}/list/?q=a`, path: "/list/?q=a" },
    ]);
  });

  it("keeps the names of its entry, and draws new ones for a push", () => {
    const pages = start();
    pages.name();
    const before = history.state as Detail;
    pages.move(body, resolved("/list/?q=a"), "replace");
    expect(history.state).toEqual(before);
    pages.move(body, resolved("/list/?q=b"), "push");
    const { page, key } = pages.base();
    expect(history.state).toEqual({ next: 1, page, key });
    expect(page).not.toBe(before.page);
  });

  it("stays silent about an address that did not change", () => {
    const pages = start("/list/?q=a");
    pages.move(body, resolved("/list/?q=a"), "replace");
    expect(events).toEqual([]);
  });

  it("tells of a quiet one by next:address alone", () => {
    const pages = start();
    pages.move(body, resolved("/list/?page=2"), "push", true);
    pages.move(body, resolved("/list/?page=3"), "replace", true);
    expect(bar()).toBe("/list/?page=3");
    expect(events.map(([name]) => name)).toEqual(["next:address", "next:address"]);
  });

  it("measures the next page view from the address of a quiet one", () => {
    const pages = start();
    const end = pages.begin();
    pages.move(body, resolved("/list/?page=2"), "replace", true);
    document.title = "List, page 2";
    end();
    expect(fired("next:navigated")).toEqual([
      {
        url: `${location.origin}/list/?page=2`,
        path: "/list/?page=2",
        title: "List, page 2",
        action: "none",
      },
    ]);
  });

  it("keeps the push of a commit that a quiet one follows", () => {
    const pages = start();
    const end = pages.begin();
    pages.move(body, resolved("/list/?q=a"), "push");
    pages.move(body, resolved("/list/?q=a&page=2"), "replace", true);
    end();
    expect(navigated()).toEqual([["/list/?q=a&page=2", "push"]]);
  });

  it("names a commit by its push whatever replaces it", () => {
    const pages = start();
    const end = pages.begin();
    pages.move(body, resolved("/list/?q=a"), "push");
    pages.move(body, resolved("/list/?q=b"), "replace");
    end();
    expect(navigated()).toEqual([["/list/?q=b", "push"]]);
  });
});

describe("the origin of the forms on a page that moves", () => {
  const field = (value: string): string =>
    `<input type="hidden" name="_next_form_origin" value="${value}">`;
  const origins = (root: Element): string[] =>
    [...root.querySelectorAll("input")].map(({ value }) => value);

  it.each([
    ["a filter", false],
    ["a batch of a list", true],
  ])("follows %s for a form that rendered at the old address", (_name, quiet) => {
    const pages = start("/list/?q=a");
    body.innerHTML = ["/list/?q=a", "/list/?q=a&page=2", "/steps/1/"]
      .map(field)
      .join("");
    pages.move(body, resolved("/list/?q=b"), "push", quiet);
    expect(origins(body)).toEqual(["/list/?q=b", "/list/?q=a&page=2", "/steps/1/"]);
  });

  it("stays when the address moves to another path", () => {
    const pages = start("/list/?q=a");
    body.innerHTML = field("/list/?q=a");
    pages.move(body, resolved("/other/?q=b"), "push");
    expect(origins(body)).toEqual(["/list/?q=a"]);
  });

  it("goes with the page of the form, a layer of the same address apart", () => {
    const { pages } = layered("/list/?q=a");
    body.innerHTML = `<form>${field("/list/?q=a")}</form>`;
    const el = layer(pages, "/list/?q=a");
    el.innerHTML = field("/list/?q=a");
    pages.move(el, resolved("/list/?q=b"), "replace");
    expect(origins(body)).toEqual(["/list/?q=a", "/list/?q=b"]);
    pages.move(body, resolved("/list/?q=c"), "replace");
    expect(origins(body)).toEqual(["/list/?q=c", "/list/?q=b"]);
  });
});

describe("a page under a layer", () => {
  it("moves with the bar on the layer, and the entry follows as the layer closes", () => {
    const { pages } = layered();
    const el = layer(pages, "/photo/");
    pages.move(body, resolved("/list/?page=2"), "push", true);
    pages.move(body, resolved("/list/?page=3"), "push");
    expect(bar()).toBe("/photo/");
    expect([pages.pathFor(body), pages.hostPathFor(el)]).toEqual([
      "/list/?page=3",
      "/list/?page=3",
    ]);
    close(pages, el);
    expect(bar()).toBe("/list/?page=3");
  });

  it("gets its batches with no page view", () => {
    const { pages } = layered();
    layer(pages, "/photo/");
    pages.begin()();
    events.length = 0;
    pages.move(body, resolved("/list/?page=2"), "replace", true);
    pages.begin()();
    expect(navigated()).toEqual([]);
  });

  it("is named by the address of its elements and of a layer with none", () => {
    const { pages } = layered();
    const photo = layer(pages, "/photo/");
    const bare = layer(pages);
    expect([photo, bare, body].map((el) => pages.pathFor(el))).toEqual([
      "/photo/",
      "/photo/",
      "/list/",
    ]);
    expect([photo, bare, body].map((el) => pages.addressed(el))).toEqual([
      true,
      false,
      true,
    ]);
    expect([photo, bare, body].map((el) => pages.hostPathFor(el))).toEqual([
      "/list/",
      "/photo/",
      undefined,
    ]);
    expect(pages.pathFor()).toBe("/photo/");
  });

  it("shows its own title to the element that asks", () => {
    const { pages } = layered();
    pages.head({ title: "List" });
    const photo = layer(pages, "/photo/");
    pages.head({ title: "Photo" }, photo);
    const next = layer(pages, "/next/");
    expect([pages.current(body).title, pages.current(photo).title]).toEqual([
      "List",
      "Photo",
    ]);
    expect(pages.current(next)).toEqual(pages.current());
  });

  it("has an empty title where the document has none", () => {
    document.head.innerHTML = "";
    const { pages } = layered();
    layer(pages, "/photo/");
    expect(pages.current(body).title).toBe("");
  });
});

describe("a layer", () => {
  it("adds an entry at once and counts as a page view once its body lands", () => {
    const { pages } = layered();
    const el = dialog();
    pages.open(el, resolved("/photo/"));
    expect(bar()).toBe("/photo/");
    expect(pages.current().path).toBe("/list/");
    expect(pages.over()).toBe(true);
    expect(events).toEqual([]);
    const end = pages.begin();
    pages.opened(el);
    end();
    expect(pages.current().path).toBe("/photo/");
    expect(navigated()).toEqual([["/photo/", "push"]]);
  });

  it("says nothing when it closes ahead of its body", () => {
    const { pages } = layered("/list/?q=a#row");
    const el = dialog();
    pages.open(el, resolved("/photo/"));
    const end = pages.begin();
    close(pages, el);
    end();
    expect(bar()).toBe("/list/?q=a#row");
    expect(events).toEqual([]);
  });

  it("closes by Back without a request, the host kept", async () => {
    const { pages, pops, hops } = layered();
    const el = layer(pages, "/photo/");
    await traverse(-1);
    expect(el.isConnected).toBe(false);
    expect([bar(), pages.over()]).toEqual(["/list/", false]);
    expect(pops).toEqual([]);
    expect(hops).toEqual([[pages.base().key, false]]);
  });

  it("closes by Back over a page of the same address", async () => {
    const { pages } = layered();
    const el = layer(pages, "/list/");
    await traverse(-1);
    expect(el.isConnected).toBe(false);
  });

  it("closes one Back at a time over another layer of its address", async () => {
    const { pages } = layered();
    const lower = layer(pages, "/photo/");
    const upper = layer(pages, "/photo/");
    await traverse(-1);
    expect([lower.isConnected, upper.isConnected]).toEqual([true, false]);
    await traverse(-1);
    expect([lower.isConnected, bar()]).toEqual([false, "/list/"]);
  });

  it("stays over the entry it was opened on where it has none of its own", async () => {
    const { pages } = layered();
    const photo = layer(pages, "/photo/");
    const bare = layer(pages);
    layer(pages, "/next/");
    const top = layer(pages);
    await traverse(-1);
    expect([photo, bare, top].map((el) => el.isConnected)).toEqual([true, true, false]);
  });

  it("keeps its address out of the history where its link says so", () => {
    const { pages } = layered();
    const { length } = history;
    const el = layer(pages, "/pick/", true);
    expect([bar(), history.length]).toEqual(["/list/", length]);
    expect([pages.pathFor(el), pages.hostPathFor(el)]).toEqual(["/pick/", "/list/"]);
    expect(pages.current()).toMatchObject({ path: "/list/" });
    pages.move(el, resolved("/pick/?q=a"), "push");
    expect([bar(), pages.pathFor(el)]).toEqual(["/list/", "/pick/?q=a"]);
    close(pages, el);
    expect(bar()).toBe("/list/");
    expect(fired("next:navigated")).toEqual([]);
  });

  it("gives the bar back to the layer under it, whose body is still to come", () => {
    const { pages } = layered();
    const lower = dialog();
    pages.open(lower, resolved("/photo/"));
    const upper = layer(pages, "/next/");
    close(pages, upper);
    expect(bar()).toBe("/photo/");
  });

  it("closes by Back over one whose body is still to come, which it asks nothing", async () => {
    const { pages, steps } = layered();
    const lower = dialog();
    pages.open(lower, resolved("/photo/"));
    const upper = layer(pages, "/next/");
    await traverse(-1);
    expect([lower.isConnected, upper.isConnected]).toEqual([true, false]);
    expect(steps).toEqual([]);
  });

  it("closes by Back ahead of its body, which is no page view", async () => {
    const { pages } = layered();
    const el = dialog();
    pages.open(el, resolved("/photo/"));
    await traverse(-1);
    expect([el.isConnected, bar(), navigated()]).toEqual([false, "/list/", []]);
  });

  it("opens as a page of its own by Forward", async () => {
    const { pages, pops } = layered();
    const el = layer(pages, "/photo/");
    await traverse(-1);
    await traverse(1);
    expect([el.isConnected, pops]).toEqual([false, [resolved("/photo/")]]);
  });
});

describe("a step of a layer", () => {
  it("adds an entry, and Back fetches the step before it", async () => {
    const { pages, steps, pops } = layered();
    const el = layer(pages, "/one/");
    pages.move(el, resolved("/two/"), "push");
    expect(bar()).toBe("/two/");
    await traverse(-1);
    expect(steps).toEqual([[el, resolved("/one/")]]);
    expect([bar(), pages.pathFor(el)]).toEqual(["/one/", "/two/"]);
    expect(navigated().at(-1)).toEqual(["/two/", "push"]);
    const end = pages.begin();
    pages.opened(el);
    end();
    expect(pages.pathFor(el)).toBe("/one/");
    expect(navigated().at(-1)).toEqual(["/one/", "pop"]);
    await traverse(-1);
    expect([el.isConnected, bar()]).toEqual([false, "/list/"]);
    expect(pops).toEqual([]);
  });

  it("comes again by Forward", async () => {
    const { pages, steps } = layered();
    const el = layer(pages, "/one/");
    pages.move(el, resolved("/two/"), "push");
    await traverse(-1);
    pages.opened(el);
    await traverse(1);
    pages.opened(el);
    expect(steps.map(([, url]) => url)).toEqual([resolved("/one/"), resolved("/two/")]);
    expect([bar(), pages.pathFor(el)]).toEqual(["/two/", "/two/"]);
  });

  it("is dropped as the visitor comes back to the one on screen", async () => {
    const { pages, steps } = layered();
    const el = layer(pages, "/one/");
    pages.move(el, resolved("/two/"), "push");
    await traverse(-1);
    await traverse(1);
    expect(steps).toEqual([
      [el, resolved("/one/")],
      [el, undefined],
    ]);
    expect([bar(), pages.pathFor(el)]).toEqual(["/two/", "/two/"]);
  });

  it("leaves the bar to the page on its way as the one on screen moves", async () => {
    const { pages } = layered();
    const el = layer(pages, "/one/");
    pages.move(el, resolved("/two/"), "push");
    await traverse(-1);
    pages.move(el, resolved("/two/?q=a"), "replace");
    expect([bar(), pages.pathFor(el)]).toEqual(["/one/", "/two/?q=a"]);
  });

  it.each<[string, number, (pages: Pages) => Element]>([
    ["one in the history", -2, (pages) => layer(pages, "/next/")],
    ["one out of the history", -1, (pages) => layer(pages, "/next/", true)],
    ["one without an address", -1, (pages) => layer(pages)],
  ])("is reached past a layer over it, %s", async (_name, back, open) => {
    const { pages, steps } = layered();
    const el = layer(pages, "/one/");
    pages.move(el, resolved("/two/"), "push");
    const upper = open(pages);
    await traverse(back);
    expect([upper.isConnected, el.isConnected]).toEqual([false, true]);
    expect(steps).toEqual([[el, resolved("/one/")]]);
  });

  it("closes with its layer and leaves the entries of the steps before it", async () => {
    const { pages, pops } = layered();
    const el = layer(pages, "/one/");
    pages.move(el, resolved("/two/"), "push");
    close(pages, el);
    expect(bar()).toBe("/list/");
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/one/", [resolved("/one/")]]);
  });

  it("gives the bar back to the host as its layer closes while it is on its way", async () => {
    const { pages } = layered();
    const el = layer(pages, "/one/");
    pages.move(el, resolved("/two/"), "push");
    await traverse(-1);
    close(pages, el);
    expect([bar(), pages.current().path]).toEqual(["/list/", "/list/"]);
  });

  it("is none for a batch of a list, so Back closes the layer", async () => {
    const { pages, steps } = layered();
    const el = layer(pages, "/one/");
    pages.move(el, resolved("/one/?page=2"), "push", true);
    expect(bar()).toBe("/one/?page=2");
    await traverse(-1);
    expect([el.isConnected, steps]).toEqual([false, []]);
  });

  it("is gone once another takes its place, the same one fetched anew included", async () => {
    const { pages } = layered();
    const el = layer(pages, "/one/");
    const [first, host] = [pages.gone(el), pages.gone(body)];
    pages.move(el, resolved("/two/"), "push");
    const second = pages.gone(el);
    await traverse(-1);
    await traverse(1);
    expect([first(), second()]).toEqual([undefined, undefined]);
    for (const steps of [-1, 1]) {
      await traverse(steps);
      pages.opened(el);
    }
    expect([first(), second(), pages.gone(el)()]).toEqual([el, el, undefined]);
    const last = pages.gone(el);
    close(pages, el);
    pages.land("push", resolved("/next/"));
    expect([last(), pages.gone(el)(), host()]).toEqual([el, el, undefined]);
  });

  it("drops the head of the step it takes the place of", async () => {
    const { pages } = layered();
    const el = layer(pages, "/one/");
    pages.move(el, resolved("/two/"), "push");
    pages.head({ title: "Two", robots: "noindex" }, el);
    await traverse(-1);
    pages.opened(el);
    expect(document.title).toBe("List");
    expect(document.querySelector("[name=robots]")).toBeNull();
  });
});

describe("a Back onto another page", () => {
  // Two pages, the visitor back on the entry of the first one.
  async function back(over = layered()) {
    const { pages } = over;
    land(pages, "push", "/next/");
    events.length = 0;
    await traverse(-1);
    return over;
  }

  it("shows its entry while the page it left is the one on screen", async () => {
    const { pages, pops } = await back();
    expect(pops).toEqual([resolved("/list/")]);
    expect([bar(), pages.pathFor(body), pages.current().path]).toEqual([
      "/list/",
      "/next/",
      "/next/",
    ]);
    expect([pages.base().url, pages.base(true).url]).toEqual([
      resolved("/next/"),
      resolved("/list/"),
    ]);
    expect(events).toEqual([]);
  });

  it("is announced as its page lands, its names kept", async () => {
    const { pages } = await back();
    const { page, key } = pages.base(true);
    land(pages, "pop", "/list/");
    expect(navigated()).toEqual([["/list/", "pop"]]);
    expect(pages.base()).toMatchObject({ page, key, url: resolved("/list/") });
    expect(history.state).toEqual({ next: 1, page, key });
  });

  it("writes the address its page answered from", async () => {
    const { pages } = await back();
    pages.land("pop", resolved("/login/"));
    expect(bar()).toBe("/login/");
  });

  it("lets a filter move the page on screen and not its entry", async () => {
    const { pages } = await back();
    pages.move(body, resolved("/next/?q=a"), "replace");
    expect([bar(), pages.pathFor(body)]).toEqual(["/list/", "/next/?q=a"]);
    expect(events.map(([name]) => name)).toEqual(["next:address"]);
  });

  it("ends as the visitor comes back to the page on screen", async () => {
    const { pages, hops } = await back();
    const { key } = pages.base();
    await traverse(1);
    expect(bar()).toBe("/next/");
    expect(pages.base(true)).toBe(pages.base());
    expect(hops).toEqual([[key, false]]);
  });

  it("gives its entry to no other page, which adds its own", async () => {
    const { pages, pops } = await back();
    const { length } = history;
    pages.land("replace", resolved("/third/"));
    expect([bar(), history.length]).toEqual(["/third/", length]);
    await traverse(-1);
    expect([bar(), pops.length]).toEqual(["/list/", 2]);
  });

  it("brings its page under a layer opened meanwhile", async () => {
    const { pages } = await back();
    const el = layer(pages, "/photo/");
    pages.land("pop", resolved("/list/"));
    expect([bar(), pages.pathFor(body), pages.hostPathFor(el)]).toEqual([
      "/photo/",
      "/list/",
      "/list/",
    ]);
    close(pages, el);
    expect(bar()).toBe("/list/");
  });

  it("has its entry back as a layer opened meanwhile closes first", async () => {
    const { pages } = await back();
    const { length } = history;
    const el = layer(pages, "/photo/");
    close(pages, el);
    expect([bar(), pages.pathFor(body)]).toEqual(["/list/", "/next/"]);
    pages.land("pop", resolved("/list/"));
    expect([bar(), history.length]).toEqual(["/list/", length]);
  });

  it("outlives the steps of a layer opened meanwhile", async () => {
    const { pages, steps } = await back();
    const el = layer(pages, "/one/");
    pages.move(el, resolved("/two/"), "push");
    await traverse(-1);
    expect(steps).toEqual([[el, resolved("/one/")]]);
    pages.land("pop", resolved("/list/"));
    expect([pages.pathFor(body), pages.pathFor(el)]).toEqual(["/list/", "/two/"]);
    pages.opened(el);
    close(pages, el);
    expect([bar(), pages.current().path]).toEqual(["/list/", "/list/"]);
  });

  it("keeps the fragment the visitor went to while it was on its way", async () => {
    const { pages, hops, pops } = await back();
    await jumpTo("#end");
    expect([hops, pops.length]).toEqual([[], 1]);
    land(pages, "pop", "/list/");
    expect([bar(), pages.current().url]).toEqual([
      "/list/#end",
      resolved("/list/#end"),
    ]);
  });

  it("closes every layer on the way past its host", async () => {
    const { pages, pops } = layered();
    pages.land("push", resolved("/next/"));
    const els = [layer(pages, "/photo/"), layer(pages)];
    await traverse(-2);
    expect(els.map((el) => el.isConnected)).toEqual([false, false]);
    expect([bar(), pops]).toEqual(["/list/", [resolved("/list/")]]);
  });
});

describe("a page that lands", () => {
  it.each<[Landing, number]>([
    ["push", 1],
    ["replace", 0],
    ["pop", 0],
  ])("by a %s adds %i entries", (how, added) => {
    const pages = start();
    pages.name();
    const { page } = pages.base();
    const { length } = history;
    pages.land(how, resolved("/next/"));
    expect([bar(), history.length - length]).toEqual(["/next/", added]);
    expect(pages.base().page).not.toBe(page);
  });

  it("keeps the address on screen where it names none", () => {
    const pages = start();
    pages.land("replace");
    expect(pages.pathFor(body)).toBe("/list/");
  });
});

describe("the writes of a page script", () => {
  const reads: [string, (pages: Pages) => void][] = [
    ["with a read of the address", (pages) => void pages.current()],
    ["with no read of it", () => undefined],
  ];

  it.each(reads)("keep the page over Back and Forward, %s", async (_name, read) => {
    const { pages, hops, pops } = layered();
    pages.name();
    const { key } = pages.base();
    history.pushState({ tab: 2 }, "", "/list/?tab=2");
    read(pages);
    for (const [steps, url] of [
      [-1, "/list/"],
      [1, "/list/?tab=2"],
      [-1, "/list/"],
      [1, "/list/?tab=2"],
    ] as const) {
      await traverse(steps);
      read(pages);
      expect([bar(), pages.pathFor(body), pops]).toEqual([url, url, []]);
    }
    expect(history.state).toMatchObject({ tab: 2 });
    expect(hops).toHaveLength(4);
    await traverse(-1);
    expect(pages.base().key).toBe(key);
  });

  // The scroll of an entry nobody read has no key to go under, so none is moved.
  it.each([
    [...reads[0]!, false],
    [...reads[1]!, true],
  ] as const)(
    "are left by Back for an entry of theirs, %s",
    async (_name, read, same) => {
      const { pages, hops } = layered();
      pages.name();
      const { key } = pages.base();
      history.pushState(null, "", "/list/?tab=2");
      read(pages);
      await traverse(-1);
      expect(pages.base().key).toBe(key);
      expect(hops).toEqual([[expect.any(String), false]]);
      expect(hops[0]![0] === key).toBe(same);
    },
  );

  // A name alone tells nobody what an entry shows, so one at an address nobody has read is
  // fetched.
  it.each([
    [...reads[0]!, []],
    [...reads[1]!, [resolved("/list/?tab=2")]],
  ] as const)(
    "under the name of its entry keep it once read, %s",
    async (_name, read, fetched) => {
      const { pages, pops } = layered();
      pages.name();
      history.replaceState(history.state, "", "/list/?tab=2");
      read(pages);
      history.pushState(null, "", "/list/?tab=3");
      read(pages);
      await traverse(-1);
      expect([bar(), pops]).toEqual(["/list/?tab=2", fetched]);
    },
  );

  it("behind a page that took the place of theirs leave Back a load", async () => {
    const { pages, pops } = layered();
    history.pushState(null, "", "/list/?tab=2");
    history.pushState(null, "", "/list/?tab=3");
    land(pages, "replace", "/next/");
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/list/?tab=2", ["reload"]]);
  });

  it("behind a move of the page leave Back a load, as it shows more by now", async () => {
    const { pages, pops } = layered();
    pages.name();
    history.pushState(null, "", "/list/?tab=2");
    pages.current();
    history.pushState(null, "", "/list/?tab=3");
    pages.move(body, resolved("/list/?tab=3&q=a"), "replace");
    history.pushState(null, "", "/list/?tab=4");
    await traverse(-1);
    expect(pops).toEqual([]);
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/list/?tab=2", ["reload"]]);
  });

  it("are part of the page view of a commit that moves the page", () => {
    const pages = start();
    const end = pages.begin();
    pages.land("push", resolved("/next/"));
    history.replaceState(history.state, "", "/next/?tab=1");
    end();
    expect(navigated()).toEqual([["/next/?tab=1", "push"]]);
  });

  it("keep their state as the page moves, and hand none to another one", () => {
    const { pages } = layered();
    history.replaceState({ tab: 2 }, "");
    pages.move(body, resolved("/list/?q=a"), "replace");
    expect(history.state).toMatchObject({ tab: 2, next: 1 });
    const el = layer(pages, "/photo/");
    history.replaceState({ ...(history.state as object), photo: 7 }, "");
    close(pages, el);
    const { page, key } = pages.base();
    expect(history.state).toEqual({ next: 1, page, key });
    history.replaceState({ ...(history.state as object), tab: 3 }, "");
    land(pages, "replace", "/next/");
    expect(history.state).not.toHaveProperty("tab");
  });

  it("stay beside the names as the page of an entry lands", async () => {
    const { pages } = layered();
    pages.name();
    history.replaceState({ ...(history.state as object), tab: 2 }, "");
    land(pages, "push", "/next/");
    await traverse(-1);
    land(pages, "pop", "/list/?v=2");
    expect([bar(), history.state]).toMatchObject(["/list/?v=2", { tab: 2 }]);
  });

  it("are the entry that the page leaves, its address kept", async () => {
    const { pages } = layered();
    pages.name();
    history.pushState(null, "", "/list/?tab=2");
    land(pages, "push", "/next/");
    await traverse(-1);
    expect(bar()).toBe("/list/?tab=2");
  });

  it("show the page at the address they gave it", () => {
    const pages = start();
    history.replaceState(null, "", "/list/?tab=2");
    expect(pages.showing("/list/?tab=2")).toBe(body);
  });

  it("move the page under the bar as it is read", () => {
    const pages = start();
    history.replaceState(null, "", "/list/?tab=2");
    expect(pages.pathFor(body)).toBe("/list/?tab=2");
    history.pushState(null, "", "/list/?tab=3");
    expect(pages.current().path).toBe("/list/?tab=3");
  });

  it("are no page view, unless a commit spans one", () => {
    const pages = start();
    history.replaceState(null, "", "/list/?tab=2");
    pages.begin()();
    expect(events).toEqual([]);
    const end = pages.begin();
    history.pushState(null, "", "/list/?tab=3");
    end();
    expect(events).toEqual([]);
  });

  it("move a layer under the bar, whose close gives the address of the host back", () => {
    const { pages } = layered();
    const el = layer(pages, "/photo/");
    history.replaceState(null, "", "/photo/?size=2");
    expect([pages.pathFor(el), pages.pathFor(body)]).toEqual([
      "/photo/?size=2",
      "/list/",
    ]);
    close(pages, el);
    expect(bar()).toBe("/list/");
  });

  it("keep their own state, named as the page leaves", async () => {
    const { pages, pops } = layered();
    history.replaceState({ tab: 2 }, "", "/list/?tab=2");
    layer(pages, "/photo/");
    await traverse(-1);
    const { page, key } = pages.base();
    expect(history.state).toEqual({ tab: 2, next: 1, page, key });
    expect(pops).toEqual([]);
  });

  it("with a state that holds no name leave Back a load of the document", async () => {
    const { pages, pops } = layered();
    history.replaceState(7, "", "/list/?tab=2");
    pages.move(body, resolved("/list/?q=a"), "push");
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/list/?tab=2", ["reload"]]);
  });

  describe.each([
    ["under a router", true],
    ["without one", false],
  ])("nobody read, %s,", (_router, routed) => {
    const open = () => {
      const made = layered();
      if (routed) made.pages.name();
      return made;
    };

    it.each([
      ["two tabs", "/list/?tab=2", "/list/?tab=3"],
      ["two other paths", "/item/5/", "/item/6/"],
    ])("keep the page over %s", async (_name, first, second) => {
      const { pages, pops } = open();
      history.pushState({ tab: 2 }, "", first);
      history.pushState({ tab: 3 }, "", second);
      for (const [steps, url] of [
        [-1, first],
        [-1, "/list/"],
        [2, second],
      ] as const) {
        await traverse(steps);
        expect([bar(), pages.pathFor(body)]).toEqual([url, url]);
      }
      expect([pops, history.state]).toMatchObject([[], { tab: 3 }]);
    });

    it("keep it at a fragment as well", async () => {
      const { pages, pops } = open();
      history.pushState(null, "", "/list/?tab=2");
      await jumpTo("#end");
      expect([bar(), pages.pathFor(body)]).toEqual([
        "/list/?tab=2#end",
        "/list/?tab=2",
      ]);
      expect(pops).toEqual([]);
    });

    it("keep it past a reload", async () => {
      open();
      history.pushState(null, "", "/list/?tab=2");
      history.pushState(null, "", "/list/?tab=3");
      for (const end of ends.splice(0)) end();
      const pages = pagesOf({ reload: () => expect.unreachable() });
      if (routed) pages.name();
      ends.push(pages.install());
      await traverse(-1);
      expect(pages.pathFor(body)).toBe("/list/?tab=2");
    });
  });

  it.each(reads)(
    "past a move of an address load their document, %s",
    async (_n, read) => {
      const { pages, pops } = layered();
      pages.name();
      pages.move(body, resolved("/list/?q=a"), "replace");
      history.pushState(null, "", "/list/?q=a&tab=2");
      read(pages);
      await traverse(-1);
      expect([bar(), pops]).toEqual(["/list/?q=a", []]);
      await traverse(1);
      expect([bar(), pops]).toEqual(["/list/?q=a&tab=2", ["reload"]]);
    },
  );

  it("past a layer load their document too, its entry being a move", async () => {
    const { pages, pops } = layered();
    close(pages, layer(pages, "/photo/"));
    history.pushState(null, "", "/list/?tab=2");
    await jumpTo("#end");
    expect([bar(), pops]).toEqual(["/list/?tab=2#end", ["reload"]]);
  });

  it("behind two pages load the document of the one the visitor stops at", async () => {
    const { pages, pops } = layered();
    pages.name();
    history.pushState(null, "", "/list/?tab=1");
    history.pushState(null, "", "/list/?tab=2");
    land(pages, "push", "/list/?q=a");
    history.replaceState(history.state, "", "/list/?q=a&view=grid");
    pages.current();
    await traverse(-1);
    await traverse(-1);
    expect([bar(), pops]).toEqual([
      "/list/?tab=1",
      [resolved("/list/?tab=2"), "reload"],
    ]);
  });

  it.each([
    ["has landed", [2]],
    ["is on its way", [1, 1]],
  ])("past a page that Back brings load their document, once it %s", async (_n, on) => {
    const first = start("/first/");
    first.name();
    first.land("push", resolved("/list/"));
    history.pushState(null, "", "/list/?tab=2");
    await traverse(-1);
    for (const end of ends.splice(0)) end();
    // A reload keeps the entries, and what wrote them is forgotten.
    const pops: string[] = [];
    const pages: Pages = pagesOf({
      pop: () => void pops.push(pages.base(true).url),
      reload: () => void pops.push("reload"),
    });
    ends.push(pages.install());
    pages.name();
    await traverse(-1);
    land(pages, "pop", "/first/");
    for (const steps of on) await traverse(steps);
    expect([bar(), pops.at(-1)]).toEqual(["/list/?tab=2", "reload"]);
  });

  it("with the state of its entry are read without a write, under its own names", () => {
    const pages = start();
    pages.name();
    const before = history.state as Detail;
    const write = vi.spyOn(history, "replaceState");
    history.replaceState({ ...before, tab: 2 }, "", "/list/?tab=2");
    const { page, key } = pages.base();
    expect(write).toHaveBeenCalledTimes(1);
    expect({ ...before, tab: 2 }).toMatchObject({ page, key, tab: 2 });
  });

  it.each([
    ["the query", "/list/?tab=2"],
    ["the path", "/item/5/"],
  ])(
    "that copy the state to an entry of another address are told by %s",
    async (_name, url) => {
      const first = start();
      first.name();
      history.pushState(history.state, "", url);
      for (const end of ends.splice(0)) end();
      const pops: string[] = [];
      const pages: Pages = pagesOf({ pop: () => void pops.push(pages.base(true).url) });
      ends.push(pages.install());
      pages.name();
      await traverse(-1);
      expect([bar(), pops]).toEqual(["/list/", [resolved("/list/")]]);
      land(pages, "pop", "/list/");
      await traverse(1);
      expect([bar(), pops.at(-1)]).toEqual([url, resolved(url)]);
    },
  );

  it("are named where the router boots, at the address they have by then", () => {
    const pages = start();
    history.replaceState(null, "", "/list/?tab=2");
    expect(pages.name()).toBe(false);
    expect([bar(), pages.pathFor(body)]).toEqual(["/list/?tab=2", "/list/?tab=2"]);
  });

  it("that copy the state to another address leave Back a load of it", async () => {
    const { pages, pops } = layered();
    pages.name();
    history.pushState({ ...(history.state as object), key: "copy" }, "", "/copied/");
    history.pushState(null, "", "/list/");
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/copied/", [resolved("/copied/")]]);
  });

  it("move no page while the popstate of a Back is still to come", async () => {
    const { pages } = layered();
    pages.land("push", resolved("/next/"));
    const read: string[] = [];
    const early = (): void => void read.push(pages.pathFor(body));
    addEventListener("popstate", early, { capture: true, once: true });
    await traverse(-1);
    expect(read).toEqual(["/next/"]);
  });
});

describe("an entry behind the page that has moved in place", () => {
  const filter = (pages: Pages, el: Element = body, url = "/list/?q=a"): void =>
    pages.move(el, resolved(url), "replace");

  it.each<[string, (pages: Pages) => unknown]>([
    ["a layer that closed", (pages) => close(pages, layer(pages, "/photo/"))],
    ["a fragment", () => jumpTo("#end")],
  ])("past %s is fetched, once the page is left and back too", async (_name, past) => {
    const { pages, pops } = layered();
    pages.name();
    await past(pages);
    filter(pages);
    await traverse(-1);
    expect([bar().split("#")[0], pops]).toEqual(["/list/", [resolved("/list/")]]);
    expect(pages.pathFor(body)).toBe("/list/?q=a");
    land(pages, "pop", "/list/");
    await traverse(1);
    expect(pops.at(-1)).toMatch(/\?q=a/);
    land(pages, "pop", "/list/?q=a");
    await traverse(-1);
    expect(pops).toHaveLength(3);
  });

  it.each<[string, () => unknown]>([
    ["a fragment", () => jumpTo("#end")],
    ["an entry of a script", () => history.pushState(null, "", "/list/?tab=2")],
  ])("past %s is loaded where no router had named it", async (_name, past) => {
    const { pages, pops } = layered();
    await past();
    filter(pages);
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/list/", ["reload"]]);
  });

  it("is fetched after a reload, which forgets how the page moved", async () => {
    const first = start();
    first.name();
    close(first, layer(first, "/photo/"));
    filter(first);
    ends.pop()!();
    const pops: string[] = [];
    const pages: Pages = pagesOf({ pop: () => void pops.push(pages.base(true).url) });
    ends.push(pages.install());
    await traverse(-1);
    expect(pops).toEqual([resolved("/list/")]);
  });

  it("is fetched as a step where the page is the one of a layer", async () => {
    const { pages, steps, pops } = layered();
    const el = layer(pages, "/one/");
    close(pages, layer(pages, "/photo/"));
    filter(pages, el, "/one/?q=a");
    pages.move(el, resolved("/two/"), "push");
    for (const url of ["/one/?q=a", "/one/"]) {
      await traverse(-1);
      expect(steps.at(-1)).toEqual([el, resolved(url)]);
      pages.opened(el);
      expect([pages.pathFor(el), bar()]).toEqual([url, url]);
    }
    expect([pops, el.isConnected]).toEqual([[], true]);
  });

  it("is its own where it moved under a layer, and takes the newer address", async () => {
    const { pages, pops } = layered();
    pages.name();
    await jumpTo("#end");
    layer(pages, "/photo/");
    filter(pages);
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/list/?q=a", []]);
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/list/", [resolved("/list/")]]);
  });

  it("is fetched where it moved under a layer that closed by itself", async () => {
    const { pages, pops } = layered();
    const el = layer(pages, "/photo/");
    filter(pages);
    close(pages, el);
    expect(bar()).toBe("/list/?q=a");
    await traverse(-1);
    expect(pops).toEqual([resolved("/list/")]);
  });
});

describe("a page that landed under a layer", () => {
  async function under(how: Landing = "push") {
    const over = layered("/before/");
    const { pages } = over;
    land(pages, "push", "/list/");
    const el = layer(pages, "/photo/");
    land(pages, how, "/next/");
    return { ...over, el };
  }

  it("takes the entry it was due as Back closes the layer, and asks for nothing", async () => {
    const { pages, pops, el } = await under();
    await traverse(-1);
    expect([el.isConnected, bar(), pages.pathFor(body)]).toEqual([
      false,
      "/next/",
      "/next/",
    ]);
    expect([pops, navigated().at(-1)]).toEqual([[], ["/next/", "pop"]]);
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/list/", [resolved("/list/")]]);
  });

  it("leaves the entry of the page before it, however it landed", async () => {
    const { pages, pops } = await under("replace");
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/next/", []]);
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/list/", [resolved("/list/")]]);
    expect(pages.base(true).url).toBe(resolved("/list/"));
  });

  it("has the tags on screen until its own come", async () => {
    const { pages, el } = await under();
    pages.head({ title: "Photo" }, el);
    close(pages, el);
    expect(document.title).toBe("List");
  });

  it("takes none as the visitor comes back from an entry further away", async () => {
    const { pages, pops } = await under();
    await traverse(-2);
    await traverse(1);
    expect([bar(), pops]).toEqual([
      "/list/",
      [resolved("/before/"), resolved("/list/")],
    ]);
    land(pages, "pop", "/list/");
    expect([bar(), pages.pathFor(body)]).toEqual(["/list/", "/list/"]);
  });

  it("is one of two that did, the last of which takes the entry", async () => {
    const { pages, pops } = await under();
    land(pages, "replace", "/last/");
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/last/", []]);
    await traverse(-1);
    expect(bar()).toBe("/list/");
  });

  it("has taken that of a layer which closed by itself", async () => {
    const { pages, pops, el } = await under();
    close(pages, el);
    expect(bar()).toBe("/next/");
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/list/", [resolved("/list/")]]);
  });
});

describe("the top page", () => {
  it("is the one of a layer out of the history for a move, a title and a submit", () => {
    const { pages } = layered();
    const el = layer(pages, "/pick/", true);
    pages.head({ title: "Pick" });
    pages.move(undefined, resolved("/pick/?q=a"), "replace");
    expect([pages.pathFor(), pages.pathFor(el), document.title]).toEqual([
      "/pick/?q=a",
      "/pick/?q=a",
      "Pick",
    ]);
    // What a page view counts is the page under it, its title included.
    expect(pages.current()).toMatchObject({ path: "/list/", title: "List" });
    close(pages, el);
    expect(navigated()).toEqual([]);
    expect(document.title).toBe("List");
  });

  it("is the one under a layer that has no address, for what comes with a move", () => {
    const { pages } = layered();
    const el = layer(pages);
    pages.move(undefined, resolved("/list/?page=2"), "replace");
    pages.head({ title: "List, 2" }, undefined, true);
    expect([pages.pathFor(), document.title]).toEqual(["/list/?page=2", "List, 2"]);
    close(pages, el);
    expect(document.title).toBe("List, 2");
  });

  it.each<[string, (pages: Pages, el: Element) => void]>([
    ["an answer", (pages) => pages.head({ title: "Sure?" })],
    ["an answer to it", (pages, el) => pages.head({ title: "Sure?" }, el)],
    [
      "a script",
      (pages) => {
        document.title = "Sure?";
        pages.tags();
      },
    ],
  ])("leaves a title %s gives to a layer without an address", (_name, entitle) => {
    const { pages } = layered();
    const el = layer(pages);
    entitle(pages, el);
    expect(document.title).toBe("Sure?");
    expect(pages.tags()).toMatchObject({ title: "List" });
    close(pages, el);
    expect(document.title).toBe("List");
  });
});

describe("an entry the release before this one wrote", () => {
  it("is a page of its own, its key naming it", async () => {
    const { pages, pops } = layered("/host/", { next: 1, kind: "nav", key: "old" });
    land(pages, "push", "/list/");
    pages.move(body, resolved("/list/?q=a"), "replace");
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/host/", [resolved("/host/")]]);
    expect(pages.base(true)).toMatchObject({ page: "old", key: "old" });
  });

  it("keeps its key through the reload after the deploy", () => {
    const pages = start("/list/", {}, { next: 1, kind: "nav", key: "old" });
    expect(pages.name()).toBe(true);
    expect(pages.base()).toMatchObject({ page: "old", key: "old" });
  });
});

describe("a fragment", () => {
  it("adds an entry of the same page, which Back only scrolls", async () => {
    const { pages, hops, pops } = layered();
    pages.name();
    const { page, key } = pages.base();
    await jumpTo("#end");
    expect(pages.base()).toMatchObject({ page, url: resolved("/list/#end") });
    expect(pages.base().key).not.toBe(key);
    expect(hops).toEqual([[key, true]]);
    const { key: last } = pages.base();
    await traverse(-1);
    expect([bar(), pages.base().key, pops]).toEqual(["/list/", key, []]);
    expect(hops).toEqual([
      [key, true],
      [last, false],
    ]);
    expect(events).toEqual([]);
  });

  it("adds one without a name where the runtime wrote none", async () => {
    const { pages, pops } = layered();
    await jumpTo("#end");
    expect(history.state ?? null).toBeNull();
    expect(pages.current().url).toBe(resolved("/list/#end"));
    await traverse(-1);
    expect([bar(), pops]).toEqual(["/list/", []]);
  });

  it("of a layer scrolls no page under it", async () => {
    const { pages, hops } = layered();
    const el = layer(pages, "/photo/");
    await jumpTo("#c2");
    expect([el.isConnected, hops]).toEqual([true, []]);
  });
});

describe("a write the browser refuses", () => {
  const refusing = (...refused: ("push" | "replace")[]): HistoryAdapter => ({
    ...defaultHistory(),
    ...Object.fromEntries(
      refused.map((name) => [
        name,
        () => {
          throw new Error("rate limit");
        },
      ]),
    ),
  });
  const errors = () =>
    fired("partial:error").map(({ kind, op, error }) => [
      kind,
      op,
      (error as Error).message,
    ]);

  it.each<["push" | "replace", ("push" | "replace")[]]>([
    ["push", ["push"]],
    ["push", ["push", "replace"]],
    ["replace", ["replace"]],
  ])("is told once for a %s, the address of the page right", (action, refused) => {
    const pages = start("/list/", { history: refusing(...refused) });
    pages.move(body, resolved("/list/?q=a"), action);
    expect(errors()).toEqual([["op", "url", "rate limit"]]);
    expect([bar(), pages.pathFor(body)]).toEqual(["/list/", "/list/?q=a"]);
    expect(fired("next:address")).toHaveLength(1);
  });

  it("leaves the page on its entry, a page view of the address it has", () => {
    const pages = start("/list/", { history: refusing("push") });
    pages.name();
    const { page, key } = pages.base();
    pages.move(body, resolved("/list/?q=a"), "push");
    expect(pages.base()).toMatchObject({ page, key });
    expect(navigated()).toEqual([["/list/?q=a", "push"]]);
  });

  it("leaves a layer out of the history", () => {
    const pages = start("/list/", { history: refusing("push") });
    const el = layer(pages, "/photo/");
    expect([pages.over(), pages.pathFor(el), pages.hostPathFor(el)]).toEqual([
      false,
      "/photo/",
      "/list/",
    ]);
    close(pages, el);
    expect(errors()).toHaveLength(1);
  });
});

describe("the history an application configures", () => {
  it.each(["url", "state", "push", "replace", "listen"])(
    "is refused without its %s",
    (name) => {
      const pages = start();
      const port = { ...memoryHistory(), [name]: undefined };
      expect(() => pages.configure({ history: port })).toThrow(TypeError);
      pages.move(body, resolved("/list/?q=a"), "push");
      expect(bar()).toBe("/list/?q=a");
    },
  );

  it("stays as it is without one", () => {
    const pages = start();
    pages.configure({});
    pages.move(body, resolved("/list/?q=a"), "push");
    expect(bar()).toBe("/list/?q=a");
  });

  it("leaves the page its head", () => {
    const { pages } = layered();
    const el = layer(pages, "/pick/", true);
    pages.head({ title: "Pick" }, el);
    pages.configure({ history: memoryHistory() });
    close(pages, el);
    expect(document.title).toBe("List");
  });

  it("is heard by pages that listen to no history yet", () => {
    const pages = pagesOf();
    const port = memoryHistory(resolved("/shell/"));
    pages.configure({ history: port });
    pages.move(body, resolved("/shell/?q=a"), "push");
    port.go(-1);
    expect(pages.base(true).url).toBe(resolved("/shell/"));
  });

  it("may answer a relative address", () => {
    const { pages } = layered();
    pages.configure({ history: memoryHistory("/shell/?q=a") });
    expect(pages.current()).toMatchObject({
      url: resolved("/shell/?q=a"),
      path: "/shell/?q=a",
    });
    pages.move(body, resolved("/shell/?q=b"), "push");
    expect(pages.link(body, "?q=c")).toBe(resolved("/shell/?q=c"));
  });

  it("takes the place of the one of the browser", async () => {
    const { pages, hops, pops } = layered();
    const port = memoryHistory(resolved("/shell/"));
    pages.configure({ history: port });
    pages.begin()();
    expect(events).toEqual([]);
    expect(pages.current().path).toBe("/shell/");
    const el = layer(pages, "/photo/");
    pages.move(el, resolved("/photo/?size=2"), "replace");
    expect(port.urls()).toEqual([resolved("/shell/"), resolved("/photo/?size=2")]);
    expect(bar()).toBe("/list/");
    port.go(-1);
    expect([el.isConnected, pages.current().path]).toEqual([false, "/shell/"]);
    // The moves of the browser are heard by no page any more.
    hops.length = 0;
    history.pushState(null, "", "/list/#x");
    await traverse(-1);
    history.pushState(null, "", "/elsewhere/");
    history.pushState(null, "", "/elsewhere/2/");
    await traverse(-1);
    expect([pages.current().path, hops, pops]).toEqual(["/shell/", [], []]);
  });
});

describe("a lookup", () => {
  it("searches the page that asks, then the layers down, the base page last", () => {
    const { pages } = layered();
    const zone = '<p data-next-zone="a"></p>';
    body.innerHTML = zone;
    const [lower, upper] = [layer(pages, "/one/"), layer(pages)];
    lower.innerHTML = upper.innerHTML = zone;
    const where = (el: Element | null): Element | null =>
      el && (el.closest(LAYER) ?? body);
    expect(where(pages.zone("a"))).toBe(upper);
    expect(where(pages.zone("a", lower))).toBe(lower);
    expect(where(pages.zone("a", body, true))).toBe(body);
    lower.innerHTML = "";
    expect(pages.zone("a", lower, true)).toBeNull();
    expect(where(pages.find("p", lower))).toBe(upper);
    upper.innerHTML = "";
    expect(where(pages.find("p", lower))).toBe(body);
    expect(pages.find("p.none")).toBeNull();
  });

  it("by an address finds the top page that shows it", () => {
    const { pages } = layered();
    const el = layer(pages, "/list/");
    expect(pages.showing("/list/")).toBe(el);
    close(pages, el);
    expect(pages.showing("/list/#row")).toBe(body);
    expect(pages.showing("/other/")).toBeUndefined();
  });

  it("resolves an address on the page of its element", () => {
    const { pages } = layered("/list/?q=a#top");
    const el = layer(pages, "/photo/");
    const link = document.createElement("a");
    link.setAttribute("href", "?size=2");
    el.append(link);
    expect(pages.link(link)).toBe(resolved("/photo/?size=2"));
    expect(pages.link(link, "next/")).toBe(resolved("/photo/next/"));
    body.append(link);
    expect(pages.link(link)).toBe(resolved("/list/?size=2"));
    expect(pages.link(body)).toBe(resolved("/list/?q=a#top"));
    expect(pages.link(link, "")).toBe(resolved("/list/?q=a#top"));
    expect(pages.link(link, "https://[")).toBeUndefined();
    document.head.innerHTML = '<base href="/docs/">';
    expect(pages.link(link, "next/")).toBe(`${location.origin}/docs/next/`);
    expect(pages.link(link, "")).toBe(resolved("/list/?q=a#top"));
  });

  it("resolves an address no element has on the top page", () => {
    const { pages } = layered();
    layer(pages, "/photo/");
    layer(pages);
    expect(pages.link(undefined, "?size=2")).toBe(resolved("/photo/?size=2"));
    expect(pages.link(undefined)).toBe(resolved("/photo/"));
  });

  it.each([
    ["ssh/", "/a/1/ssh/"],
    ["../b/", "/a/b/"],
    ["?q=1", "/a/1/?q=1"],
    ["#top", "/a/1/#top"],
    ["/abs/", "/abs/"],
    ["//evil.example/x", "//evil.example/x"],
    ["ssh/?t=1#top", "/a/1/ssh/?t=1#top"],
  ])("keeps %j of a caller on this origin, as %j from /a/1/", (url, path) => {
    const pages = start("/a/1/");
    expect(pages.link(body, url, true)).toBe(`${location.origin}${path}`);
  });

  it("keeps a page on a path with two slashes on this origin", () => {
    const pages = start(`${location.origin}//attacker.example/x/`);
    expect(pages.link(body, "y", true)).toBe(
      `${location.origin}//attacker.example/x/y`,
    );
  });

  it.each([
    ["", "//shop.example/cart/", `${location.protocol}//shop.example/cart/`],
    ["<base target=_top>", "next/", `${location.origin}/a/1/next/`],
    ['<base href="https://cdn.example/docs/">', "/abs/", "https://cdn.example/abs/"],
    [
      '<base href="https://cdn.example/docs/">',
      "next/",
      "https://cdn.example/docs/next/",
    ],
  ])("under %j resolves %j of markup as the browser does", (head, raw, url) => {
    const pages = start("/a/1/");
    document.head.innerHTML = head;
    expect(pages.link(body, raw)).toBe(url);
    document.head.innerHTML = "";
  });

  it.each([true, false])(
    "leaves another origin to its consumer, spelled %s",
    (spelled) => {
      const url = "https://elsewhere.example/a/#x";
      const pages = start();
      expect(pages.link(body, url, spelled)).toBe(url);
      expect(pages.link(body, "https://[::1", spelled)).toBeUndefined();
    },
  );
});

describe("the head of the document", () => {
  const tags = () => ({
    title: document.title,
    description: document.querySelector("[name=description]")?.getAttribute("content"),
  });

  it("is that of the pages from the bottom up, each tag by the top one that sets it", () => {
    const { pages } = layered();
    pages.head({ title: "List", description: "all" });
    const el = layer(pages, "/photo/");
    pages.head({ title: "Photo" }, el);
    expect(tags()).toEqual({ title: "Photo", description: "all" });
    pages.head({ title: "List (3)", description: "new" }, body);
    expect(tags()).toEqual({ title: "Photo", description: "new" });
    expect(pages.tags()).toMatchObject({ title: "List (3)", description: "new" });
    close(pages, el);
    expect(tags()).toEqual({ title: "List (3)", description: "new" });
  });

  it("without a page belongs to the top one", () => {
    const { pages } = layered();
    const el = layer(pages, "/pick/");
    pages.head({ title: "Pick" });
    expect(document.title).toBe("Pick");
    close(pages, el);
    expect(document.title).toBe("List");
  });

  it("takes what a script writes as of the page on top", () => {
    const { pages } = layered();
    document.title = "List (1)";
    const el = layer(pages, "/photo/");
    document.title = "Photo (1)";
    pages.head({ description: "new" }, body);
    expect(tags()).toEqual({ title: "Photo (1)", description: "new" });
    close(pages, el);
    expect(document.title).toBe("List (1)");
  });

  it("gives the host its canonical address back as the layer closes", () => {
    document.head.innerHTML +=
      '<link rel="canonical" href="https://example.com/list/">';
    const { pages } = layered();
    const el = layer(pages, "/photo/");
    pages.head({ canonical: "https://example.com/photo/" }, el);
    close(pages, el);
    const link = document.querySelector("[rel=canonical]")!;
    expect(link.getAttribute("href")).toBe("https://example.com/list/");
  });

  it("goes over to the page that lands until its own tags come", () => {
    const pages = start();
    pages.head({ robots: "noindex" });
    pages.land("push", resolved("/next/"));
    expect(pages.tags()).toMatchObject({ title: "List", robots: "noindex" });
  });
});

describe("an envelope", () => {
  const envelope = (...ops: unknown[]) => ({ version: "v1", ops });
  const title = (text: string) => ({ op: "meta", title: text });
  const url = (href: string, action = "push") => ({ op: "url", href, action });

  // A screen with an applier, whose writes come with the title they were made under.
  function screen() {
    const writes: [string, string, string][] = [];
    const port = defaultHistory();
    const noted =
      (name: "push" | "replace"): HistoryAdapter["push"] =>
      (state, href) => {
        writes.push([name, pageKey(href, document), document.title]);
        port[name](state, href);
      };
    history.replaceState(null, "", "/list/");
    const made = screenOf({
      dispatch,
      history: { ...port, push: noted("push"), replace: noted("replace") },
    });
    ends.push(made.install());
    made.pages.name();
    writes.length = 0;
    const applier = applierOf({
      dispatch,
      layers: () => made.layers,
      pages: made.pages,
    });
    return { ...made, applier, writes };
  }

  it.each([
    ["a title ahead of the address", [title("Page 2"), url("/list/?page=2")]],
    ["an address ahead of the title", [url("/list/?page=2"), title("Page 2")]],
  ])("with %s leaves the old title to the entry it leaves", (_name, ops) => {
    const { applier, writes } = screen();
    applier.apply(envelope(...ops));
    expect(writes).toEqual([["push", "/list/?page=2", "List"]]);
    expect(document.title).toBe("Page 2");
    expect(fired("next:navigated")).toEqual([
      {
        url: resolved("/list/?page=2"),
        path: "/list/?page=2",
        title: "Page 2",
        action: "push",
      },
    ]);
  });

  it("is announced once, past partial:applied", () => {
    const { applier } = screen();
    applier.apply(
      envelope(url("/list/?page=2"), url("/list/?page=2&sort=new", "replace")),
    );
    expect(navigated()).toEqual([["/list/?page=2&sort=new", "push"]]);
    const names = events.map(([name]) => name);
    expect(names.indexOf("partial:applied")).toBeLessThan(
      names.indexOf("next:navigated"),
    );
  });

  it("with a title alone has no history action, and the same title is none", () => {
    const { applier } = screen();
    applier.apply(envelope(title("  List ")));
    expect(navigated()).toEqual([]);
    applier.apply(envelope(title("List (3)")));
    expect(navigated()).toEqual([["/list/", "none"]]);
  });

  it.each([
    ["a title ahead of the close", [title("Saved"), { op: "layer.close", result: 1 }]],
    ["the close ahead of a title", [{ op: "layer.close", result: 1 }, title("Saved")]],
  ])("with %s gives the host the title in one event", async (_name, ops) => {
    const { applier, layers } = screen();
    await layers.open(null, "/photo/", "photo");
    events.length = 0;
    applier.apply(envelope(...ops));
    expect([layers.size(), document.title]).toEqual([0, "Saved"]);
    expect(navigated()).toEqual([["/list/", "replace"]]);
  });

  it.each([
    ["a title alone, which goes with the layer", [title("Sure?")], ["Sure?", "List"]],
    [
      "a title beside a move, which is of the page that moves",
      [title("Page 2"), url("/list/?page=2")],
      ["Page 2", "Page 2"],
    ],
  ])("brings a layer without an address %s", async (_name, ops, titles) => {
    const { applier, layers } = screen();
    await layers.open(null);
    applier.apply(envelope(...ops));
    const shown = document.title;
    layers.close({ dismiss: true });
    expect([shown, document.title]).toEqual(titles);
  });

  it("moves the next address after one that failed as it landed", () => {
    const { applier, pages } = screen();
    const land = (): void => {
      throw new Error("broken");
    };
    expect(() => applier.apply(envelope(), { land })).toThrow("broken");
    pages.move(body, resolved("/next/"), "push");
    expect(navigated()).toEqual([["/next/", "push"]]);
  });

  it("writes the tags it names and leaves the social ones alone", () => {
    document.head.innerHTML +=
      '<meta name="description" content="old"><meta property="og:title" content="social">';
    const { applier } = screen();
    const content = (selector: string, name = "content"): (string | null)[] =>
      [...document.querySelectorAll(selector)].map((el) => el.getAttribute(name));
    applier.apply(
      envelope({
        op: "meta",
        title: "  Board\n\t 7  ",
        description: "new",
        canonical: "https://example.com/7/",
        robots: "noindex, nofollow",
      }),
    );
    expect(document.head.querySelector("title")!.textContent).toBe("Board 7");
    expect(content("[name=description]")).toEqual(["new"]);
    expect(content("[rel=canonical]", "href")).toEqual(["https://example.com/7/"]);
    expect(content("[name=robots]")).toEqual(["noindex, nofollow"]);
    applier.apply(envelope({ op: "meta", title: null, description: null }));
    expect(document.head.querySelector("title")).toBeNull();
    expect(content("[name=description]")).toEqual([]);
    expect(content("[name=robots]")).toEqual(["noindex, nofollow"]);
    expect(content("[property='og:title']")).toEqual(["social"]);
  });

  it("gives its page the address ahead of its ops", () => {
    const { applier, pages } = screen();
    const seen: string[] = [];
    applier.defineOp("read", () => void seen.push(pages.pathFor(body)));
    const land = (): void => pages.land("push", resolved("/next/"));
    applier.apply(envelope({ op: "read" }), { land });
    expect(seen).toEqual(["/next/"]);
  });
});

it("moves the page of a filter, which it announces as a replace", () => {
  const pages = start("/catalog/");
  body.innerHTML =
    '<form data-next-target="results"><input name="q" value="dun"></form>';
  const fetch = vi.fn();
  ends.push(formsOf({ fetch, abort: () => undefined, pages }).install(document));
  submit(document.querySelector("form")!);
  expect(bar()).toBe("/catalog/?q=dun");
  expect(navigated()).toEqual([["/catalog/?q=dun", "replace"]]);
});
