import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  onTestFinished,
  vi,
} from "vitest";
import { createDefer } from "./defer";
import { createHistory } from "./history";
import type { Pages } from "./pages";
import { createPartial } from "./partial";
import type { PartialAdapters, PartialSurface } from "./partial";
import { CONTENT_TYPE, entry } from "./protocol";
import { markBusy } from "./state";
import { createRouter } from "./router";
import type { Entry } from "./protocol";
import type { RouterHost } from "./router";
import { chunkModules, historyHost, pagesOf, resolved } from "./test-doubles";
import { jumpTo, traverse } from "./testing/session";

type Detail = Record<string, unknown>;

interface Options {
  page?: string;
  router?: Record<string, unknown>;
  layouts?: unknown;
  state?: unknown;
  context?: Detail;
  adapters?: PartialAdapters;
}

const SETTINGS = {
  scope: "all",
  snapshots: 10,
  intercept: "opt_in",
};

const SLOTTED =
  '<nav><a id="home" href="/">Home</a><a id="nav-b" href="/b/">B</a></nav>' +
  '<!--nx:s L1 S1--><main><h1>Home</h1><a id="b" href="/b/">B</a></main>' +
  "<!--/nx:s L1 S1-->";

const REGIONS =
  '<div data-next-scroll-region id="r1"></div>' +
  '<div data-next-scroll-region id="r2"></div>';

let listening: AbortController;
let surface: PartialSurface;
let calls: Headers[];
let scrolled: ReturnType<typeof vi.fn>;
// Report a change of the page height to the router of the case.
let grow: () => void = () => undefined;

beforeEach(() => {
  listening = new AbortController();
  calls = [];
  scrolled = vi.fn();
  history.replaceState(null, "", "/");
  document.title = "Home";
  sessionStorage.clear();
  vi.stubGlobal("scrollTo", scrolled);
  Element.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  listening.abort();
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

function envelope(html = "<main><h1>B</h1></main>", href = "/b/", extra: Detail = {}) {
  return {
    version: "",
    ops: [
      { op: "morph", target: { slot: "L1" }, html },
      { op: "url", action: "push", href },
      { op: "meta", title: `Page ${href}` },
    ],
    layouts: [["L1", "D1", null]],
    ...extra,
  };
}

function answer(body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    headers: { "content-type": CONTENT_TYPE, ...headers },
  });
}

function serve(...replies: Response[]) {
  vi.stubGlobal(
    "fetch",
    vi.fn((_url: string, init: RequestInit) => {
      calls.push(new Headers(init.headers));
      return Promise.resolve(replies.shift() ?? answer(envelope()));
    }),
  );
}

function own(created: PartialSurface): PartialSurface {
  onTestFinished(() => created._reset());
  return created;
}

// The layouts block the router reads its chain from, none for a `null` chain.
function chained(layouts: unknown): void {
  document.head.querySelector("script[data-next-layouts]")?.remove();
  if (layouts === null) return;
  const block = document.createElement("script");
  block.type = "application/json";
  block.setAttribute("data-next-layouts", "");
  block.textContent = JSON.stringify(layouts);
  document.head.append(block);
}

function setup(options: Options = {}) {
  chained(options.layouts === undefined ? [["L1", "D1", "S1"]] : options.layouts);
  document.body.innerHTML = options.page ?? SLOTTED;
  if (options.state !== undefined) history.replaceState(options.state, "", "/");
  const context: Detail = {
    $router: options.router ?? SETTINGS,
    ...options.context,
  };
  const runtime = createPartial(
    {
      ...chunkModules,
      dispatch: () => undefined,
      mergeContext: (data) => Object.assign(context, data),
      context: () => context,
    },
    { reload: () => undefined, ...options.adapters },
  );
  surface = own(runtime.partial);
  const host: RouterHost = {
    listen: () => () => undefined,
    grown: (on, signal) => {
      grow = on;
      signal.addEventListener("abort", () => (grow = () => undefined));
    },
    jump: () => undefined,
  };
  const rested = vi.fn(runtime.kernel.rested);
  const router = createRouter(
    { ...runtime.kernel, rested, onReady: (listener) => listener() },
    host,
    { signal: listening.signal },
  );
  return { router, context, kernel: runtime.kernel, rested };
}

function settled(): Promise<void> {
  return new Promise((resolve) =>
    document.addEventListener("router:end", () => resolve(), { once: true }),
  );
}

function step(state: unknown, at: string): void {
  history.replaceState(state, "", at);
  window.dispatchEvent(new PopStateEvent("popstate", { state }));
}

async function pop(state: unknown, at = "/"): Promise<void> {
  step(state, at);
  await Promise.resolve();
}

