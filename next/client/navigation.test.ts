import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Applier, HistoryAdapter } from "./apply";
import { createLayers } from "./layers";
import type { PopStateAdapter } from "./layers";
import { createPartial } from "./partial";
import type { Runtime } from "./partial";
import { CONTENT_TYPE, markBusy, pageKey, pageOf } from "./protocol";
import { createStack } from "./stack";
import type { Stack } from "./stack";
import type { Navigation } from "./navigation";
import {
  applierOf,
  chunkModules,
  landed,
  navigationOf,
  resolved,
  triggersOf,
} from "./test-doubles";

interface Dispatched {
  event: string;
  detail: Record<string, unknown>;
}

function envelope(ops: unknown[]): Record<string, unknown> {
  return { version: "v1", ops, assets: [], form: null };
}

// window.history underneath, with the title each write happened under.
function recordingHistory() {
  const writes: { action: string; href: string; title: string }[] = [];
  const history: HistoryAdapter = {
    push(href) {
      writes.push({ action: "push", href, title: document.title });
      window.history.pushState(null, "", href);
    },
    replace(href) {
      writes.push({ action: "replace", href, title: document.title });
      window.history.replaceState(null, "", href);
    },
  };
  return { history, writes };
}

function manualPopstate() {
  let handler: (() => void) | undefined;
  const popstate: PopStateAdapter = {
    listen(h) {
      handler = h;
      return () => {
        handler = undefined;
      };
    },
  };
  return { popstate, back: () => handler?.() };
}