function back(state: unknown, at = "/"): Promise<void> {
  const done = settled();
  step(state, at);
  return done;
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function heading(): string | null {
  return document.querySelector("main h1")?.textContent ?? null;
}

describe("snapshots", () => {
  it("restores a fresh snapshot of a popped entry without a request", async () => {
    const { router } = setup({ page: SLOTTED + REGIONS });
    serve(answer(envelope()));
    const home = history.state as Entry;
    vi.stubGlobal("scrollY", 420);
    document.getElementById("r1")!.scrollTop = 7;
    await router.visit("/b/");
    expect(heading()).toBe("B");
    expect(document.title).toBe("Page /b/");
    scrolled.mockClear();
    await pop(home);
    expect(heading()).toBe("Home");
    expect(document.title).toBe("Home");
    expect(scrolled).toHaveBeenCalledWith(0, 420);
    expect(scrolled).toHaveBeenCalledTimes(1);
    expect(calls).toHaveLength(1);
  });

  it("puts back what the user typed into the fields of a popped entry", async () => {
    const page =
      "<!--nx:s L1 S1--><main><h1>Home</h1>" +
      '<input id="q" value="server"><input id="c" type="checkbox">' +
      '<textarea id="t"></textarea>' +
      '<select id="s"><option>a</option><option>b</option></select>' +
      '<div data-next-persist="p"><input id="p"></div>' +
      "</main><!--/nx:s L1 S1-->";
    const { router } = setup({ page });
    serve(answer(envelope()));
    const home = history.state as Entry;
    const input = (id: string) => document.getElementById(id) as HTMLInputElement;
    const area = document.getElementById("t") as HTMLTextAreaElement;
    const select = document.getElementById("s") as HTMLSelectElement;
    input("q").value = "typed";
    input("c").checked = true;
    area.value = "notes";
    select.selectedIndex = 1;
    await router.visit("/b/");
    expect(heading()).toBe("B");
    await pop(home);
    expect(heading()).toBe("Home");
    expect(input("q").value).toBe("typed");
    expect(input("c").checked).toBe(true);
    expect((document.getElementById("t") as HTMLTextAreaElement).value).toBe("notes");
    expect((document.getElementById("s") as HTMLSelectElement).selectedIndex).toBe(1);
    expect(calls).toHaveLength(1);
  });

  it("carries no typed password into the snapshot it restores", async () => {
    const page =
      "<!--nx:s L1 S1--><main><h1>Home</h1>" +
      '<input id="u" name="u"><input id="p" type="password" name="p">' +
      "</main><!--/nx:s L1 S1-->";
    const { router } = setup({ page });
    serve(answer(envelope()));
    const home = history.state as Entry;
    const input = (id: string) => document.getElementById(id) as HTMLInputElement;
    input("u").value = "ada";
    input("p").value = "hunter";
    await router.visit("/b/");
    await pop(home);
    expect(heading()).toBe("Home");
    expect(input("u").value).toBe("ada");
    expect(input("p").value).toBe("");
    expect(input("p").hasAttribute("value")).toBe(false);
    expect(document.body.innerHTML).not.toContain("hunter");
  });

  it("revalidates a restored snapshot older than the prefetch lifetime", async () => {
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    const { router } = setup({ router: { ...SETTINGS, prefetch_ttl: 5 } });
    serve(answer(envelope()), answer(envelope("<main><h1>Fresh</h1></main>", "/")));
    const home = history.state as Entry;
    await router.visit("/b/");
    now += 5_000;
    const done = back(home);
    await Promise.resolve();
    expect(heading()).toBe("Home");
    await done;
    expect(heading()).toBe("Fresh");
    expect(calls).toHaveLength(2);
  });

  it("loads again a boundary whose fetch the visit cut off", async () => {
    const page =
      '<!--nx:s L1 S1--><main><h1>Home</h1><div id="w" data-next-boundary="w"' +
      ' data-next-token="tok" data-next-defer="load" data-next-state="idle">' +
      "<p>skeleton</p></div></main><!--/nx:s L1 S1-->";
    const { router, kernel } = setup({ page });
    const tokens: (string | null)[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((_url: string, init: RequestInit) => {
        const headers = new Headers(init.headers);
        calls.push(headers);
        if (!headers.has("X-Next-Boundary")) return Promise.resolve(answer(envelope()));
        tokens.push(headers.get("X-Next-Boundary"));
        return new Promise((_resolve, reject) =>
          init.signal?.addEventListener("abort", () =>
            reject(new DOMException("aborted", "AbortError")),
          ),
        );
      }),
    );
    createDefer(kernel, { signal: listening.signal });
    surface.ready();
    await vi.waitFor(() => expect(tokens).toHaveLength(1));
    const home = history.state as Entry;
    expect(document.getElementById("w")!.getAttribute("data-next-state")).toBe(
      "loading",
    );
    await router.visit("/b/");
    await pop(home);
    const restored = document.getElementById("w")!;
    expect(restored.textContent).toBe("skeleton");
    await vi.waitFor(() => expect(tokens).toEqual(["tok", "tok"]));
    expect(restored.getAttribute("aria-busy")).toBe("true");
  });

  it("watches again a visible boundary whose fetch the visit cut off", async () => {
    const page =
      '<!--nx:s L1 S1--><main><h1>Home</h1><div id="v" data-next-boundary="v"' +
      ' data-next-token="tok" data-next-defer="visible" data-next-state="idle">' +
      "</div></main><!--/nx:s L1 S1-->";
    const { router, kernel } = setup({ page });
    serve(answer(envelope()));
    const watch = vi.spyOn(kernel, "watch").mockImplementation(() => undefined);
    createDefer(kernel, { signal: listening.signal });
    const home = history.state as Entry;
    markBusy([document.getElementById("v")]);
    await router.visit("/b/");
    await pop(home);
    const restored = document.getElementById("v")!;
    expect(restored.getAttribute("data-next-state")).toBe("idle");
    expect(watch).toHaveBeenCalledWith(restored, expect.any(Function));
  });

  it("restores through the runtime the resting state of what a request held", async () => {
    const page =
      '<!--nx:s L1 S1--><main><h1>Home</h1><div id="w" data-next-state="error"' +
      ' data-next-error="incomplete"></div><div id="q" data-next-zone="q"></div>' +
      '<div id="u" data-next-busy aria-busy="true"></div></main><!--/nx:s L1 S1-->';
    const { router, rested } = setup({ page });
    serve(answer(envelope()));
    const home = history.state as Entry;
    const held = document.getElementById("w");
    markBusy([held, document.getElementById("q")], true);
    await router.visit("/b/");
    await pop(home);
    const boundary = document.getElementById("w")!;
    expect(boundary.getAttribute("data-next-state")).toBe("error");
    expect(boundary.getAttribute("data-next-error")).toBe("incomplete");
    const zone = document.getElementById("q")!;
    expect(zone.hasAttribute("data-next-busy")).toBe(false);
    expect(zone.hasAttribute("data-next-state")).toBe(false);
    expect(document.getElementById("u")!.hasAttribute("data-next-busy")).toBe(true);
    expect(rested).toHaveBeenCalledWith(held);
  });

  it("revalidates a snapshot its stream left a boundary loading in", async () => {
    const page =
      '<!--nx:s L1 S1--><main><h1>Home</h1><div id="s" data-next-boundary="s"' +
      ' data-next-state="loading" aria-busy="true"></div></main><!--/nx:s L1 S1-->';
    const { router } = setup({ page });
    serve(answer(envelope()), answer(envelope("<main><h1>Fresh</h1></main>", "/")));
    const home = history.state as Entry;
    await router.visit("/b/");
    const done = back(home);
    await Promise.resolve();
    expect(heading()).toBe("Home");
    await done;
    expect(heading()).toBe("Fresh");
    expect(calls).toHaveLength(2);
  });

  it("restores a style a script set from nodes, never parsing markup", async () => {
    const page =
      '<!--nx:s L1 S1--><main><h1>Home</h1><div id="chart"></div></main>' +
      "<!--/nx:s L1 S1-->";
    const { router } = setup({ page });
    serve(answer(envelope()));
    const home = history.state as Entry;
    document.getElementById("chart")!.style.width = "120px";
    await router.visit("/b/");
    const parsed = vi.spyOn(Element.prototype, "innerHTML", "set");
    const set = vi.spyOn(Element.prototype, "setAttribute");
    await pop(home);
    expect(document.getElementById("chart")!.style.width).toBe("120px");
    expect(parsed).not.toHaveBeenCalled();
    expect(set.mock.calls.filter(([name]) => name === "style")).toEqual([]);
  });

  it("fetches again a settled boundary that asks a snapshot not to keep it", async () => {
    const wrapper = (id: string, extra: string) =>
      `<div id="${id}" data-next-boundary="${id}" data-next-token="tok-${id}"` +
      ` data-next-defer="visible" data-next-state="ready"${extra}><p>drawn</p></div>`;
    const page =
      "<!--nx:s L1 S1--><main><h1>Home</h1>" +
      wrapper("chart", ' data-next-snapshot="off"') +
      wrapper("kept", "") +
      "</main><!--/nx:s L1 S1-->";
    const { router, kernel } = setup({ page });
    serve(answer(envelope()), answer({ version: "", ops: [] }));
    createDefer(kernel, { signal: listening.signal });
    const home = history.state as Entry;
    await router.visit("/b/");
    await pop(home);
    expect(document.getElementById("chart")!.textContent).toBe("drawn");
    await vi.waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1]!.get("X-Next-Boundary")).toBe("tok-chart");
  });

  it("pairs a busy slot root and the busy boundary inside it with their own states", async () => {
    const page =
      '<!--nx:s L1 S1--><div id="q" data-next-zone="q"><div id="w"' +
      ' data-next-boundary="w" data-next-state="idle"></div></div><!--/nx:s L1 S1-->';
    const { router } = setup({ page });
    serve(answer(envelope()));
    const home = history.state as Entry;
    markBusy([document.getElementById("q"), document.getElementById("w")], true);
    await router.visit("/b/");
    await pop(home);
    expect(document.getElementById("q")!.hasAttribute("data-next-state")).toBe(false);
    expect(document.getElementById("w")!.getAttribute("data-next-state")).toBe("idle");
  });

  it("keeps the style the page applied, never one a clone parses again", async () => {
    const page =
      '<!--nx:s L1 S1--><main><h1>Home</h1><div id="x" style="color: red"></div>' +
      "</main><!--/nx:s L1 S1-->";
    const { router } = setup({ page });
    serve(answer(envelope()));
    const home = history.state as Entry;
    Object.defineProperty(document.getElementById("x")!.style, "cssText", {
      get: () => "",
    });
    await router.visit("/b/");
    await pop(home);
    expect(document.getElementById("x")!.style.color).toBe("");
  });

  it("keeps the style attribute of an element outside the CSSOM as written", async () => {
    const { router } = setup();
    serve(answer(envelope()));
    const home = history.state as Entry;
    const item = document.createElementNS("urn:x", "item");
    item.setAttribute("style", "raw");
    document.querySelector("main")!.append(item);
    await router.visit("/b/");
    await pop(home);
    expect(
      document.querySelector("main")!.lastElementChild!.getAttribute("style"),
    ).toBe("raw");
  });

  it("fetches a boundary again once a restore queued behind a held apply lands", async () => {
    const page =
      '<!--nx:s L1 S1--><main><h1>Home</h1><div id="chart" data-next-boundary="chart"' +
      ' data-next-token="tok" data-next-defer="visible" data-next-state="ready"' +
      ' data-next-snapshot="off"></div></main><!--/nx:s L1 S1-->';
    const { router, kernel } = setup({ page });
    serve(answer(envelope()), answer({ version: "", ops: [] }));
    createDefer(kernel, { signal: listening.signal });
    const home = history.state as Entry;
    await router.visit("/b/");
    let release = (): void => undefined;
    document.addEventListener(
      "partial:before-apply",
      (event) =>
        (release = (event as CustomEvent<{ hold: () => () => void }>).detail.hold()),
      { once: true },
    );
    surface.apply({ version: "", ops: [] });
    await pop(home);
    expect(heading()).toBe("B");
    release();
    expect(heading()).toBe("Home");
    await vi.waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1]!.get("X-Next-Boundary")).toBe("tok");
  });

  it("revalidates a snapshot taken while a zone showed the loading UI of its reload", async () => {
    const page =
      '<!--nx:s L1 S1--><main><h1>Home</h1><div id="z" data-next-zone="z"' +
      ' data-next-reload="loading"><p>skeleton</p></div></main><!--/nx:s L1 S1-->';
    const { router } = setup({ page });
    serve(answer(envelope()), answer(envelope("<main><h1>Fresh</h1></main>", "/")));
    const home = history.state as Entry;
    markBusy([document.getElementById("z")]);
    await router.visit("/b/");
    const done = back(home);
    await Promise.resolve();
    expect(document.getElementById("z")!.hasAttribute("data-next-busy")).toBe(true);
    await done;
    expect(heading()).toBe("Fresh");
    expect(calls).toHaveLength(2);
  });

  it("keeps a stale copy busy, so it fetches nothing the fresh render replaces", async () => {
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    const page =
      '<!--nx:s L1 S1--><main><h1>Home</h1><div id="w" data-next-boundary="w"' +
      ' data-next-token="tok" data-next-defer="load" data-next-state="idle">' +
      "</div></main><!--/nx:s L1 S1-->";
    const { router, kernel } = setup({ page });
    serve(answer(envelope()), answer(envelope("<main><h1>Fresh</h1></main>", "/")));
    createDefer(kernel, { signal: listening.signal });
    const home = history.state as Entry;
    markBusy([document.getElementById("w")]);
    await router.visit("/b/");
    now += 30_000;
    const done = back(home);
    await Promise.resolve();
    expect(document.getElementById("w")!.getAttribute("data-next-state")).toBe(
      "loading",
    );
    await done;
    expect(heading()).toBe("Fresh");
    expect(calls.map((headers) => headers.get("X-Next-Boundary"))).toEqual([
      null,
      null,
    ]);
  });

  it("fetches nothing again for a snapshot older than the prefetch lifetime", async () => {
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    const page =
      '<!--nx:s L1 S1--><main><h1>Home</h1><div id="chart" data-next-boundary="chart"' +
      ' data-next-token="tok" data-next-defer="visible" data-next-state="ready"' +
      ' data-next-snapshot="off"></div></main><!--/nx:s L1 S1-->';
    const { router } = setup({ page, router: { ...SETTINGS, prefetch_ttl: 5 } });
    serve(answer(envelope()), answer(envelope("<main><h1>Fresh</h1></main>", "/")));
    const home = history.state as Entry;
    await router.visit("/b/");
    now += 5_000;
    await back(home);
    expect(heading()).toBe("Fresh");
    expect(calls.map((headers) => headers.get("X-Next-Boundary"))).toEqual([
      null,
      null,
    ]);
  });

  it("leaves a boundary to fetch again alone while no chunk serves the fetch", async () => {
    const page =
      '<!--nx:s L1 S1--><main><h1>Home</h1><div id="chart" data-next-boundary="chart"' +
      ' data-next-token="tok" data-next-state="ready" data-next-snapshot="off">' +
      "</div></main><!--/nx:s L1 S1-->";
    const { router } = setup({ page });
    serve(answer(envelope()));
    const home = history.state as Entry;
    await router.visit("/b/");
    await pop(home);
    expect(document.getElementById("chart")).not.toBeNull();
    expect(calls).toHaveLength(1);
  });

  it("restores the context the popped page ran with", async () => {
    const { router, context } = setup({ context: { user: "ann" } });
    serve(
      answer(
        envelope(undefined, "/b/", {
          ops: [
            ...envelope().ops,
            { op: "context", replace: true, data: { team: "red" } },
          ],
        }),
      ),
    );
    const home = history.state as Entry;
    await router.visit("/b/");
    expect(context).toMatchObject({ user: undefined, team: "red" });
    await pop(home);
    expect(context).toMatchObject({ user: "ann", team: undefined });
  });

  it("restores the entry it left on a pop when going forward again", async () => {
    const { router } = setup();
    serve(answer(envelope()));
    const home = history.state as Entry;
    await router.visit("/b/");
    const page = history.state as Entry;
    await pop(home);
    expect(heading()).toBe("Home");
    await pop(page, "/b/");
    expect(heading()).toBe("B");
    expect(calls).toHaveLength(1);
  });

  it("keeps the current layouts down to the slot and the snapshot's below it", async () => {
    const nested = SLOTTED.replace(
      "<h1>Home</h1>",
      "<!--nx:s L2 S2--><h1>Home</h1><!--/nx:s L2 S2-->",
    );
    const { router } = setup({
      page: nested,
      layouts: [
        ["L1", "D1", "S1"],
        ["L2", "D2", "S2"],
      ],
    });
    serve(
      answer(
        envelope("<main><!--nx:s L3 S9--><h1>B</h1><!--/nx:s L3 S9--></main>", "/b/", {
          layouts: [
            ["L1", "D1x", null],
            ["L3", "D3", "S9"],
          ],
        }),
      ),
      answer(envelope("<main><h1>C</h1></main>", "/c/")),
    );
    const home = history.state as Entry;
    await router.visit("/b/");
    await pop(home);
    expect(document.body.innerHTML).toContain("<!--nx:s L2 S2-->");
    await router.visit("/c/");
    expect(calls[1]!.get("X-Next-Layouts")).toBe("L1.D1x,L2.D2");
  });

  it("restores a body snapshot on a pop", async () => {
    const bodied = (html: string, href: string): Detail => ({
      version: "",
      ops: [
        { op: "morph", target: { body: true }, html },
        { op: "url", action: "push", href },
      ],
      layouts: [],
    });
    const { router } = setup({
      router: { scope: "all" },
      page: "<main><h1>Home</h1></main>",
      layouts: [],
    });
    serve(answer(bodied("<main><h1>B</h1></main>", "/b/")));
    const home = history.state as Entry;
    await router.visit("/b/");
    await pop(home);
    expect(heading()).toBe("Home");
  });

  it.each([
    ["the page refused one", { "X-Next-Router": "no_snapshot" }, {}],
    ["an answer cleared them", {}, { "X-Next-Router": "clear" }],
  ])("keeps no snapshot when %s", async (_name, first, second) => {
    const { router } = setup();
    serve(
      answer(envelope(), first),
      answer(envelope("<main><h1>C</h1></main>", "/c/"), second),
      answer(envelope("<main><h1>B</h1></main>", "/b/")),
    );
    await router.visit("/b/");
    const page = history.state as Entry;
    await router.visit("/c/");
    const done = back(page, "/b/");
    expect(heading()).toBe("C");
    await done;
    expect(heading()).toBe("B");
  });

  it("restores a popped entry but keeps none of the page that refused one", async () => {
    const { router } = setup();
    serve(
      answer(envelope(), { "X-Next-Router": "no_snapshot" }),
      answer(envelope("<main><h1>B</h1></main>", "/b/")),
    );
    const home = history.state as Entry;
    await router.visit("/b/");
    const page = history.state as Entry;
    await pop(home);
    expect(heading()).toBe("Home");
    const forward = back(page, "/b/");
    expect(heading()).toBe("Home");
    await forward;
    expect(heading()).toBe("B");
  });

  it("keeps no more snapshots than the payload allows", async () => {
    const { router } = setup({ router: { ...SETTINGS, snapshots: 1 } });
    serve(
      answer(envelope()),
      answer(envelope("<main><h1>C</h1></main>", "/c/")),
      answer(envelope("<main><h1>Home</h1></main>", "/")),
    );
    const home = history.state as Entry;
    await router.visit("/b/");
    await router.visit("/c/");
    const done = back(home);
    expect(heading()).toBe("C");
    await done;
  });

  it("requests a popped entry whose snapshot slot is no longer on screen", async () => {
    const { router } = setup();
    serve(
      answer(envelope()),
      answer({
        version: "",
        ops: [
          { op: "morph", target: { body: true }, html: "<main><h1>C</h1></main>" },
          { op: "url", action: "push", href: "/c/" },
        ],
        layouts: [["L2", "D2", "S2"]],
      }),
      answer(envelope("<main><h1>Home</h1></main>", "/")),
    );
    const home = history.state as Entry;
    await router.visit("/b/");
    await router.visit("/c/");
    const done = back(home);
    expect(heading()).toBe("C");
    await done;
    expect(calls[2]!.get("X-Next-Layouts")).toBe("L2.D2");
  });

  it("restores the page stylesheets a popped entry had on", async () => {
    const loadLink: PartialAdapters["loadLink"] = (url, _nonce, done) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = url;
      document.head.append(link);
      done(true);
    };
    const { router } = setup({ adapters: { loadLink } });
    document.head.innerHTML =
      '<link rel="stylesheet" href="/home.css" data-next-asset="page">' +
      '<link rel="stylesheet" href="/site.css">';
    const page = (url: string): Detail => ({
      assets: [{ kind: "css", url, load: "link", scope: "page" }],
    });
    serve(answer(envelope(undefined, "/b/", page("/b.css"))));
    const home = history.state as Entry;
    await router.visit("/b/");
    const sheet = (url: string): HTMLLinkElement =>
      document.head.querySelector(`link[href="${url}"]`)!;
    expect(sheet("/b.css").getAttribute("data-next-asset")).toBe("page");
    expect(sheet("/home.css").disabled).toBe(true);
    expect(sheet("/b.css").disabled).toBe(false);
    await pop(home);
    expect(sheet("/home.css").disabled).toBe(false);
    expect(sheet("/b.css").disabled).toBe(true);
    expect(sheet("/site.css").disabled).toBeFalsy();
    document.head.innerHTML = "";
  });

  it("declares no inner layout of a stale snapshot, so the slot renders whole", async () => {
    let now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    const nested = SLOTTED.replace(
      "<h1>Home</h1>",
      "<!--nx:s L2 S2--><h1>Home</h1><!--/nx:s L2 S2-->",
    );
    const { router } = setup({
      page: nested,
      layouts: [
        ["L1", "D1", "S1"],
        ["L2", "D2", "S2"],
      ],
    });
    serve(answer(envelope()), answer(envelope("<main><h1>Fresh</h1></main>", "/")));
    const home = history.state as Entry;
    await router.visit("/b/");
    now += 30_000;
    await back(home);
    expect(calls[1]!.get("X-Next-Layouts")).toBe("L1.D1");
  });

  it("fetches nothing again when the restore is vetoed", async () => {
    const main =
      '<main><h1>Home</h1><div id="chart" data-next-boundary="chart"' +
      ' data-next-token="tok" data-next-defer="visible" data-next-state="ready"' +
      ' data-next-snapshot="off"></div></main>';
    const { router, kernel } = setup({
      page: `<!--nx:s L1 S1-->${main}<!--/nx:s L1 S1-->`,
    });
    serve(answer(envelope(main)));
    createDefer(kernel, { signal: listening.signal });
    const home = history.state as Entry;
    await router.visit("/b/");
    document.addEventListener(
      "partial:before-apply",
      (event) => event.preventDefault(),
      {
        once: true,
      },
    );
    await pop(home);
    await wait(10);
    expect(calls).toHaveLength(1);
  });

  it("fetches no persisted boundary again, as it never left the page", async () => {
    const chart =
      '<div data-next-persist="chart" id="chart" data-next-boundary="chart"' +
      ' data-next-token="tok" data-next-state="ready" data-next-snapshot="off"></div>';
    const { router, kernel } = setup({
      page: SLOTTED.replace("<h1>Home</h1>", `<h1>Home</h1>${chart}`),
    });
    serve(answer(envelope(`<main><h1>B</h1>${chart}</main>`)));
    createDefer(kernel, { signal: listening.signal });
    const home = history.state as Entry;
    await router.visit("/b/");
    await pop(home);
    await wait(10);
    expect(document.getElementById("chart")).not.toBeNull();
    expect(calls).toHaveLength(1);
  });

  it("keeps a persisted element across the restore of a popped entry", async () => {
    const page = SLOTTED.replace(
      "<h1>Home</h1>",
      '<h1>Home</h1><video data-next-persist="player" id="v1"></video>',
    );
    const { router } = setup({ page });
    const player = document.getElementById("v1");
    const twin = '<main><h1>B</h1><video data-next-persist="player"></video></main>';
    serve(answer(envelope(twin)));
    const home = history.state as Entry;
    await router.visit("/b/");
    expect(document.querySelector("main video")).toBe(player);
    await pop(home);
    expect(document.querySelector("main video")).toBe(player);
    expect(document.querySelectorAll("video")).toHaveLength(1);
  });

  it("drops every snapshot on a page restored from the cache", async () => {
    const { router } = setup();
    serve(answer(envelope()), answer(envelope("<main><h1>Home</h1></main>", "/")));
    const home = history.state as Entry;
    await router.visit("/b/");
    window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: false }));
    window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
    const done = back(home);
    expect(heading()).toBe("B");
    await done;
  });
});

describe("scroll positions", () => {
  it("saves the scroll on pagehide under the entry on screen", () => {
    setup();
    const key = (history.state as Entry).key;
    vi.stubGlobal("scrollY", 75);
    window.dispatchEvent(new Event("pagehide"));
    expect(JSON.parse(sessionStorage.getItem("nx:scroll")!)).toEqual([[key, [75]]]);
  });

  // A browser drops what a page writes to the history as it reloads, so a read writes none.
  it.each([
    ["nobody has read", false],
    ["a listener reads as the page hides", true],
  ])("saves the scroll where a reload finds it, past a write %s", (_name, reads) => {
    const { kernel } = setup();
    const { key } = history.state as Entry;
    history.replaceState(history.state, "", "/?tab=2");
    vi.stubGlobal("scrollY", 75);
    if (reads) kernel.pages.pathFor();
    window.dispatchEvent(new Event("pagehide"));
    expect(JSON.parse(sessionStorage.getItem("nx:scroll")!)).toEqual([[key, [75]]]);
    expect((history.state as Entry).key).toBe(key);
  });

  it("restores the scroll of the entry it booted on", () => {
    sessionStorage.setItem("nx:scroll", JSON.stringify([["k9", [120, 30]]]));
    setup({ state: { next: 1, kind: "nav", key: "k9" }, page: SLOTTED + REGIONS });
    expect(scrolled).toHaveBeenCalledWith(0, 120);
    expect(document.getElementById("r1")!.scrollTop).toBe(30);
  });

  it.each([
    [2, ["b", "c"]],
    [0, []],
  ])("keeps no more positions than a snapshot bound of %i", (snapshots, kept) => {
    let key = "";
    const url = resolved("/");
    const pages: Pages = {
      ...pagesOf(),
      base: () => ({ url, page: key, key, paths: new Set(), head: {} }),
    };
    const keeper = createHistory(
      historyHost({ pages, settings: () => ({ snapshots }) }),
      { signal: listening.signal },
    );
    for (key of ["a", "b", "c"]) keeper.leave({ slot: "L1" });
    const saved = JSON.parse(sessionStorage.getItem("nx:scroll")!) as [string][];
    expect(saved.map(([key]) => key)).toEqual(kept);
  });

  async function shortPage(): Promise<ReturnType<typeof setup>["router"]> {
    sessionStorage.setItem("nx:scroll", JSON.stringify([["k1", [500]]]));
    const { router } = setup({ router: { scope: "all" } });
    serve(answer(envelope()), answer(envelope("<main><h1>X</h1></main>", "/x/")));
    await router.visit("/b/");
    scrolled.mockClear();
    await back({ next: 1, kind: "nav", key: "k1" }, "/x/");
    return router;
  }

  it("scrolls again as a page that was too short grows, until the scroll lands", async () => {
    await shortPage();
    expect(scrolled.mock.calls).toEqual([[0, 500]]);
    grow();
    expect(scrolled).toHaveBeenCalledTimes(2);
    vi.stubGlobal("scrollY", 500);
    grow();
    expect(scrolled).toHaveBeenCalledTimes(3);
    grow();
    expect(scrolled).toHaveBeenCalledTimes(3);
  });

  it.each(["wheel", "touchstart", "keydown", "mousedown"])(
    "leaves the scroll to a visitor whose %s came before the page grew",
    async (type) => {
      await shortPage();
      window.dispatchEvent(new Event(type));
      grow();
      expect(scrolled.mock.calls).toEqual([[0, 500]]);
    },
  );

  it("drops a scroll still waiting once another navigation starts", async () => {
    const router = await shortPage();
    const stopped = vi.fn();
    const waiting = grow;
    grow = stopped;
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(grow).not.toBe(stopped);
    expect(grow).not.toBe(waiting);
    scrolled.mockClear();
    grow();
    expect(scrolled).not.toHaveBeenCalled();
  });

  it("navigates when the session store is unreadable or refuses writes", async () => {
    sessionStorage.setItem("nx:scroll", "{");
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("full");
    });
    const { router } = setup({ state: { next: 1, kind: "nav", key: "k" } });
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(heading()).toBe("B");
  });
});