describe("the commit phase", () => {
  let dispatched: Dispatched[];
  let writes: { action: string; href: string; title: string }[];
  let navigation: Navigation;
  let layers: Stack;
  let applier: Applier;
  let back: () => void;
  let order: string[];
  let reloads: number;

  beforeEach(() => {
    document.body.innerHTML = "";
    document.head.innerHTML = "<title>Feed</title>";
    window.history.replaceState(null, "", "/feed/");
    dispatched = [];
    order = [];
    reloads = 0;
    const recording = recordingHistory();
    writes = recording.writes;
    const dispatch = (event: string, detail: Record<string, unknown>): void => {
      dispatched.push({ event, detail });
      order.push(event);
    };
    navigation = navigationOf({
      dispatch,
      document,
      history: recording.history,
      reload: () => void (reloads += 1),
    });
    const manual = manualPopstate();
    back = manual.back;
    layers = createStack({
      dispatch,
      chunk: landed(createLayers),
      build: (factory) =>
        factory({
          dispatch,
          fetch: async (request) =>
            void applier.apply(
              envelope([
                {
                  op: "morph",
                  target: { zone: request.zone },
                  html: `<div data-next-zone="${request.zone}">body</div>`,
                },
                { op: "meta", title: "Photo" },
              ]),
              {
                owner: new URL(request.url, location.href).pathname,
                page: pageOf(request.from),
              },
            ),
          refresh: () => undefined,
          document,
          dialog: { open: () => () => undefined },
          navigation,
          mark: markBusy,
        }),
      popped: () => navigation.popped(() => undefined),
      navigate: () => undefined,
    });
    layers.install(document, manual.popstate);
    applier = applierOf({
      dispatch,
      mergeContext: () => undefined,
      document,
      layers: () => layers,
      navigation: () => navigation,
    });
  });

  afterEach(() => {
    layers._reset();
    window.history.replaceState(null, "", "/");
  });

  function navigated(): Record<string, unknown>[] {
    return dispatched.filter((d) => d.event === "next:navigated").map((d) => d.detail);
  }

  it("a url op after meta writes the entry before the new title lands", () => {
    applier.apply(
      envelope([
        { op: "meta", title: "Page 2" },
        { op: "url", href: "/feed/?page=2" },
      ]),
    );
    expect(writes).toEqual([
      { action: "push", href: resolved("/feed/?page=2"), title: "Feed" },
    ]);
    expect(document.title).toBe("Page 2");
  });

  it("a url op before meta gives the same order all the same", () => {
    applier.apply(
      envelope([
        { op: "url", href: "/feed/?page=2" },
        { op: "meta", title: "Page 2" },
      ]),
    );
    expect(writes).toEqual([
      { action: "push", href: resolved("/feed/?page=2"), title: "Feed" },
    ]);
    expect(document.title).toBe("Page 2");
  });

  it("the entry left behind keeps its own title in the Back menu", () => {
    // A browser freezes the leaving entry's title at the push and titles the new
    // one from whatever the document says afterwards.
    const entries: { href: string; title: string }[] = [
      { href: "/feed/", title: document.title },
    ];
    const session = navigationOf({
      dispatch: () => undefined,
      history: {
        push(href) {
          entries[entries.length - 1]!.title = document.title;
          entries.push({ href, title: "" });
        },
        replace: () => undefined,
      },
    });
    const local = applierOf({
      dispatch: () => undefined,
      mergeContext: () => undefined,
      navigation: () => session,
    });
    local.apply(
      envelope([
        { op: "meta", title: "Page 2" },
        { op: "url", href: "/feed/?page=2" },
      ]),
    );
    entries[entries.length - 1]!.title = document.title;
    expect(entries).toEqual([
      { href: "/feed/", title: "Feed" },
      { href: resolved("/feed/?page=2"), title: "Page 2" },
    ]);
  });

  it("announces one navigation per envelope, after partial:applied", () => {
    applier.apply(
      envelope([
        { op: "url", href: "/feed/?page=2" },
        { op: "meta", title: "Page 2" },
        { op: "url", href: "/feed/?page=2&sort=new", action: "replace" },
      ]),
    );
    expect(navigated()).toEqual([
      {
        url: `${location.origin}/feed/?page=2&sort=new`,
        path: "/feed/?page=2&sort=new",
        title: "Page 2",
        action: "push",
      },
    ]);
    expect(order.indexOf("partial:applied")).toBeLessThan(
      order.indexOf("next:navigated"),
    );
  });

  it("an amended address writes the entry and announces no page view", () => {
    navigation.amend(resolved("/feed/?page=2"), "push");
    navigation.amend(resolved("/feed/?page=3"), "replace");
    expect(writes).toEqual([
      { action: "push", href: resolved("/feed/?page=2"), title: "Feed" },
      { action: "replace", href: resolved("/feed/?page=3"), title: "Feed" },
    ]);
    expect(location.pathname + location.search).toBe("/feed/?page=3");
    expect(navigated()).toEqual([]);
  });

  it("a pop from an amended address is measured from that address", () => {
    navigation.amend(resolved("/feed/?page=2"), "push");
    window.history.replaceState(null, "", "/feed/");
    navigation.popped(() => "/feed/");
    expect(navigated()).toEqual([
      { url: `${location.origin}/feed/`, path: "/feed/", title: "Feed", action: "pop" },
    ]);
  });

  it("an address amended inside a commit leaves a title change to announce alone", () => {
    const commit = navigation.begin();
    navigation.amend(resolved("/feed/?page=2"), "replace");
    document.title = "Feed, page 2";
    commit.end();
    expect(navigated()).toEqual([
      {
        url: `${location.origin}/feed/?page=2`,
        path: "/feed/?page=2",
        title: "Feed, page 2",
        action: "none",
      },
    ]);
  });

  it("an address amended after a push leaves that push to announce", () => {
    const commit = navigation.begin();
    commit.write({ href: resolved("/feed/?page=2"), action: "push" });
    navigation.amend(resolved("/feed/?page=2&more=1"), "replace");
    commit.end();
    expect(navigated()).toEqual([
      {
        url: `${location.origin}/feed/?page=2&more=1`,
        path: "/feed/?page=2&more=1",
        title: "Feed",
        action: "push",
      },
    ]);
  });

  it("an address the browser refuses to write is reported and amends nothing", () => {
    const refusing = navigationOf({
      dispatch: (event, detail) => void dispatched.push({ event, detail }),
      document,
      history: {
        push() {
          throw new Error("rate limit");
        },
        replace: () => undefined,
      },
    });
    refusing.amend(resolved("/feed/?page=2"), "push");
    expect(location.pathname + location.search).toBe("/feed/");
    expect(dispatched.map((d) => d.event)).toEqual(["partial:error"]);
  });

  it("a title-only change is announced with no history action", () => {
    applier.apply(envelope([{ op: "meta", title: "Feed (3)" }]));
    expect(navigated()).toEqual([
      {
        url: `${location.origin}/feed/`,
        path: "/feed/",
        title: "Feed (3)",
        action: "none",
      },
    ]);
  });

  it("an envelope that moves neither the URL nor the title announces nothing", () => {
    applier.apply(envelope([{ op: "meta", title: "  Feed " }, { op: "toast" }]));
    expect(navigated()).toEqual([]);
  });

  it("[meta, layer.close] lands the meta on the host after the close, one event", async () => {
    await layers.open(null, "/photos/1/", "photo");
    dispatched.length = 0;
    applier.apply(
      envelope([
        { op: "meta", title: "Feed (saved)" },
        { op: "layer.close", result: 1 },
      ]),
    );
    expect(layers.size()).toBe(0);
    expect(document.title).toBe("Feed (saved)");
    expect(navigated()).toEqual([
      expect.objectContaining({
        path: "/feed/",
        title: "Feed (saved)",
        action: "replace",
      }),
    ]);
  });

  it("[layer.close, meta] gives the same title and the same single event", async () => {
    await layers.open(null, "/photos/1/", "photo");
    dispatched.length = 0;
    applier.apply(
      envelope([
        { op: "layer.close", result: 1 },
        { op: "meta", title: "Feed (saved)" },
      ]),
    );
    expect(document.title).toBe("Feed (saved)");
    expect(navigated()).toEqual([
      expect.objectContaining({ title: "Feed (saved)", action: "replace" }),
    ]);
  });

  it("a layer body writes its URL, then shows the layer's own title", async () => {
    await layers.open(null, "/photos/1/", "photo");
    expect(writes).toEqual([
      { action: "push", href: resolved("/photos/1/"), title: "Feed" },
    ]);
    expect(document.title).toBe("Photo");
    expect(navigated()).toEqual([
      expect.objectContaining({ path: "/photos/1/", action: "push" }),
    ]);
  });

  it("a Back past a url op reloads the page the bar shows, announcing nothing", () => {
    applier.apply(envelope([{ op: "url", href: "/feed/?page=2" }]));
    dispatched.length = 0;
    window.history.replaceState(null, "", "/feed/");
    back();
    expect(reloads).toBe(1);
    expect(navigated()).toEqual([]);
  });

  it("a Back that closes a layer is announced as a pop with no reload", async () => {
    await layers.open(null, "/photos/1/", "photo");
    dispatched.length = 0;
    window.history.replaceState(null, "", "/feed/");
    back();
    expect(layers.size()).toBe(0);
    expect(reloads).toBe(0);
    expect(navigated()).toEqual([
      expect.objectContaining({ path: "/feed/", action: "pop" }),
    ]);
  });

  it("a Back onto a zone-pushed entry is announced once with its own title", async () => {
    applier.apply(
      envelope([
        { op: "url", href: "/feed/?page=2" },
        { op: "meta", title: "Page 2" },
      ]),
    );
    await layers.open(null, "/photos/1/", "photo");
    dispatched.length = 0;
    window.history.replaceState(null, "", "/feed/?page=2");
    back();
    expect(reloads).toBe(0);
    expect(navigated()).toEqual([
      { url: location.href, path: "/feed/?page=2", title: "Page 2", action: "pop" },
    ]);
  });

  it("a Forward onto a layer that Back closed reloads its page", async () => {
    await layers.open(null, "/photos/1/", "photo");
    window.history.replaceState(null, "", "/feed/");
    back();
    dispatched.length = 0;
    window.history.replaceState(null, "", "/photos/1/");
    back();
    expect(reloads).toBe(1);
    expect(navigated()).toEqual([]);
  });

  it("a Back past the host of an open layer reloads the page it landed on", async () => {
    await layers.open(null, "/photos/1/", "photo");
    dispatched.length = 0;
    window.history.replaceState(null, "", "/inbox/");
    back();
    expect(layers.size()).toBe(0);
    expect(reloads).toBe(1);
    expect(navigated()).toEqual([]);
  });

  it("a Back that stops on an open layer leaves it and the page in place", async () => {
    await layers.open(null, "/photos/1/", "photo");
    window.history.replaceState(null, "", "/photos/1/#c2");
    back();
    expect(layers.size()).toBe(1);
    expect(reloads).toBe(0);
  });

  it("a Back away from a layer that pushed nothing reloads the page", async () => {
    await layers.open(null);
    window.history.replaceState(null, "", "/inbox/");
    back();
    expect(layers.size()).toBe(1);
    expect(reloads).toBe(1);
  });

  it("a fragment-only pop neither reloads nor announces", () => {
    window.history.replaceState(null, "", "/feed/#top");
    back();
    expect(reloads).toBe(0);
    expect(navigated()).toEqual([]);
  });

  it("a pop on a page only its scripts wrote history for keeps the page", () => {
    window.history.replaceState(null, "", "/feed/?tab=new");
    window.history.replaceState(null, "", "/feed/?tab=new#comments");
    back();
    expect(reloads).toBe(0);
  });

  it("a fragment pop inside an open commit keeps the page", () => {
    const commit = navigation.begin();
    commit.write({ href: resolved("/feed/?page=2"), action: "push" });
    window.history.replaceState(null, "", "/feed/?page=2#c2");
    back();
    commit.end();
    expect(reloads).toBe(0);
    expect(navigated()).toEqual([
      expect.objectContaining({ path: "/feed/?page=2", action: "push" }),
    ]);
  });

  it("a throwing push reports the url op and announces nothing", () => {
    const failing = navigationOf({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      history: {
        push: () => {
          throw new Error("rate limited");
        },
        replace: () => undefined,
      },
    });
    const local = applierOf({
      dispatch: () => undefined,
      mergeContext: () => undefined,
      navigation: () => failing,
    });
    local.apply(envelope([{ op: "url", href: "/elsewhere/" }]));
    expect(dispatched.find((d) => d.event === "partial:error")?.detail).toMatchObject({
      kind: "op",
      op: "url",
    });
    expect(navigated()).toEqual([]);
  });

  it("an external address change inside a commit is announced as a push", () => {
    const commit = navigation.begin();
    window.history.pushState(null, "", "/feed/elsewhere/");
    commit.end();
    expect(navigated()).toEqual([
      expect.objectContaining({
        path: "/feed/elsewhere/",
        action: "push",
      }),
    ]);
  });

  it("dropping a superseded hold leaves the newer one to announce", () => {
    const committed: string[] = [];
    const drop = navigation.hold("/photos/2/", resolved("/photos/2/"), () =>
      committed.push("old"),
    );
    const again = navigation.hold("/photos/2/", resolved("/photos/2/"), () =>
      committed.push("new"),
    );
    drop!();
    expect(location.pathname).toBe("/photos/2/");
    applier.apply(envelope([]), { owner: "/photos/2/" });
    expect(committed).toEqual(["new"]);
    again!();
  });

  it("a hold pushes at once and its drop rolls back, neither announced", () => {
    const drop = navigation.hold("/photos/2/", resolved("/photos/2/"), () => undefined);
    expect(location.pathname).toBe("/photos/2/");
    drop!();
    expect(location.pathname).toBe("/feed/");
    expect(writes.map((w) => w.action)).toEqual(["push", "replace"]);
    expect(navigated()).toEqual([]);
  });

  it("a drop inside an open commit leaves that commit nothing to announce", () => {
    const drop = navigation.hold("/photos/2/", resolved("/photos/2/"), () => undefined);
    const commit = navigation.begin();
    drop!();
    commit.end();
    expect(location.pathname).toBe("/feed/");
    expect(navigated()).toEqual([]);
  });

  it("a hold whose push the browser refuses holds nothing for its owner", () => {
    const refusing = navigationOf({
      dispatch: (event, detail) => void dispatched.push({ event, detail }),
      history: {
        push() {
          throw new Error("rate limit");
        },
        replace: () => undefined,
      },
    });
    const committed = vi.fn();
    expect(
      refusing.hold("/photos/2/", resolved("/photos/2/"), committed),
    ).toBeUndefined();
    const commit = refusing.begin();
    commit.claim("/photos/2/");
    commit.end();
    expect(committed).not.toHaveBeenCalled();
    expect(dispatched.map(({ event }) => event)).toEqual(["partial:error"]);
  });

  it("a drop rolls back to the fragment the page stood on", () => {
    window.history.replaceState(null, "", "/feed/?page=2#row-7");
    const drop = navigation.hold("/photos/2/", resolved("/photos/2/"), () => undefined);
    drop!();
    expect(location.pathname + location.search + location.hash).toBe(
      "/feed/?page=2#row-7",
    );
  });

  it("a drop after the bar moved on leaves it where it is", () => {
    const drop = navigation.hold("/photos/2/", resolved("/photos/2/"), () => undefined);
    window.history.replaceState(null, "", "/elsewhere/");
    drop!();
    expect(location.pathname).toBe("/elsewhere/");
  });

  it("current answers where the page stands", () => {
    expect(navigation.current()).toEqual({
      url: `${location.origin}/feed/`,
      path: "/feed/",
      title: "Feed",
    });
  });
});