describe("an unreadable memo of foreign paths", () => {
  it("starts empty", async () => {
    sessionStorage.setItem("nx:foreign", "{");
    const { router } = setup();
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(heading()).toBe("B");
  });
});

describe("what the session store holds in another shape", () => {
  it.each(['{"/b/":1}', '"paths"', "7"])(
    "reads a memo of foreign paths holding %s as an empty one",
    (stored) => {
      sessionStorage.setItem("nx:foreign", stored);
      const history = createHistory(historyHost(), { signal: listening.signal });
      expect(history.foreign("/b/")).toBe(false);
    },
  );

  it("keeps the paths of a memo and drops its entries that are none", () => {
    sessionStorage.setItem("nx:foreign", '["/a/", 7, null, ["/b/"], "/c/"]');
    const history = createHistory(historyHost(), { signal: listening.signal });
    expect(["/a/", "/b/", "/c/", "7"].map((path) => history.foreign(path))).toEqual([
      true,
      false,
      true,
      false,
    ]);
    history.remember("/d/");
    expect(JSON.parse(sessionStorage.getItem("nx:foreign")!)).toEqual([
      "/a/",
      "/c/",
      "/d/",
    ]);
  });

  it.each([
    ["no list", '{"k1":[500]}'],
    ["a row that is no pair", '["k1", [["k1"]], [7, [500]]]'],
    ["offsets that are no numbers", '[["k1", "500"], ["k1", ["500"]], ["k1", [null]]]'],
  ])("restores no scroll from rows holding %s", (_name, stored) => {
    sessionStorage.setItem("nx:scroll", stored);
    window.history.replaceState(entry({ page: "k1", key: "k1" }), "");
    const history = createHistory(historyHost(), { signal: listening.signal });
    expect(history.place(true)).toBe(true);
    expect(scrolled).not.toHaveBeenCalled();
  });

  it("restores the scroll of a well-formed row beside rows that are none", () => {
    sessionStorage.setItem("nx:scroll", '[["k0", "x"], ["k1", [500]], 3]');
    window.history.replaceState(entry({ page: "k1", key: "k1" }), "");
    const pages = pagesOf();
    const history = createHistory(historyHost({ pages }), { signal: listening.signal });
    history.place();
    expect(scrolled).toHaveBeenCalledWith(0, 500);
    pages.land("push", resolved("/b/"));
    history.leave();
    expect(JSON.parse(sessionStorage.getItem("nx:scroll")!)).toEqual([
      ["k1", [500]],
      [pages.base().key, [0]],
    ]);
  });
});

describe("the scroll of an entry with a fragment", () => {
  const rows = (): unknown => JSON.parse(sessionStorage.getItem("nx:scroll") ?? "[]");
  const at = (y: number): void => void vi.stubGlobal("scrollY", y);

  function keep() {
    const pages = pagesOf({ hop: (from, fresh) => made.hop(from, fresh) });
    const made = createHistory(historyHost({ pages }), { signal: listening.signal });
    onTestFinished(pages.install());
    pages.name();
    return { pages, made, first: pages.base().key };
  }

  beforeEach(() => {
    document.body.innerHTML = '<h2 id="end">end</h2>';
    window.history.pushState(null, "", "/");
  });

  it("is read ahead of the jump, so one the browser scrolled first is not taken", async () => {
    const { pages, made, first } = keep();
    at(400);
    made.jump();
    at(3000);
    await jumpTo("#end");
    expect(rows()).toEqual([[first, [400]]]);
    at(2900);
    const last = pages.base().key;
    await traverse(-1);
    expect(rows()).toEqual([
      [first, [400]],
      [last, [2900]],
    ]);
    expect(scrolled).toHaveBeenLastCalledWith(0, 400);
  });

  it("is read as the browser moves where no press told of it", async () => {
    const { first } = keep();
    const into = vi.fn();
    document.getElementById("end")!.scrollIntoView = into;
    at(250);
    await jumpTo("#end");
    expect(rows()).toEqual([[first, [250]]]);
    expect(into).toHaveBeenCalledTimes(1);
    await traverse(-1);
    expect(scrolled).toHaveBeenLastCalledWith(0, 250);
  });

  it.each<[string, (pages: Pages) => void]>([
    [
      "a layer over it",
      (pages) => {
        document.body.innerHTML = '<dialog data-next-dialog="layer:1"></dialog>';
        pages.open(document.querySelector("dialog")!, resolved("/w/"));
      },
    ],
    // WebKit gives the state of the entry a Back goes to while the page is hiding.
    [
      "another entry in the history already",
      () =>
        window.history.replaceState(entry({ page: "other", key: "other" }), "", "/o/"),
    ],
    [
      "one without a name there, past a write nobody has read",
      () => window.history.replaceState(null, "", "/?tab=2"),
    ],
  ])("is saved under its own key with %s", (_name, cover) => {
    const { pages, first } = keep();
    at(250);
    cover(pages);
    window.dispatchEvent(new Event("pagehide"));
    expect(rows()).toEqual([[first, [250]]]);
  });

  it("stays as it is for a step that changes no entry", () => {
    const { pages, made } = keep();
    made.hop(pages.base().key);
    expect([rows(), scrolled.mock.calls]).toEqual([[], []]);
  });

  it("is read for one jump alone, not for a later step from the same entry", async () => {
    const { pages, made, first } = keep();
    at(400);
    made.jump();
    await jumpTo("#end");
    await traverse(-1);
    window.history.pushState(null, "", "/?tab=2");
    await traverse(-1);
    at(700);
    await traverse(1);
    expect(pages.pathFor()).toBe("/?tab=2");
    expect(rows()).toContainEqual([first, [700]]);
    await traverse(-1);
    expect(scrolled).toHaveBeenLastCalledWith(0, 700);
  });

  it("is saved anew for a Forward after the jump", async () => {
    const { pages, made, first } = keep();
    at(400);
    made.jump();
    await jumpTo("#end");
    const last = pages.base().key;
    await traverse(-1);
    at(600);
    await traverse(1);
    expect(rows()).toEqual([
      [last, [400]],
      [first, [600]],
    ]);
  });

  it.each([true, false])(
    "stays over the entries a script wrote and none has left, read %s",
    async (read) => {
      const { pages } = keep();
      window.history.pushState(null, "", "/?tab=2");
      if (read) pages.current();
      at(600);
      for (const steps of [-1, 1]) await traverse(steps);
      expect(scrolled.mock.calls.filter(([, y]) => y !== 600)).toEqual([]);
    },
  );
});