describe("a filter submit replaces the URL through the navigation", () => {
  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("announces a url replace for the filtered page", () => {
    window.history.replaceState(null, "", "/catalog/");
    document.body.innerHTML =
      '<form data-next-target="results"><input name="q" data-next-trigger="input"></form>';
    const dispatched: Dispatched[] = [];
    const navigation = navigationOf({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
    });
    const triggers = triggersOf({
      fetch: () => undefined,
      abort: () => undefined,
      history: navigation.asHistory(),
      zones: chunkModules.zones,
      forms: chunkModules.forms,
    });
    const detach = triggers.install(document);
    const input = document.querySelector("input")!;
    input.value = "novel";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    detach();
    expect(dispatched.find((d) => d.event === "next:navigated")?.detail).toMatchObject({
      path: "/catalog/?q=novel",
      action: "replace",
    });
  });
});

describe("the origin of the forms on a page whose address moves", () => {
  const origins = () =>
    [...document.querySelectorAll<HTMLInputElement>("input")].map((el) => el.value);

  beforeEach(() => {
    window.history.replaceState(null, "", "/list/?q=a");
    document.body.innerHTML = ["/list/?q=a", "/list/?q=a&page=2", "/steps/1/"]
      .map(
        (origin) => `<input type="hidden" name="_next_form_origin" value="${origin}">`,
      )
      .join("");
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
    document.body.innerHTML = "";
  });

  it.each([
    [
      "a filter",
      (made: Navigation) => made.asHistory().replace(resolved("/list/?q=b")),
    ],
    ["a pager", (made: Navigation) => made.amend(resolved("/list/?q=b"), "push")],
  ])("follows %s for a form that rendered at the old address", (_case, move) => {
    move(navigationOf({ dispatch: () => undefined }));
    expect(origins()).toEqual(["/list/?q=b", "/list/?q=a&page=2", "/steps/1/"]);
  });

  it("stays when the address moves to another path", () => {
    navigationOf({ dispatch: () => undefined }).amend(resolved("/other/?q=b"), "push");
    expect(origins()[0]).toBe("/list/?q=a");
  });

  it("stays for a form whose own page is not the one the address moved to", () => {
    const pageUrl = vi.fn(() => "/list/?q=a");
    navigationOf({ dispatch: () => undefined, pageUrl }).amend(
      resolved("/list/?q=b"),
      "push",
    );
    expect(origins()[0]).toBe("/list/?q=a");
    expect(pageUrl).toHaveBeenCalledWith(document.querySelector("input"));
  });
});