describe("a page left and come back to", () => {
  const at = (y: number): void => void vi.stubGlobal("scrollY", y);
  const shown = () => [heading(), location.search + location.hash, calls.length];
  const PAGE = `${SLOTTED}<h2 id="end">end</h2>`;

  beforeEach(() => {
    window.history.pushState(null, "", "/");
  });

  it("has the scroll of its entry, also by Forward", async () => {
    const { router } = setup();
    serve(answer(envelope()));
    at(300);
    await router.visit("/b/");
    at(700);
    await traverse(-1);
    expect(heading()).toBe("Home");
    expect(scrolled).toHaveBeenLastCalledWith(0, 300);
    at(0);
    await traverse(1);
    expect(heading()).toBe("B");
    expect(scrolled).toHaveBeenLastCalledWith(0, 700);
  });

  it("is scrolled once its snapshot is on screen, however long something holds it", async () => {
    const { router } = setup();
    serve(answer(envelope()));
    at(900);
    await router.visit("/b/");
    let release!: () => void;
    const hold = (event: Event): void => {
      release = (event as CustomEvent<{ hold(): () => void }>).detail.hold();
    };
    document.addEventListener("partial:before-apply", hold, { once: true });
    scrolled.mockClear();
    await traverse(-1);
    expect([heading(), scrolled.mock.calls]).toEqual(["B", []]);
    release();
    expect([heading(), scrolled.mock.calls]).toEqual(["Home", [[0, 900]]]);
  });

  describe("while something holds its snapshot", () => {
    // Home, B and C, the visitor back from C with the snapshot of B held.
    async function held(body = "<main><h1>C</h1></main>") {
      const made = setup();
      serve(answer(envelope()), answer(envelope(body, "/c/")));
      await made.router.visit("/b/");
      await made.router.visit("/c/");
      const holds: (() => void)[] = [];
      const hold = (event: Event): void =>
        void holds.push((event as CustomEvent<{ hold(): () => void }>).detail.hold());
      document.addEventListener("partial:before-apply", hold, { once: true });
      await traverse(-1);
      expect([heading(), location.pathname]).toEqual(["C", "/b/"]);
      const release = async (): Promise<void> => {
        for (const go of holds) go();
        await wait(0);
      };
      return { ...made, release };
    }
    const settledAt = (kernel: ReturnType<typeof setup>["kernel"]) => [
      heading(),
      document.title,
      location.pathname,
      kernel.pages.pathFor(),
    ];

    it("stays as it is for a visitor who is back on it, and may be left again", async () => {
      const { router, kernel, release } = await held();
      await traverse(1);
      await release();
      expect(settledAt(kernel)).toEqual(["C", "Page /c/", "/c/", "/c/"]);
      // Its own snapshot is kept as it is left, the one that never landed has no say.
      serve(answer(envelope("<main><h1>D</h1></main>", "/d/")));
      await router.visit("/d/");
      const { length } = calls;
      await traverse(-1);
      expect([heading(), calls.length]).toEqual(["C", length]);
    });

    it("gives way to the page a second Back goes to", async () => {
      const { kernel, release } = await held();
      await traverse(-1);
      await release();
      expect(settledAt(kernel)).toEqual(["Home", "Home", "/", "/"]);
      expect(calls).toHaveLength(2);
    });

    it("gives way to the page of a link", async () => {
      const { router, kernel, release } = await held();
      serve(answer(envelope("<main><h1>D</h1></main>", "/d/")));
      const visit = router.visit("/d/");
      await wait(0);
      await release();
      await visit;
      expect(settledAt(kernel)).toEqual(["D", "Page /d/", "/d/", "/d/"]);
      await traverse(-1);
      expect([heading(), location.pathname]).toEqual(["B", "/b/"]);
    });

    it("lands ahead of the fresh render of an old one, scrolled once", async () => {
      vi.useFakeTimers({ toFake: ["Date"] });
      const made = setup();
      serve(answer(envelope()), answer(envelope("<main><h1>Fresh</h1></main>", "/")));
      at(300);
      await made.router.visit("/b/");
      vi.setSystemTime(Date.now() + 60_000);
      let release!: () => void;
      const hold = (event: Event): void => {
        release = (event as CustomEvent<{ hold(): () => void }>).detail.hold();
      };
      document.addEventListener("partial:before-apply", hold, { once: true });
      scrolled.mockClear();
      await traverse(-1);
      await wait(0);
      expect([heading(), calls.length]).toEqual(["B", 2]);
      release();
      await wait(0);
      expect([heading(), made.kernel.pages.pathFor()]).toEqual(["Fresh", "/"]);
      expect(scrolled.mock.calls).toEqual([[0, 300]]);
      vi.useRealTimers();
    });
  });

  it("shares its snapshot among its fragments", async () => {
    const { router } = setup({ page: PAGE });
    await jumpTo("#end");
    serve(answer(envelope()));
    await router.visit("/b/");
    await traverse(-1);
    expect(shown()).toEqual(["Home", "#end", 1]);
    await traverse(-1);
    expect(shown()).toEqual(["Home", "", 1]);
  });

  it("shares none with the address it had before a filter", async () => {
    const { router, kernel } = setup({ page: PAGE });
    await jumpTo("#end");
    kernel.pages.move(document.body, resolved("/?q=a"), "replace");
    document.querySelector("main h1")!.textContent = "Filtered";
    serve(answer(envelope()), answer(envelope("<main><h1>All</h1></main>", "/")));
    await router.visit("/b/");
    await traverse(-1);
    expect(shown()).toEqual(["Filtered", "?q=a", 1]);
    const done = settled();
    await traverse(-1);
    await done;
    expect(shown()).toEqual(["All", "", 2]);
  });

  it("has every tag of its head back", async () => {
    document.head.insertAdjacentHTML(
      "beforeend",
      '<meta name="description" content="home"><link rel="canonical" href="/home/">' +
        '<meta name="robots" content="index">',
    );
    const { router } = setup();
    const meta = { op: "meta", title: "B", description: "b", canonical: "/b/" };
    const ops = [...envelope().ops, { ...meta, robots: "noindex" }];
    serve(answer(envelope(undefined, undefined, { ops })));
    await router.visit("/b/");
    const tags = (): (string | null)[] =>
      [...document.head.querySelectorAll("meta[name],[rel=canonical]")].map(
        (el) => el.getAttribute("content") ?? el.getAttribute("href"),
      );
    expect(tags()).toEqual(["b", "/b/", "noindex"]);
    await traverse(-1);
    expect([heading(), ...tags()]).toEqual(["Home", "home", "/home/", "index"]);
    for (const el of document.head.querySelectorAll("meta,[rel=canonical]"))
      el.remove();
  });

  it("goes on with a visit past a step between its fragments", async () => {
    const { router } = setup({ page: PAGE });
    await jumpTo("#end");
    let release!: (response: Response) => void;
    let signal!: AbortSignal;
    vi.stubGlobal("fetch", (_url: string, init: RequestInit) => {
      signal = init.signal!;
      return new Promise<Response>((resolve) => (release = resolve));
    });
    void router.visit("/b/");
    await traverse(-1);
    expect(signal.aborted).toBe(false);
    release(answer(envelope()));
    await vi.waitFor(() => expect(heading()).toBe("B"));
  });
});