describe("the origin of the forms on a page and in a layer over it", () => {
  let runtime: Runtime;
  let back: () => void;
  let sheet: string;

  const form = (id: string, origin: string): string =>
    `<form id="${id}"><input type="hidden" name="_next_form_origin" ` +
    `value="${origin}"></form>`;
  const FILTER =
    '<form action="/feed/" data-next-target="rows" data-next-trigger="change">' +
    '<input name="q" value="x"></form><div data-next-zone="rows"></div>';

  beforeEach(() => {
    window.history.replaceState(null, "", "/feed/");
    document.body.innerHTML = form("page", "/feed/");
    const manual = manualPopstate();
    back = manual.back;
    runtime = createPartial({
      ...chunkModules,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    runtime.partial._configure({
      document,
      navigate: () => undefined,
      reload: () => undefined,
      popstate: manual.popstate,
      dialog: {
        open: (dialog) => {
          dialog.setAttribute("open", "");
          return () => dialog.removeAttribute("open");
        },
      },
      fetch: (url, init) => {
        const zone = new Headers(init.headers).get("X-Next-Zone");
        const html = `<div data-next-zone="${zone}">${zone === "sheet" ? sheet : ""}</div>`;
        const response = new Response(
          JSON.stringify(envelope([{ op: "morph", target: { zone }, html }])),
          { headers: { "content-type": CONTENT_TYPE } },
        );
        Object.defineProperty(response, "url", { value: url });
        return Promise.resolve(response);
      },
    });
  });

  afterEach(() => {
    runtime.partial._reset();
    window.history.replaceState(null, "", "/");
  });

  // Open a layer on an address of the page's path, its form rendered at that address.
  function open(href: string): Promise<void> {
    sheet = FILTER + form("layer", href);
    return runtime.partial.layers.open(null, href, "sheet");
  }

  const originOf = (id: string): string =>
    document.querySelector<HTMLInputElement>(`#${id} input`)!.value;

  it("stays on the page as a layer opens and as Back closes it", async () => {
    await open("/feed/?item=1");
    expect(location.search).toBe("?item=1");
    expect(originOf("page")).toBe("/feed/");
    window.history.replaceState(null, "", "/feed/");
    back();
    expect(runtime.partial.layers.size()).toBe(0);
    expect(originOf("page")).toBe("/feed/");
  });

  it.each(["/feed/?item=1", "/feed/"])(
    "follows the filter of a layer on %s in that layer alone",
    async (href) => {
      await open(href);
      document
        .querySelector('dialog [name="q"]')!
        .dispatchEvent(new Event("change", { bubbles: true }));
      expect(location.pathname + location.search).toBe("/feed/?q=x");
      expect(originOf("layer")).toBe("/feed/?q=x");
      expect(originOf("page")).toBe("/feed/");
      runtime.partial.layers.close({ dismiss: true });
      expect(originOf("page")).toBe("/feed/");
    },
  );

  it("keeps the address a refresh of the layer asks for under a url op", async () => {
    await open("/feed/?item=1");
    runtime.partial.apply(envelope([{ op: "url", href: "/feed/?item=1&step=2" }]));
    expect(location.search).toBe("?item=1&step=2");
    const field = document.querySelector("#layer input")!;
    expect(originOf("layer")).toBe("/feed/?item=1");
    expect(originOf("layer")).toBe(runtime.partial.layers.urlFor(field));
  });
});

describe("the history view of the navigation", () => {
  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("announces a push written through it", () => {
    window.history.replaceState(null, "", "/a/");
    const dispatched: Dispatched[] = [];
    const navigation = navigationOf({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
    });
    navigation.asHistory().push(resolved("/b/"));
    expect(location.pathname).toBe("/b/");
    expect(dispatched[0]!.detail).toMatchObject({ path: "/b/", action: "push" });
  });
});

describe("the history entries the navigation writes", () => {
  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  function written() {
    const states: unknown[] = [];
    const history: HistoryAdapter = {
      push: (href, state) => {
        states.push(state);
        window.history.pushState(state, "", href);
      },
      replace: (href, state) => {
        states.push(state);
        window.history.replaceState(state, "", href);
      },
    };
    return { history, states };
  }

  it("stamps every entry with a fresh key and the kind of write", () => {
    const { history, states } = written();
    const navigation = navigationOf({ dispatch: () => undefined, history });
    navigation.asHistory().push(resolved("/a/"));
    navigation.asHistory().replace(resolved("/b/"));
    navigation.hold("/c/", resolved("/c/"), () => undefined);
    expect(states).toEqual([
      { next: 1, kind: "nav", key: expect.any(String) },
      { next: 1, kind: "nav", key: expect.any(String) },
      { next: 1, kind: "layer", key: expect.any(String) },
    ]);
    const keys = new Set(states.map((state) => (state as { key: string }).key));
    expect(keys.size).toBe(3);
    expect(window.history.state).toEqual(states[2]);
  });

  it("asks the last answerer for a pop no layer took", () => {
    const { history } = written();
    const dispatched: Dispatched[] = [];
    let reloads = 0;
    let answer: string | undefined = "/x/";
    const navigation = navigationOf({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      history,
      reload: () => (reloads += 1),
      answer: () => (answer === undefined ? undefined : [answer, () => undefined]),
    });
    navigation.asHistory().push(resolved("/a/"));
    dispatched.length = 0;
    window.history.replaceState(null, "", "/x/");
    navigation.popped(() => undefined);
    expect(reloads).toBe(0);
    expect(dispatched).toEqual([]);
    const commit = navigation.begin();
    commit.claim("/x/");
    commit.write({ href: resolved("/x/"), action: "replace" });
    commit.end();
    expect(dispatched).toEqual([
      expect.objectContaining({
        detail: expect.objectContaining({ path: "/x/", action: "pop" }),
      }),
    ]);
    answer = undefined;
    window.history.replaceState(null, "", "/y/");
    navigation.popped(() => undefined);
    expect(reloads).toBe(1);
    navigation.popped(() => "/y/");
    expect(reloads).toBe(1);
  });

  it("runs the second step of an answer once the pop is recorded, a write of it announced", () => {
    const { history } = written();
    const dispatched: Dispatched[] = [];
    const navigation = navigationOf({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      history,
      answer: () => [
        "/x/",
        () => navigation.asHistory().replace(resolved("/x/?restored=1")),
      ],
    });
    navigation.asHistory().push(resolved("/a/"));
    dispatched.length = 0;
    window.history.replaceState(null, "", "/x/");
    navigation.popped(() => undefined);
    expect(dispatched.map(({ detail }) => [detail.action, detail.path])).toEqual([
      ["replace", "/x/?restored=1"],
    ]);
  });

  it("runs no second step when a layer answers the pop or the answerer throws", () => {
    const { history } = written();
    const then = vi.fn();
    const answers: (() => [string, () => void])[] = [
      () => ["/x/", then],
      () => {
        throw new Error("no answer");
      },
    ];
    const navigation = navigationOf({
      dispatch: () => undefined,
      history,
      reload: () => undefined,
      answer: () => answers.shift()!(),
    });
    window.history.replaceState(null, "", "/x/");
    navigation.popped(() => "/x/");
    navigation.popped(() => undefined);
    expect(then).toHaveBeenCalledTimes(1);
    expect(() => navigation.popped(() => undefined)).toThrow("no answer");
    expect(then).toHaveBeenCalledTimes(1);
  });

  it("drops a taken pop that another move of the bar superseded", () => {
    const { history } = written();
    const dispatched: Dispatched[] = [];
    const navigation = navigationOf({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      history,
      answer: () => ["/x/", () => undefined],
    });
    navigation.asHistory().push(resolved("/a/"));
    window.history.replaceState(null, "", "/x/");
    navigation.popped(() => undefined);
    navigation.asHistory().push(resolved("/b/"));
    window.history.replaceState(null, "", "/x/");
    const commit = navigation.begin();
    commit.claim("/x/");
    commit.end();
    expect(dispatched.map(({ detail }) => detail.action)).toEqual(["push", "push"]);
  });
});

describe("pageKey", () => {
  it("keys a same-origin URL by path and search, a foreign one by itself", () => {
    expect(pageKey(`${location.origin}/a/?b=1#c`, document)).toBe("/a/?b=1");
    expect(pageKey("https://attacker.example/a/", document)).toBe(
      "https://attacker.example/a/",
    );
  });
});

describe("the meta op syncs the four head tags", () => {
  beforeEach(() => {
    document.head.innerHTML =
      "<title>Feed</title>" +
      '<meta name="description" content="old">' +
      '<meta property="og:title" content="social">';
  });

  function apply(op: Record<string, unknown>): void {
    applierOf({ dispatch: () => undefined, mergeContext: () => undefined }).apply(
      envelope([{ op: "meta", ...op }]),
    );
  }

  it("upserts description, canonical and robots and leaves social tags alone", () => {
    apply({
      title: "Board 7",
      description: "new",
      canonical: "https://example.com/board/7/",
      robots: "noindex, nofollow",
    });
    expect(document.title).toBe("Board 7");
    expect(document.querySelectorAll('meta[name="description"]')).toHaveLength(1);
    expect(
      document.querySelector('meta[name="description"]')!.getAttribute("content"),
    ).toBe("new");
    expect(document.querySelector('link[rel="canonical"]')!.getAttribute("href")).toBe(
      "https://example.com/board/7/",
    );
    expect(document.querySelector('meta[name="robots"]')!.getAttribute("content")).toBe(
      "noindex, nofollow",
    );
    expect(
      document.querySelector('meta[property="og:title"]')!.getAttribute("content"),
    ).toBe("social");
  });

  it("removes a tag named null and keeps one left out", () => {
    apply({ title: null, description: null, robots: null });
    expect(document.head.querySelector("title")).toBeNull();
    expect(document.querySelector('meta[name="description"]')).toBeNull();
    apply({ canonical: "https://example.com/" });
    expect(document.querySelector('link[rel="canonical"]')).not.toBeNull();
  });

  it("collapses whitespace in an incoming title", () => {
    apply({ title: "  Board\n\t 7  " });
    expect(document.head.querySelector("title")!.textContent).toBe("Board 7");
  });
});