describe("the scroll of a reloaded entry", () => {
  it("is placed again as the page grows, until the visitor presses a key", () => {
    sessionStorage.setItem("nx:scroll", JSON.stringify([["k9", [120]]]));
    setup({ state: { next: 1, kind: "nav", key: "k9" } });
    expect(scrolled).toHaveBeenCalledWith(0, 120);
    scrolled.mockClear();
    grow();
    expect(scrolled).toHaveBeenCalledWith(0, 120);
    scrolled.mockClear();
    window.dispatchEvent(new Event("keydown"));
    grow();
    expect(scrolled).not.toHaveBeenCalled();
  });
});

describe("the markup of a visited slot", () => {
  afterEach(() => {
    delete document.body.dataset.ran;
  });

  it("is parsed once, so a leading newline survives and its trusted script runs in place", async () => {
    const { router } = setup();
    const html =
      "<main><h1>B</h1><textarea>\n\nfoo</textarea><pre>\n\nbar</pre>" +
      '<template id="t"></template>' +
      '<script nonce="n1">document.body.dataset.ran = "b"</script></main>';
    serve(answer(envelope(html, "/b/", { nonce: "n1" })));
    await router.visit("/b/");
    expect(heading()).toBe("B");
    expect(document.querySelector("textarea")!.value).toBe("\nfoo");
    expect(document.querySelector("pre")!.textContent).toBe("\nbar");
    expect(document.body.dataset.ran).toBe("b");
    expect(document.querySelector("main")!.lastElementChild!.tagName).toBe("SCRIPT");
    expect(document.querySelector("next-run")).toBeNull();
  });
});
