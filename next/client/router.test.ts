import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Mock } from "vitest";
import { createPartial } from "./partial";
import type { PartialSurface } from "./partial";
import { createPrefetch } from "./prefetch";
import { createDefer } from "./defer";
import { createHistory } from "./history";
import type { BeforeApply } from "./apply";
import type { DialogAdapter } from "./layers";
import { createMore } from "./more";
import { ACCEPT, CONTENT_TYPE, MAX_LAYOUTS, STREAM_ACCEPT } from "./protocol";
import { step } from "./state";
import { createReader } from "./reader";
import { PROGRESS, createRouter } from "./router";
import type { Entry } from "./protocol";
import type {
  HistoryHost,
  Kept,
  Prefetched,
  Prefetcher,
  Router,
  RouterHost,
  RouterKernel,
  Turn,
} from "./router";
import type { History } from "./history";
import type { Kernel } from "./kernel";
import type { StreamReader } from "./wire";
import type { FormsFactory } from "./forms";
import type { LazyModule } from "./chunks";
import {
  HELLO,
  SUBMITS,
  SUBMIT_PAGE,
  chunkModules,
  fill,
  flush,
  listHtml,
  livePage,
  manualFrames,
  markingDialog,
  memoryHistory,
  moreHtml,
  playedTransport,
  resolved,
  restoreTimers,
  sse,
  submit,
  unloaded,
  zoneHtml,
  zoneOp,
} from "./test-doubles";
import type { HeldRequest, LivePage, PlayedPipe } from "./test-doubles";
import { jumpTo, traverse } from "./testing/session";
import { createZones } from "./zones";
import type { ZonesFactory } from "./zones";

interface Host extends RouterHost {
  // Report a change of the page height to whoever waits for the page to grow.
  grow(): void;
  watching: number;
  assigned: string[];
  jumped: string[];
  listens: number;
  stops: number;
}

interface Call {
  url: string;
  headers: Headers;
  signal: AbortSignal | null;
}

interface Options {
  page?: string;
  router?: Record<string, unknown>;
  layouts?: unknown;
  context?: Record<string, unknown>;
  state?: unknown;
  dialog?: DialogAdapter;
  keeper?: Partial<Keeper & History>;
  kernel?: Omit<Partial<RouterKernel>, "load"> & { load?: Load };
  forms?: LazyModule<FormsFactory>;
}

// The chunk loader of the kernel, untyped so a test answers any chunk name.
type Load = (name: string, src?: string) => Promise<unknown>;

type Reply = Response | ((signal: AbortSignal | null) => Promise<Response>);

type Detail = Record<string, unknown>;

const SETTINGS = {
  scope: "all",
  exclude: ["/static/"],
  snapshots: 10,
  progress_delay: 0.15,
  intercept: "opt_in",
  links: ["nav", "[role=navigation]", "[data-next-nav]"],
  homes: ["/"],
};

const PAGE =
  '<nav><a id="home" href="/">Home</a><a id="nav-b" href="/b/">B</a></nav>' +
  '<div data-next-zone="flash">old</div><!--note-->' +
  '<!--nx:s L1 S1--><main><h1>Home</h1><a id="b" href="/b/">B</a></main>' +
  "<!--/nx:s L1 S1-->";

// A name the runtime drew for a page or an entry.
const NAME = expect.any(String) as string;

let listening: AbortController;
let surface: PartialSurface;
let kernel: Kernel;
let calls: Call[];
let scrolled: ReturnType<typeof vi.fn>;
let intoView: Mock<Element["scrollIntoView"]>;
let reload: Mock<() => void>;

beforeEach(() => {
  listening = new AbortController();
  calls = [];
  scrolled = vi.fn();
  reload = vi.fn<() => void>();
  history.replaceState(null, "", "/");
  document.head.innerHTML = "";
  document.title = "Home";
  sessionStorage.clear();
  vi.stubGlobal("scrollTo", scrolled);
  intoView = vi.fn<Element["scrollIntoView"]>();
  Element.prototype.scrollIntoView = intoView;
});

afterEach(() => {
  listening.abort();
  surface._reset();
  vi.unstubAllGlobals();
  restoreTimers();
  document.body.innerHTML = "";
  document.documentElement.removeAttribute("data-next-navigating");
});

function envelope(html = "<main><h1>B</h1></main>", href = "/b/", extra: Detail = {}) {
  return {
    version: "v1",
    ops: [
      { op: "morph", target: { slot: "L1" }, html },
      { op: "url", action: "push", href },
      { op: "meta", title: `Page ${href}` },
    ],
    layouts: [["L1", "D1", null]],
    root: "L1",
    nonce: null,
    ...extra,
  };
}

function bodied(html: string, href: string): Detail {
  return {
    version: "",
    ops: [
      { op: "morph", target: { body: true }, html },
      { op: "url", action: "push", href },
    ],
    layouts: [["L2", "D2", "S2"]],
    root: "L1",
  };
}

function answer(body: unknown, headers: Record<string, string> = {}, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": `${CONTENT_TYPE}; charset=utf-8`, ...headers },
  });
}

function serve(...replies: Reply[]) {
  const fetch = vi.fn((url: string, init: RequestInit) => {
    const signal = init.signal ?? null;
    calls.push({ url, headers: new Headers(init.headers), signal });
    const reply = replies.shift() ?? answer(envelope());
    if (signal?.aborted) return Promise.reject(signal.reason as Error);
    return reply instanceof Response ? Promise.resolve(reply) : reply(signal);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function fakeHost(): Host {
  const host: Host = {
    grow: () => undefined,
    watching: 0,
    grown(on, signal) {
      host.watching += 1;
      host.grow = on;
      signal.addEventListener("abort", () => {
        host.watching -= 1;
        host.grow = () => undefined;
      });
    },
    assigned: [],
    jumped: [],
    jump(href) {
      host.jumped.push(href);
      location.hash = new URL(href).hash;
    },
    listens: 0,
    stops: 0,
    listen(handler) {
      host.listens += 1;
      document.addEventListener("click", handler);
      document.addEventListener("submit", handler);
      return () => {
        host.stops += 1;
        document.removeEventListener("click", handler);
        document.removeEventListener("submit", handler);
      };
    },
  };
  return host;
}

function stubKeeper(hit?: Prefetched, restored?: boolean) {
  const turn = {
    hold: vi.fn<Turn["hold"]>(),
    before: vi.fn<Turn["before"]>(),
    after: vi.fn<Turn["after"]>(),
  };
  return {
    turn,
    leave: vi.fn<History["leave"]>(),
    pop: vi.fn<History["pop"]>((_keep, landed) => {
      if (restored === undefined) return undefined;
      kernel.pages.land("pop");
      landed(restored);
      return restored;
    }),
    place: vi.fn<History["place"]>(() => true),
    flush: vi.fn<History["flush"]>(),
    swap: vi.fn<History["swap"]>(() => turn),
    extract: vi.fn<History["extract"]>(() => envelope("<main><h1>X</h1></main>")),
    take: vi.fn<Prefetcher["take"]>(() => hit),
    prefetch: vi.fn<Prefetcher["prefetch"]>(() => Promise.resolve()),
    drop: vi.fn<Prefetcher["drop"]>(),
  };
}

type Keeper = ReturnType<typeof stubKeeper>;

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
  document.body.innerHTML = options.page ?? PAGE;
  if (options.state !== undefined) history.replaceState(options.state, "", "/");
  const context: Detail = {
    $router: options.router ?? SETTINGS,
    ...options.context,
  };
  const host = fakeHost();
  const runtime = createPartial(
    {
      ...chunkModules,
      forms: options.forms ?? chunkModules.forms,
      dispatch: () => undefined,
      mergeContext: (data) => Object.assign(context, data),
      context: () => context,
    },
    {
      reload,
      navigate: (href) => host.assigned.push(href),
      dialog: options.dialog ?? markingDialog,
    },
  );
  surface = runtime.partial;
  kernel = runtime.kernel;
  const events: string[] = [];
  const ends: Detail[] = [];
  for (const name of ["before", "start", "before-swap", "commit", "end", "error"])
    document.addEventListener(
      `router:${name}`,
      (event) => {
        events.push(name);
        if (name === "end") ends.push((event as CustomEvent<Detail>).detail);
      },
      { signal: listening.signal },
    );
  const { keeper } = options;
  let seams: HistoryHost | undefined;
  // A stub keeper stands in for the history it names and for the prefetch alike.
  const intent = keeper?.take && ((): Prefetcher => keeper as Prefetcher);
  const router = createRouter(
    {
      ...kernel,
      onReady: (listener) => listener(),
      module: (name) => (name === "intent" ? intent : undefined) as never,
      ...(options.kernel as Partial<RouterKernel> | undefined),
    },
    host,
    { signal: listening.signal },
    (given, signal) => {
      seams = given;
      return { ...createHistory(given, signal), ...keeper };
    },
  );
  const { navigation } = runtime;
  return { router, host, context, events, ends, navigation, seams: seams! };
}

// The walks over comments, the slot marker search, apart from the walks jsdom runs.
function commentWalks(): () => number {
  const walks = vi.spyOn(document, "createTreeWalker");
  return () =>
    walks.mock.calls.filter(([, shown]) => shown === NodeFilter.SHOW_COMMENT).length;
}

function settled(): Promise<Detail> {
  return new Promise((resolve) =>
    document.addEventListener(
      "router:end",
      (event) => resolve((event as CustomEvent<Detail>).detail),
      { once: true },
    ),
  );
}

function click(target: Element, init: MouseEventInit = {}): boolean {
  let taken = false;
  const after = (event: Event): void => {
    taken = event.defaultPrevented;
    event.preventDefault();
  };
  window.addEventListener("click", after);
  target.dispatchEvent(
    new MouseEvent("click", { bubbles: true, cancelable: true, ...init }),
  );
  window.removeEventListener("click", after);
  return taken;
}

// Open a layer at /pick/ over the page, its body no request of the case. The list it
// returns tells the reason of each layer that closes since.
async function openLayer(opener: HTMLElement | null = null): Promise<unknown[]> {
  const { fetch } = globalThis;
  const html = '<div data-next-zone="pick">pick</div>';
  const body = { version: "", ops: [{ op: "morph", target: { zone: "pick" }, html }] };
  vi.stubGlobal("fetch", () => Promise.resolve(answer(body)));
  await surface.layers.open(opener, "/pick/", "pick");
  vi.stubGlobal("fetch", fetch);
  const closed: unknown[] = [];
  document.addEventListener(
    "partial:layer-dismissed",
    (event) => closed.push((event as CustomEvent<Detail>).detail.reason),
    { signal: listening.signal },
  );
  return closed;
}

function heading(): string | null {
  return document.querySelector("main h1")?.textContent ?? null;
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function pop(state: unknown, at = "/"): void {
  history.replaceState(state, "", at);
  window.dispatchEvent(new PopStateEvent("popstate", { state }));
}

function back(state: unknown, at = "/"): Promise<Detail> {
  const done = settled();
  pop(state, at);
  return done;
}

function commits(): (string | null)[] {
  const shown: (string | null)[] = [];
  document.addEventListener(
    "router:commit",
    () => shown.push(document.getElementById("w")?.textContent ?? null),
    { signal: listening.signal },
  );
  return shown;
}

function held(): [Reply, (response: Response) => void] {
  let release: (response: Response) => void = () => undefined;
  const reply: Reply = (signal) =>
    new Promise((resolve, reject) => {
      release = resolve;
      signal?.addEventListener("abort", () => reject(signal.reason as Error));
    });
  return [reply, (response) => release(response)];
}

describe("link ownership", () => {
  it.each([
    ["a foreign target", '<a id="l" href="/b/" target="_blank">x</a>', {}],
    ["a download", '<a id="l" href="/b/" download>x</a>', {}],
    ["an external rel", '<a id="l" href="/b/" rel="nofollow external">x</a>', {}],
    ["a layer opener", '<a id="l" href="/b/" data-next-layer="">x</a>', {}],
    ["a merge link", '<a id="l" href="/b/" data-next-merge>x</a>', {}],
    ["a reload ancestor", '<div data-next-reload><a id="l" href="/b/">x</a></div>', {}],
    ["a router opt-out", '<a id="l" href="/b/" data-next-router="off">x</a>', {}],
    [
      "an opted-out ancestor",
      '<div data-next-router="off"><a id="l" href="/b/">x</a></div>',
      {},
    ],
    ["a fragment of this page", '<a id="l" href="#top">x</a>', {}],
    ["the top of this page", '<a id="l" href="#">x</a>', {}],
    ["an excluded prefix", '<a id="l" href="/static/app.css">x</a>', {}],
    ["another scheme", '<a id="l" href="mailto:a@b.c">x</a>', {}],
    ["another origin", '<a id="l" href="https://elsewhere.example/b/">x</a>', {}],
    ["a malformed href", '<a id="l" href="https://[::1">x</a>', {}],
    ["a modified click", '<a id="l" href="/b/">x</a>', { ctrlKey: true }],
    ["a middle click", '<a id="l" href="/b/">x</a>', { button: 1 }],
    ["an svg link", '<svg><a id="l" href="/b/"><text>x</text></a></svg>', {}],
  ])("leaves %s to the browser", (_name, markup, init) => {
    setup({ page: markup });
    const fetch = serve();
    const errors = vi.fn();
    window.addEventListener("error", errors, { signal: listening.signal });
    expect(click(document.getElementById("l")!, init)).toBe(false);
    expect(fetch).not.toHaveBeenCalled();
    expect(errors).not.toHaveBeenCalled();
  });

  it("asks for the page itself through a link with an empty href", async () => {
    setup({ page: '<a id="l" href="">x</a>' });
    serve();
    const done = settled();
    expect(click(document.getElementById("l")!)).toBe(true);
    await done;
    expect(calls.map(({ url }) => url)).toEqual([location.origin + "/"]);
  });

  it("ignores a click that reaches no element", () => {
    setup();
    const fetch = serve();
    document.dispatchEvent(
      new MouseEvent("click", { bubbles: true, cancelable: true }),
    );
    expect(fetch).not.toHaveBeenCalled();
  });

  it("fetches a path that looks like a host from this origin", async () => {
    setup({ page: '<a id="l" href="/.//evil.example/x">x</a>' });
    serve(answer(envelope()));
    const done = settled();
    expect(click(document.getElementById("l")!)).toBe(true);
    await done;
    const requested = new URL(calls[0]!.url);
    expect(requested.origin).toBe(location.origin);
    expect(requested.pathname).toBe("//evil.example/x");
  });

  it("owns a link inside a zone that reloads to its loading content", async () => {
    setup({
      page:
        '<section data-next-zone="z" data-next-reload="loading">' +
        '<a id="l" href="/b/">x</a></section>',
    });
    serve();
    const done = settled();
    expect(click(document.getElementById("l")!)).toBe(true);
    await done;
  });

  it("owns only the links inside a router region in the opt-in scope", async () => {
    setup({
      router: { ...SETTINGS, scope: "opt_in" },
      page:
        '<a id="out" href="/b/">x</a>' +
        '<div data-next-router><a id="in" href="/c/">y</a></div>',
    });
    serve();
    expect(click(document.getElementById("out")!)).toBe(false);
    const done = settled();
    expect(click(document.getElementById("in")!)).toBe(true);
    await done;
    expect(calls).toHaveLength(1);
  });

  it("loads a URL that answered no envelope hard", async () => {
    const { host } = setup();
    serve(new Response("<html></html>", { headers: { "content-type": "text/html" } }));
    const done = settled();
    expect(click(document.getElementById("b")!)).toBe(true);
    await done;
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
  });
});

describe("the pages scope", () => {
  const ROUTES = "/_next/routes/abc/";
  const PAGES = { ...SETTINGS, scope: undefined, routes: ROUTES };
  const TABLE = { base: "/", slash: true, routes: ["-b/feed/$", "+b/$", "+[^/]+/$"] };
  const LINKS =
    '<a id="page" href="/b/">B</a><a id="plain" href="/accounts/logout/">Out</a>' +
    '<a id="feed" href="/b/feed/">Feed</a><a id="bare" href="/c">C</a>' +
    '<div data-next-router><a id="in" href="/accounts/x/">X</a></div>';

  const table = (body: unknown = TABLE, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "content-type": "application/json" },
    });

  async function loaded(options: Options = {}) {
    serve(table());
    const made = setup({ router: PAGES, page: LINKS, ...options });
    await vi.waitFor(() => expect(made.seams.owned(new URL(at("/b/")))).toBe(true));
    return made;
  }

  const at = (path: string): string => `${location.origin}${path}`;

  it("fetches the route table once at boot", async () => {
    await loaded();
    expect(calls.map((call) => call.url)).toEqual([at(ROUTES)]);
  });

  const SLOTTED =
    `<!--nx:s L1 S1--><main><h1>Home</h1>${LINKS}` +
    '<form id="form" action="/b/"><input name="q" value="1"></form>' +
    "</main><!--/nx:s L1 S1-->";

  const byId = (id: string): Element => document.getElementById(id)!;

  // Boot with the table held back, released with the answer a case gives it.
  function loading() {
    const [reply, release] = held();
    serve(reply);
    return { ...setup({ router: PAGES, page: SLOTTED }), release };
  }

  it.each([
    ["a page link soft", () => click(byId("page")), table, [at("/b/")], [], "B"],
    [
      "a GET form to a page soft",
      () => submit(byId("form")),
      table,
      [at("/b/?q=1")],
      [],
      "B",
    ],
    [
      "a link to a route that is no page hard",
      () => click(byId("plain")),
      table,
      [],
      [at("/accounts/logout/")],
      "Home",
    ],
    [
      "a page link hard when the table fails",
      () => click(byId("page")),
      () => new Response("nope", { status: 500 }),
      [],
      [at("/b/")],
      "Home",
    ],
  ])(
    "holds %s until the table loads",
    async (_name, activate, reply, requested, assigned, shown) => {
      const { host, release } = loading();
      expect(activate()).toBe(true);
      expect(calls).toHaveLength(1);
      release(reply());
      await vi.waitFor(() =>
        expect([
          calls.slice(1).map((call) => call.url),
          host.assigned,
          heading(),
        ]).toEqual([requested, assigned, shown]),
      );
    },
  );

  it.each([
    ["a modified click", { ctrlKey: true }],
    ["a middle click", { button: 1 }],
  ])("leaves %s to the browser while the table loads", async (_name, init) => {
    const { host, seams, release } = loading();
    expect(click(byId("page"), init)).toBe(false);
    release(table());
    await vi.waitFor(() => expect(seams.owned(new URL(at("/b/")))).toBe(true));
    expect(calls).toHaveLength(1);
    expect(host.assigned).toEqual([]);
  });

  it.each([
    ["a page soft", "/b/", [at("/b/")], []],
    [
      "a route that is no page hard",
      "/accounts/logout/",
      [],
      [at("/accounts/logout/")],
    ],
  ])(
    "holds a visit the page asks for until the table loads, then visits %s",
    async (_name, href, requested, assigned) => {
      const { router, host, release } = loading();
      const visited = router.visit(href);
      expect(calls).toHaveLength(1);
      expect(host.assigned).toEqual([]);
      release(table());
      await visited;
      expect(calls.slice(1).map((call) => call.url)).toEqual(requested);
      expect(host.assigned).toEqual(assigned);
    },
  );

  it("holds a prefetch the page asks for until the table loads", async () => {
    const [reply, release] = held();
    serve(reply);
    const keeper = stubKeeper();
    const { router, seams } = setup({ router: PAGES, page: LINKS, keeper });
    const owned: boolean[] = [];
    keeper.prefetch.mockImplementation(() => {
      owned.push(seams.owned(new URL(at("/b/"))));
      return Promise.resolve();
    });
    const prefetched = router.prefetch("/b/");
    await wait(0);
    expect(owned).toEqual([]);
    release(table());
    await prefetched;
    expect(owned).toEqual([true]);
  });

  it("visits only the latest of the clicks that waited for the table", async () => {
    const { host, release } = loading();
    expect(click(byId("page"))).toBe(true);
    expect(click(byId("bare"))).toBe(true);
    release(table());
    await vi.waitFor(() => expect(heading()).toBe("B"));
    expect(calls.slice(1).map((call) => call.url)).toEqual([at("/c")]);
    expect(host.assigned).toEqual([]);
  });

  it("visits a page of the table soft", async () => {
    await loaded();
    calls.length = 0;
    serve(answer(envelope()));
    const done = settled();
    expect(click(document.getElementById("page")!)).toBe(true);
    await done;
    expect(calls.map((call) => call.url)).toEqual([at("/b/")]);
  });

  it("leaves a route that is no page to the browser without a request", async () => {
    await loaded();
    const fetch = serve();
    expect(click(document.getElementById("plain")!)).toBe(false);
    expect(click(document.getElementById("feed")!)).toBe(false);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("owns a path its slash makes a page", async () => {
    const { seams } = await loaded();
    expect(seams.owned(new URL(at("/c")))).toBe(true);
    expect(seams.owned(new URL(at("/c/d")))).toBe(false);
  });

  it("owns any link inside a router region", async () => {
    const { seams } = await loaded();
    const inside = document.getElementById("in")!;
    expect(seams.owned(new URL(at("/accounts/x/")), inside)).toBe(true);
    expect(seams.owned(new URL(at("/accounts/x/")))).toBe(false);
  });

  it("loads a visit to a route that is no page hard", async () => {
    const { router, host } = await loaded();
    const fetch = serve();
    await router.visit("/accounts/logout/");
    expect(fetch).not.toHaveBeenCalled();
    expect(host.assigned).toEqual([at("/accounts/logout/")]);
  });

  it.each([
    ["a malformed host", "https://[::1"],
    ["a script URL", "javascript:alert(1)"],
  ])("goes nowhere on a visit to %s", async (_label, href) => {
    const { router, host } = await loaded();
    const fetch = serve();
    await expect(router.visit(href)).resolves.toBeUndefined();
    expect(fetch).not.toHaveBeenCalled();
    expect(host.assigned).toEqual([]);
  });

  it("loads a visit to another origin hard", async () => {
    const { router, host } = await loaded();
    const fetch = serve();
    await router.visit("https://other.example/");
    expect(fetch).not.toHaveBeenCalled();
    expect(host.assigned).toEqual(["https://other.example/"]);
  });

  it("prefetches no route that is no page", async () => {
    const { seams } = await loaded();
    vi.useFakeTimers();
    const fetch = serve();
    createPrefetch(seams, { signal: listening.signal });
    for (const id of ["plain", "feed"])
      document
        .getElementById(id)!
        .dispatchEvent(
          new PointerEvent("pointerdown", { bubbles: true, pointerType: "mouse" }),
        );
    await vi.runAllTimersAsync();
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each([
    ["answers an error", () => new Response("nope", { status: 500 })],
    ["answers an error that carries a table", () => table(TABLE, 404)],
    ["answers markup", () => new Response("<html></html>")],
    ["answers no table", () => table({ routes: ["+b/$"] })],
    ["answers a table without rows", () => table({ base: "/" })],
    ["answers a row that is no pattern", () => table({ base: "/", routes: ["+("] })],
  ])("owns nothing and reports it while the table %s", async (_name, reply) => {
    serve(reply());
    const errors: unknown[] = [];
    document.addEventListener(
      "partial:error",
      (event) => errors.push((event as CustomEvent).detail),
      { signal: listening.signal },
    );
    const { seams } = setup({ router: PAGES, page: LINKS });
    await vi.waitFor(() => expect(errors).toHaveLength(1));
    expect(errors[0]).toMatchObject({ kind: "asset", url: ROUTES });
    expect((errors[0] as { error: unknown }).error).toBeInstanceOf(Error);
    expect(seams.owned(new URL(at("/b/")))).toBe(false);
  });

  it("owns nothing and asks for nothing without a table to read", () => {
    const fetch = serve();
    const { seams } = setup({ router: { ...PAGES, routes: null }, page: LINKS });
    expect(seams.owned(new URL(at("/b/")))).toBe(false);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("names the table request routes in its before-request event", async () => {
    const kinds: string[] = [];
    document.addEventListener(
      "partial:before-request",
      (event) => kinds.push((event as CustomEvent<{ kind: string }>).detail.kind),
      { signal: listening.signal },
    );
    serve(table({ base: "/", slash: false, routes: ["+b/$"] }));
    const { seams } = setup({ router: PAGES, page: LINKS });
    await vi.waitFor(() => expect(seams.owned(new URL(at("/b/")))).toBe(true));
    expect(kinds).toEqual(["routes"]);
  });

  it("reads the table its own document names", async () => {
    serve(table({ base: "/", slash: false, routes: ["+accounts/logout/$"] }));
    const { seams } = setup({
      router: { ...PAGES, routes: "/_next/routes/def/" },
      page: LINKS,
    });
    await vi.waitFor(() =>
      expect(seams.owned(new URL(at("/accounts/logout/")))).toBe(true),
    );
    expect(seams.owned(new URL(at("/b/")))).toBe(false);
    expect(calls.map((call) => call.url)).toEqual([at("/_next/routes/def/")]);
  });
});

describe("links the partial runtime handles", () => {
  const ORDERS = [
    ["bound before the router", false],
    ["bound after the router", true],
  ] as const;

  const dialog: DialogAdapter = { open: () => () => undefined };

  function own(page: string, late: boolean): string[] {
    const { events } = setup({ page, dialog });
    if (late) surface._configure({ reload, dialog });
    return events;
  }

  function routed(): boolean {
    return calls.some((call) => call.headers.has("X-Next-Navigate"));
  }

  function link(): HTMLElement {
    return document.getElementById("l")!;
  }

  it.each(ORDERS)("paginates a merge link %s", async (_name, late) => {
    const events = own(
      '<div data-next-zone="z"></div>' +
        '<a id="l" href="/b/?page=2" data-next-target="z" data-next-merge="append">m</a>',
      late,
    );
    serve(answer({ version: "v1", ops: [] }));
    expect(click(link())).toBe(true);
    await vi.waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]!.headers.get("X-Next-Merge")).toBe("append");
    expect(routed()).toBe(false);
    expect(events).not.toContain("start");
  });

  it.each(ORDERS)("opens a layer link %s", async (_name, late) => {
    const events = own('<a id="l" href="/b/" data-next-layer="z">x</a>', late);
    serve(answer({ version: "v1", ops: [] }));
    expect(click(link())).toBe(true);
    await vi.waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]!.headers.get("X-Next-Zone")).toBe("z");
    expect(routed()).toBe(false);
    expect(events).not.toContain("start");
  });

  it.each([
    ["a retry link", '<a id="l" href="/b/" data-next-retry>x</a>', 1],
    ["a retry ancestor", '<div data-next-retry><a id="l" href="/b/">x</a></div>', 1],
    [
      "a fetch link",
      '<div data-next-boundary="b" data-next-token="t" data-next-state="idle"' +
        ' data-next-defer="manual"><a id="l" href="/b/" data-next-fetch>x</a></div>',
      0,
    ],
  ])(
    "leaves %s to the boundary bundle bound after it",
    async (_name, page, reloads) => {
      const events = own(page, false);
      createDefer(kernel, { signal: listening.signal });
      serve(answer({ version: "v1", ops: [] }));
      expect(click(link())).toBe(true);
      await wait(10);
      expect(reload).toHaveBeenCalledTimes(reloads);
      expect(routed()).toBe(false);
      expect(events).not.toContain("start");
    },
  );

  it.each(ORDERS)("leaves a refused confirm link alone %s", async (_name, late) => {
    vi.stubGlobal(
      "confirm",
      vi.fn(() => false),
    );
    const events = own('<a id="l" href="/b/" data-next-confirm="Sure?">x</a>', late);
    const fetch = serve();
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    link().dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
    await wait(10);
    expect(fetch).not.toHaveBeenCalled();
    expect(events).not.toContain("start");
  });

  it.each(ORDERS)("navigates an accepted confirm link %s", async (_name, late) => {
    const prompt = vi.fn(() => true);
    vi.stubGlobal("confirm", prompt);
    own('<a id="l" href="/b/" data-next-confirm="Sure?">x</a>', late);
    serve();
    const done = settled();
    expect(click(link())).toBe(true);
    await done;
    expect(prompt).toHaveBeenCalledWith("Sure?");
    expect(routed()).toBe(true);
  });

  it.each([
    [
      "a target link without a merge",
      '<a id="l" href="/b/" data-next-target="z">x</a>',
    ],
    [
      "a link in a polled zone",
      '<section data-next-zone="z" data-next-poll="5000"><a id="l" href="/b/">x</a></section>',
    ],
  ])("navigates %s as the plain link it stays without the router", async (_n, page) => {
    own(page, false);
    serve();
    const done = settled();
    expect(click(link())).toBe(true);
    await done;
    expect(calls).toHaveLength(1);
    expect(routed()).toBe(true);
    expect(calls[0]!.headers.has("X-Next-Merge")).toBe(false);
  });
});

describe("error answers", () => {
  function errors(): Detail[] {
    const seen: Detail[] = [];
    document.addEventListener(
      "router:error",
      (event) => seen.push((event as CustomEvent<Detail>).detail),
      { signal: listening.signal },
    );
    return seen;
  }

  it("lands an error envelope with its status and keeps no snapshot of it", async () => {
    const keeper = stubKeeper();
    const { router, host, ends } = setup({ keeper });
    const seen = errors();
    serve(answer(envelope("<main><h1>Missing</h1></main>"), {}, 404));
    await router.visit("/b/");
    expect(heading()).toBe("Missing");
    expect(location.pathname).toBe("/b/");
    expect(host.assigned).toEqual([]);
    expect(seen).toEqual([{ url: `${location.origin}/b/`, status: 404 }]);
    expect(ends.at(-1)!.status).toBe("error");
    serve(answer(envelope("<main><h1>C</h1></main>", "/c/")));
    await router.visit("/c/");
    expect(keeper.leave.mock.calls.at(-1)).toEqual([undefined]);
  });

  it.each([404, 500])("lands a %i document in place", async (status) => {
    const { router, host, ends } = setup();
    serve(
      new Response("<html><body><main><h1>Broken</h1></main></body></html>", {
        status,
        headers: { "content-type": "text/html" },
      }),
      new Response("<html><body><main><h1>Broken</h1></main></body></html>", {
        headers: { "content-type": "text/html" },
      }),
    );
    await router.visit("/b/");
    expect(heading()).toBe("Broken");
    expect(host.assigned).toEqual([]);
    expect(ends.at(-1)!.status).toBe("error");
    await router.visit("/b/");
    expect(calls[1]!.headers.get("X-Next-Navigate")).toBe("1");
  });

  it("stays on the page for an error answer it cannot show, never asking again", async () => {
    const { router, host, ends } = setup();
    const seen = errors();
    const reply = new Response("busy", { status: 503 });
    const cancel = vi.spyOn(reply.body!, "cancel").mockRejectedValue(new Error("gone"));
    serve(reply);
    await router.visit("/b/");
    expect(heading()).toBe("Home");
    expect(calls).toHaveLength(1);
    expect(host.assigned).toEqual([]);
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(seen).toEqual([{ url: `${location.origin}/b/`, status: 503 }]);
    expect(ends.at(-1)!.status).toBe("error");
  });

  it("stays on the page for an empty error answer", async () => {
    const { router, host } = setup();
    serve(new Response(null, { status: 502 }));
    await router.visit("/b/");
    expect(host.assigned).toEqual([]);
  });

  it("lands a streamed error answer through the reader with its status", async () => {
    const { router, ends } = setup();
    createReader({ ...kernel, onReady: () => undefined });
    const frame = JSON.stringify({ e: envelope("<main><h1>Gone</h1></main>") });
    serve(
      new Response(`event: patch\ndata: ${frame}\n\n`, {
        status: 410,
        headers: { "content-type": "text/event-stream" },
      }),
    );
    await router.visit("/b/");
    expect(heading()).toBe("Gone");
    expect(ends.at(-1)!.status).toBe("error");
  });
});

describe("the exchange of the wire", () => {
  it("sends the page request through the wire and its before-request event", async () => {
    const exchange = vi.fn<RouterKernel["exchange"]>((url, sent) =>
      kernel.exchange(url, sent),
    );
    const { router } = setup({ kernel: { exchange } });
    const before = vi.fn<(event: Event) => void>();
    document.addEventListener("partial:before-request", before, {
      signal: listening.signal,
    });
    serve();
    await router.visit("/b/");
    expect(heading()).toBe("B");
    expect(exchange).toHaveBeenCalledWith(
      `${location.origin}/b/`,
      expect.objectContaining({ speculative: false }),
    );
    expect(before).toHaveBeenCalledTimes(1);
  });

  it("names every request the router sends in its before-request event", async () => {
    const kinds: string[] = [];
    const note = (event: Event): void => {
      const { kind, url } = (event as CustomEvent<{ kind: string; url: string }>)
        .detail;
      kinds.push(`${kind} ${new URL(url, location.origin).pathname}`);
    };
    document.addEventListener("partial:before-request", note, {
      signal: listening.signal,
    });
    const { router, seams } = setup({
      keeper: { ...stubKeeper(), plain: (path: string) => path === "/c/" },
    });
    serve();
    await router.visit("/b/");
    serve(new Response("<p>doc</p>", { headers: { "content-type": "text/html" } }));
    await router.visit("/c/");
    serve();
    await seams.ask("/d/", new AbortController().signal, { "X-Next-Prefetch": "1" });
    expect(kinds).toEqual(["navigation /b/", "document /c/", "prefetch /d/"]);
  });

  it("lets a prefetch ask through the wire as a speculative request", async () => {
    const exchange = vi.fn<RouterKernel["exchange"]>((url, sent) =>
      kernel.exchange(url, sent),
    );
    const { seams } = setup({ kernel: { exchange } });
    serve();
    await seams.ask("/b/", new AbortController().signal, { "X-Next-Prefetch": "1" });
    expect(exchange).toHaveBeenCalledWith(
      "/b/",
      expect.objectContaining({ speculative: true }),
    );
    expect(calls[0]!.headers.get("X-Next-Prefetch")).toBe("1");
  });
});

describe("plain GET forms", () => {
  function formPage(page: string): void {
    setup({ page });
  }

  it("navigates a plain GET form to its serialised URL", async () => {
    formPage(
      '<form id="f" action="/search/"><input name="q" value="a b">' +
        '<input type="file" name="upload"></form>',
    );
    serve();
    const done = settled();
    expect(submit(document.getElementById("f")!)).toBe(true);
    await done;
    expect(calls[0]!.url).toBe(`${location.origin}/search/?q=a+b`);
  });

  it("navigates a GET form without an action to this page", async () => {
    formPage('<form id="f"><input name="q" value="x"></form>');
    serve();
    const done = settled();
    expect(submit(document.getElementById("f")!)).toBe(true);
    await done;
    expect(calls[0]!.url).toBe(`${location.origin}/?q=x`);
  });

  it("honours the action and the value of the button that submitted", async () => {
    formPage(
      '<form id="f" action="/search/" method="post"><input name="q" value="x">' +
        '<button id="go" name="sort" value="new" formmethod="GET" ' +
        'formaction="/list/" formtarget="_self">go</button></form>',
    );
    serve();
    const done = settled();
    const form = document.getElementById("f")!;
    expect(submit(form, document.getElementById("go"))).toBe(true);
    await done;
    expect(calls[0]!.url).toBe(`${location.origin}/list/?q=x&sort=new`);
  });

  it.each([
    ["an empty formaction", 'action="/search/"', 'formaction=""', "/?q=x"],
    [
      "an empty formmethod",
      'action="/search/" method="post"',
      'formmethod=""',
      "/search/?q=x",
    ],
    [
      "an unknown formmethod",
      'action="/search/" method="post"',
      'formmethod="put"',
      "/search/?q=x",
    ],
    [
      "an empty formtarget",
      'action="/search/" target="_blank"',
      'formtarget=""',
      "/search/?q=x",
    ],
  ])(
    "follows %s of the button as the browser does",
    async (_name, form, button, url) => {
      formPage(
        `<form id="f" ${form}><input name="q" value="x"><button id="s" ${button}></button></form>`,
      );
      serve();
      const done = settled();
      const pressed = document.getElementById("s");
      expect(submit(document.getElementById("f")!, pressed)).toBe(true);
      await done;
      expect(calls[0]!.url).toBe(location.origin + url);
    },
  );

  it("leaves a GET form to an excluded prefix to the browser", () => {
    formPage('<form id="f" action="/static/find/"></form>');
    const fetch = serve();
    expect(submit(document.getElementById("f")!)).toBe(false);
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each([
    ["a POST form", '<form id="f" method="post" action="/b/"></form>', null],
    [
      "an action form a button submits as a GET",
      '<form id="f" action="/b/" data-next-action="u">' +
        '<button id="s" formmethod="get">x</button></form>',
      "s",
    ],
    [
      "a form that opts out of the router",
      '<form id="f" action="/b/" data-next-router="off"></form>',
      null,
    ],
    [
      "a form aimed elsewhere",
      '<form id="f" action="/b/" target="_blank"></form>',
      null,
    ],
    ["a submit outside a form", '<div id="f"></div>', null],
    [
      "a form with a malformed action",
      '<form id="f" action="https://[::1"></form>',
      null,
    ],
    [
      "a button that posts",
      '<form id="f" action="/b/"><button id="s" formmethod="post">x</button></form>',
      "s",
    ],
    [
      "a button aimed elsewhere",
      '<form id="f" action="/b/"><button id="s" formtarget="_blank">x</button></form>',
      "s",
    ],
  ])("leaves %s alone", (_name, markup, button) => {
    formPage(markup);
    const fetch = serve();
    const errors = vi.fn();
    window.addEventListener("error", errors, { signal: listening.signal });
    const submitter = button === null ? null : document.getElementById(button);
    expect(submit(document.getElementById("f")!, submitter)).toBe(false);
    expect(fetch).not.toHaveBeenCalled();
    expect(errors).not.toHaveBeenCalled();
  });

  it.each([
    ["a persisted form", 'data-next-persist="search"'],
    ["a form that keeps the scroll", 'data-next-scroll="preserve"'],
    ["a form that opts into the router", "data-next-router"],
    ["a keyed form", 'data-next-key="k"'],
    ["a form the visit focuses", "data-next-focus"],
  ])("navigates %s, whose mark names no other owner", async (_name, mark) => {
    formPage(
      `<form id="f" action="/search/" ${mark}><input name="q" value="1"></form>`,
    );
    serve();
    const done = settled();
    expect(submit(document.getElementById("f")!)).toBe(true);
    await done;
    expect(calls[0]!.url).toBe(`${location.origin}/search/?q=1`);
  });

  it("keeps the scroll for a routed form that asks to preserve it", async () => {
    formPage(
      '<form id="f" action="/search/" data-next-scroll="preserve">' +
        '<input name="q" value="1"></form>',
    );
    serve();
    const scrolled = vi.fn();
    vi.stubGlobal("scrollTo", scrolled);
    const done = settled();
    submit(document.getElementById("f")!);
    await done;
    expect(scrolled).not.toHaveBeenCalled();
  });

  const byButton = (): HTMLElement | null => document.querySelector("button");

  it.each(SUBMITS)("sends %s once, by the %s", async (_name, owner, markup, url) => {
    history.replaceState(null, "", SUBMIT_PAGE);
    setup({ page: markup });
    serve(owner === "forms" ? answer({ version: "", ops: [] }) : answer(envelope()));
    const done = owner === "router" ? settled() : flush();
    expect(submit(document.querySelector("form")!, byButton())).toBe(
      owner !== "browser",
    );
    await done;
    const sent = calls.map(({ url: href, headers }) => ({
      href: href.split("#")[0],
      visit: headers.has("X-Next-Navigate"),
      zone: headers.get("X-Next-Zone"),
    }));
    const expected = {
      href: resolved(url ?? "").split("#")[0],
      visit: owner === "router",
      zone: owner === "forms" ? "list" : null,
    };
    expect(sent).toEqual(owner === "browser" ? [] : [expected]);
  });

  it.each(SUBMITS.filter(([, owner]) => owner === "forms"))(
    "leaves %s to the browser until the forms chunk has loaded",
    (_name, _owner, markup) => {
      history.replaceState(null, "", SUBMIT_PAGE);
      setup({ page: markup, forms: unloaded("forms") });
      const fetch = serve();
      expect(submit(document.querySelector("form")!, byButton())).toBe(false);
      expect(fetch).not.toHaveBeenCalled();
    },
  );

  it("visits the page of a filter whose own page is off the screen", async () => {
    history.replaceState(null, "", "/about/");
    formPage(
      '<form id="f" action="/list/" data-next-target="list" ' +
        'data-next-persist="search"><input name="q" value="a"></form>',
    );
    serve();
    const done = settled();
    expect(submit(document.getElementById("f")!)).toBe(true);
    await done;
    expect(calls.map(({ url }) => url)).toEqual([resolved("/list/?q=a")]);
  });

  it("leaves a submit another handler already took", () => {
    formPage('<form id="f" action="/b/"></form>');
    const fetch = serve();
    const form = document.getElementById("f")!;
    form.addEventListener("submit", (event) => event.preventDefault());
    submit(form);
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("the visit pipeline", () => {
  it("walks the document for the slot markers once per navigation", async () => {
    const { router } = setup();
    serve(answer(envelope()), answer(envelope("<main><h1>C</h1></main>", "/c/")));
    const walks = commentWalks();
    await router.visit("/b/");
    expect(heading()).toBe("B");
    expect(walks()).toBe(1);
    await router.visit("/c/");
    expect(heading()).toBe("C");
    expect(walks()).toBe(1);
  });

  it("walks again once the markers it found no longer bound the slot", async () => {
    const { router } = setup();
    serve(answer(envelope()));
    const walks = commentWalks();
    const [open] = [...document.body.childNodes].filter(
      (node) =>
        node.nodeType === Node.COMMENT_NODE && (node as Comment).data === "nx:s L1 S1",
    );
    await router.visit("/b/");
    expect(walks()).toBe(1);
    (open as Comment).replaceWith(document.createComment("nx:s L1 S1"));
    serve(answer(envelope("<main><h1>C</h1></main>", "/c/")));
    await router.visit("/c/");
    expect(walks()).toBe(2);
  });

  it("morphs the slot between its markers and keeps the chrome", async () => {
    const { events, ends } = setup();
    serve(
      answer(
        envelope(undefined, "/b/", {
          ops: [
            { op: "morph", target: { slot: "L1" }, html: "<main><h1>B</h1></main>" },
            {
              op: "morph",
              target: { zone: "flash" },
              html: '<div data-next-zone="flash">saved</div>',
            },
            { op: "url", action: "push", href: "/b/" },
            { op: "meta", title: "Page /b/" },
            { op: "context", data: { merged: 1 } },
            null,
          ],
        }),
      ),
    );
    const nav = document.querySelector("nav");
    const main = document.querySelector("main");
    const booted = history.state as Entry;
    const done = settled();
    expect(click(document.getElementById("b")!)).toBe(true);
    expect(await done).toEqual({ url: `${location.origin}/b/`, status: "complete" });
    expect(heading()).toBe("B");
    expect(document.querySelector("nav")).toBe(nav);
    expect(document.querySelector("main")).toBe(main);
    expect(document.querySelector("[data-next-zone=flash]")!.textContent).toBe("saved");
    expect(document.body.innerHTML).toContain(
      '<!--nx:s L1 S1--><main><h1 tabindex="-1">B</h1></main><!--/nx:s L1 S1-->',
    );
    expect(location.pathname).toBe("/b/");
    expect(document.title).toBe("Page /b/");
    expect(events).toEqual(["end", "before", "start", "before-swap", "commit", "end"]);
    expect(ends[0]).toEqual({
      url: `${location.origin}/`,
      status: "complete",
      initial: true,
    });
    expect(history.state).toEqual({ next: 1, page: NAME, key: NAME });
    expect((history.state as Entry).page).not.toBe(booted.page);
    expect(scrolled.mock.calls).toEqual([[0, 0]]);
    const headers = calls[0]!.headers;
    expect(calls[0]!.url).toBe(`${location.origin}/b/`);
    expect(headers.get("X-Next-Request")).toBe("1");
    expect(headers.get("X-Next-Navigate")).toBe("1");
    expect(headers.get("X-Next-Layouts")).toBe("L1.D1");
    expect(headers.get("X-Next-Origin")).toBe("/");
    expect(headers.get("Accept")).toBe(ACCEPT);
    expect(headers.has("X-Next-Version")).toBe(false);
    expect(headers.has("X-Next-Prefetch")).toBe(false);
  });

  it("names the nodes the swap replaces before it runs", async () => {
    const { router } = setup();
    serve(answer(envelope()));
    const main = document.querySelector("main");
    const seen: unknown[] = [];
    document.addEventListener(
      "router:before-swap",
      (event) => seen.push((event as CustomEvent<Detail>).detail.nodes),
      { signal: listening.signal },
    );
    await router.visit("/b/");
    expect(seen).toEqual([[main]]);
  });

  it("lets a router:before listener keep the page", async () => {
    const { router, events } = setup();
    const fetch = serve();
    document.addEventListener("router:before", (event) => event.preventDefault(), {
      signal: listening.signal,
    });
    await router.visit("/b/");
    expect(fetch).not.toHaveBeenCalled();
    expect(events).toEqual(["end", "before"]);
  });

  it("aborts the earlier visit, which settles superseded", async () => {
    const { router, ends, events } = setup();
    serve(answer(envelope()), answer(envelope("<main><h1>C</h1></main>", "/c/")));
    const first = router.visit("/b/");
    const second = router.visit("/c/");
    await Promise.all([first, second]);
    expect(calls[0]!.signal!.aborted).toBe(true);
    expect(
      ends
        .slice(1)
        .map((detail) => detail.status)
        .sort(),
    ).toEqual(["complete", "superseded"]);
    expect(heading()).toBe("C");
    expect(location.pathname).toBe("/c/");
    expect(events).not.toContain("error");
  });

  it("settles a visit whose request the abort rejected as superseded", async () => {
    const { router, ends, events } = setup();
    serve(
      (signal) =>
        new Promise<Response>((_resolve, reject) =>
          signal!.addEventListener("abort", () =>
            reject(new DOMException("aborted", "AbortError")),
          ),
        ),
      answer(envelope()),
    );
    const first = router.visit("/x/");
    const second = router.visit("/b/");
    await Promise.all([first, second]);
    expect(
      ends
        .slice(1)
        .map((detail) => detail.status)
        .sort(),
    ).toEqual(["complete", "superseded"]);
    expect(events).not.toContain("error");
  });

  it("waits for a before-swap hold and drops a swap a newer visit superseded", async () => {
    const { router, ends } = setup();
    serve(answer(envelope()), answer(envelope("<main><h1>C</h1></main>", "/c/")));
    let release = (): void => undefined;
    let held = (): void => undefined;
    const holding = new Promise<void>((resolve) => (held = resolve));
    document.addEventListener(
      "router:before-swap",
      (event) => {
        release = (event as CustomEvent<{ hold: () => () => void }>).detail.hold();
        held();
      },
      { once: true },
    );
    const first = router.visit("/b/");
    await holding;
    expect(heading()).toBe("Home");
    const second = router.visit("/c/");
    release();
    await Promise.all([first, second]);
    expect(
      ends
        .slice(1)
        .map((detail) => detail.status)
        .sort(),
    ).toEqual(["complete", "superseded"]);
    expect(heading()).toBe("C");
  });

  it("commits the final URL of a same-origin redirect with the clicked fragment", async () => {
    const { router } = setup();
    const response = answer(envelope('<main><h2 id="part">P</h2></main>', "/c/"));
    Object.defineProperty(response, "url", { value: `${location.origin}/c/` });
    serve(response);
    const done = settled();
    await router.visit("/b/#part");
    expect((await done).url).toBe(`${location.origin}/c/#part`);
    expect(location.pathname).toBe("/c/");
    expect(location.hash).toBe("#part");
    expect(intoView).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["a stale asset version", () => answer({}, {}, 409)],
    ["an answer of another release", () => new Response(null, { status: 409 })],
    ["an empty answer", () => new Response(null, { status: 204 })],
    [
      "a document",
      () => new Response("<html></html>", { headers: { "content-type": "text/html" } }),
    ],
    [
      "a visit op",
      () =>
        answer({
          version: "",
          ops: [{ op: "visit", href: "/b/" }],
          layouts: [["R2", "D2", "S2"]],
          root: "R2",
        }),
    ],
    [
      "a visit op without a target",
      () => answer({ version: "", ops: [{ op: "visit" }], layouts: [] }),
    ],
    ["an answer without layouts", () => answer({ version: "", ops: [] })],
    [
      "an answer whose layouts hold a row that is no layout",
      () => answer({ ...envelope(), layouts: [["L1", "D1", null], "L2"] }),
    ],
    ["a body that is no envelope", () => answer([1])],
    ["an envelope without a version", () => answer({ ops: [], layouts: [] })],
    [
      "a malformed body",
      () => new Response("{", { headers: { "content-type": CONTENT_TYPE } }),
    ],
    [
      "a slot the chain does not know",
      () =>
        answer({
          ...envelope(),
          ops: [{ op: "morph", target: { slot: "L7" }, html: "" }],
        }),
    ],
    [
      "a stream with no reader to read it",
      () => new Response("", { headers: { "content-type": "text/event-stream" } }),
    ],
  ])("loads the page hard on %s", async (_name, reply) => {
    const { router, host, ends } = setup();
    serve(reply());
    await router.visit("/b/");
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
    expect(ends.at(-1)!.status).toBe("hard");
  });

  it.each([
    ["/login/?next=/b/", `${location.origin}/login/?next=/b/`],
    ["https://id.example/out", "https://id.example/out"],
    ["javascript:alert(1)", undefined],
  ])("follows the visit op of a clearing answer to %s", async (href, landed) => {
    const keeper = stubKeeper();
    const { router, host, ends } = setup({ keeper });
    const visit = { version: "", ops: [{ op: "visit", href }] };
    serve(answer(visit, { "X-Next-Router": "clear" }));
    await router.visit("/b/");
    expect(keeper.flush).toHaveBeenCalledTimes(1);
    expect(host.assigned).toEqual(landed === undefined ? [] : [landed]);
    expect(ends.at(-1)!.status).toBe("hard");
  });

  it("names the script a DEBUG server loads the page for in the console", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const { router, host } = setup();
    const dropped = { script: "<script>", template: "pages/b/template.djx" };
    const visit = { version: "", ops: [{ op: "visit", href: "/b/" }], dropped };
    serve(answer(visit));
    await router.visit("/b/");
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
    expect(warn).toHaveBeenCalledWith(
      expect.stringContaining("could not run"),
      dropped,
    );
  });

  it("keeps every request of a visit on this origin", async () => {
    const { router } = setup();
    const fetch = serve(
      answer(envelope(undefined, "/b/", { shared: true })),
      answer(envelope("<main><h1>C</h1></main>", "/c/")),
      new Response("<p></p>", { headers: { "content-type": "text/html" } }),
    );
    await router.visit("/b/");
    await router.visit("/c/");
    await router.visit("/b/");
    expect(calls[2]!.headers.has("X-Next-Navigate")).toBe(false);
    expect(fetch.mock.calls.map(([, init]) => init.mode)).toEqual([
      "same-origin",
      "same-origin",
      "same-origin",
    ]);
  });

  it("drops a malformed frame after the first one landed", async () => {
    const { router, host, ends } = setup();
    createReader({ ...kernel, onReady: () => undefined });
    const frame = JSON.stringify({ e: envelope() });
    serve(
      new Response(`event: patch\ndata: ${frame}\n\nevent: patch\ndata: {\n\n`, {
        headers: { "content-type": "text/event-stream" },
      }),
    );
    await router.visit("/b/");
    expect(heading()).toBe("B");
    expect(host.assigned).toEqual([]);
    expect(ends.at(-1)!.status).toBe("complete");
  });

  it("loads the page hard on a malformed first frame", async () => {
    const { router, host } = setup();
    createReader({ ...kernel, onReady: () => undefined });
    serve(
      new Response("event: patch\ndata: {\n\n", {
        headers: { "content-type": "text/event-stream" },
      }),
    );
    await router.visit("/b/");
    expect(heading()).toBe("Home");
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
  });

  it("reports a refused request and loads the requested href hard", async () => {
    const { router, host, events } = setup();
    serve(() => Promise.reject(new TypeError("Failed to fetch")));
    await router.visit("/b/");
    expect(events).toContain("error");
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
  });

  it.each([
    ["a page without the slot", "<main><h1>Home</h1></main>"],
    [
      "markers under two parents",
      "<div><!--nx:s L1 S1--><main><h1>Home</h1></main></div><!--/nx:s L1 S1-->",
    ],
  ])("loads the page hard on %s", async (_name, page) => {
    const { router, host } = setup({ page });
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
    expect(heading()).toBe("Home");
  });

  it("reports an envelope the applier refused and loads the page hard", async () => {
    const { router, host, events } = setup();
    serve(answer(envelope()));
    document.addEventListener(
      "partial:before-apply",
      (event) => event.preventDefault(),
      { signal: listening.signal },
    );
    await router.visit("/b/");
    expect(events).toContain("error");
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
  });

  it("morphs the children of the body when the answer targets it", async () => {
    const { router } = setup({
      router: {},
      layouts: [],
      page: '<header id="top">Old</header><main><p>one</p></main>',
    });
    serve(
      answer(bodied('<header id="top">New</header><main><p>two</p></main>', "/b/")),
      answer(envelope()),
    );
    const header = document.getElementById("top");
    await router.visit("/b/");
    expect(document.getElementById("top")).toBe(header);
    expect(header!.textContent).toBe("New");
    expect(document.querySelector("main p")!.textContent).toBe("two");
    await router.visit("/c/");
    expect(calls[1]!.headers.get("X-Next-Layouts")).toBe("L2.D2");
  });

  it("replaces the response id of each layout the answer does not keep", async () => {
    const { router } = setup();
    serve(
      answer({
        ...envelope("<main><!--nx:s L3 S9--><p>x</p><!--/nx:s L3 S9--></main>"),
        layouts: [
          ["L1", "D1", null],
          ["L3", "D3", "S9"],
          ["L4", "D4", null],
        ],
      }),
      answer({
        ...envelope(),
        ops: [
          { op: "morph", target: { slot: "L3" }, html: "<p>y</p>" },
          { op: "url", action: "push", href: "/c/" },
        ],
        layouts: [
          ["L1", "D1", null],
          ["L3", "D3", null],
        ],
      }),
    );
    await router.visit("/b/");
    await router.visit("/c/");
    expect(calls[1]!.headers.get("X-Next-Layouts")).toBe("L1.D1,L3.D3,L4.D4");
    expect(document.body.innerHTML).toContain(
      '<!--nx:s L3 S9--><p tabindex="-1">y</p><!--/nx:s L3 S9-->',
    );
  });

  it("declares no more layouts than the server reads", async () => {
    const layouts = Array.from({ length: MAX_LAYOUTS + 3 }, (_, index) => [
      `L${index}`,
      "D",
      "S",
    ]);
    const { router } = setup({ layouts });
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(calls[0]!.headers.get("X-Next-Layouts")!.split(",")).toHaveLength(
      MAX_LAYOUTS,
    );
  });

  it("declares no more bytes than the server reads", async () => {
    const layouts = Array.from({ length: 40 }, (_, index) => [
      `${index}`.padStart(16, "0"),
      "d".repeat(32),
      "s",
    ]);
    const { router } = setup({ layouts });
    serve(answer(envelope()));
    await router.visit("/b/");
    const declared = calls[0]!.headers.get("X-Next-Layouts")!;
    expect(declared.split(",")).toHaveLength(20);
    expect(declared.length).toBeLessThanOrEqual(1024);
  });

  it("asserts the version and the protocol of its payload from the first visit", async () => {
    const { router } = setup({ context: { $version: "v1" } });
    surface.ready();
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(calls[0]!.headers.get("X-Next-Version")).toBe("v1");
    expect(calls[0]!.headers.get("X-Next-Protocol")).toBe("2");
  });

  it("lands the first frame of a streamed navigation through the reader", async () => {
    const { router, events } = setup();
    createReader({ ...kernel, onReady: () => undefined });
    const frame = JSON.stringify({ e: envelope() });
    serve(
      new Response(`event: patch\ndata: ${frame}\n\n`, {
        headers: { "content-type": "text/event-stream" },
      }),
    );
    await router.visit("/b/");
    expect(calls[0]!.headers.get("Accept")).toBe(STREAM_ACCEPT);
    expect(heading()).toBe("B");
    expect(events).toEqual(["end", "before", "start", "before-swap", "commit", "end"]);
  });

  it("marks a boundary of the new slot the stream never filled as incomplete", async () => {
    const { router } = setup();
    createReader({ ...kernel, onReady: () => undefined });
    const html =
      '<main><h1>B</h1><div id="w" data-next-boundary="w" ' +
      'data-next-state="loading"></div></main>';
    const frame = JSON.stringify({ e: envelope(html) });
    serve(
      new Response(`event: patch\ndata: ${frame}\n\nevent: end\ndata: 1\n\n`, {
        headers: { "content-type": "text/event-stream" },
      }),
    );
    await router.visit("/b/");
    const boundary = document.getElementById("w")!;
    expect(boundary.getAttribute("data-next-state")).toBe("error");
    expect(boundary.getAttribute("data-next-error")).toBe("incomplete");
  });

  it("loads the reader the payload names when a navigation streams", async () => {
    const load = vi.fn<Load>((name) => {
      if (name === "boundaries") createReader({ ...kernel, onReady: () => undefined });
      return Promise.resolve(undefined);
    });
    const { router } = setup({
      router: { ...SETTINGS, boundaries: "/r.js" },
      kernel: { load },
    });
    const frame = JSON.stringify({ e: envelope() });
    serve(
      new Response(`event: patch\ndata: ${frame}\n\n`, {
        headers: { "content-type": "text/event-stream" },
      }),
    );
    await router.visit("/b/");
    expect(calls[0]!.headers.get("Accept")).toBe(STREAM_ACCEPT);
    expect(load).toHaveBeenCalledWith("boundaries", "/r.js");
    expect(heading()).toBe("B");
  });

  it("reads the content type of a custom partial backend", async () => {
    const type = "application/x-custom+json";
    const { router } = setup({ router: { ...SETTINGS, type } });
    serve(
      new Response(JSON.stringify(envelope()), { headers: { "content-type": type } }),
    );
    await router.visit("/b/");
    expect(heading()).toBe("B");
  });

  it("applies a layer answer without layouts when plain links may open layers", async () => {
    const { router, host, events } = setup({
      router: { ...SETTINGS, intercept: "links" },
    });
    const opened = { version: "", ops: [{ op: "layer.open", href: "/b/", zone: "z" }] };
    serve(answer(opened), () => new Promise(() => undefined));
    await router.visit("/b/");
    expect(document.querySelector('dialog [data-next-zone="z"]')).not.toBeNull();
    expect(calls.map(({ url }) => url)).toEqual([resolved("/b/"), resolved("/b/")]);
    expect(kernel.pages.pathFor(document.body)).toBe("/");
    expect(host.assigned).toEqual([]);
    expect(events).not.toContain("commit");
  });

  it.each([
    ["links", [{ op: "event", name: "opened" }]],
    ["opt_in", [{ op: "layer.open", href: "/b/", zone: "z" }]],
  ])("loads hard an answer without layouts under %s", async (intercept, ops) => {
    const { router, host } = setup({ router: { ...SETTINGS, intercept } });
    serve(answer({ version: "", ops }));
    await router.visit("/b/");
    expect(surface.layers.size()).toBe(0);
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
  });

  it("drops the page-owned context keys the new page does not set", async () => {
    const { router, context } = setup({ context: { page: "a", kept: 1 } });
    serve(
      answer(
        envelope(undefined, "/b/", {
          ops: [
            { op: "morph", target: { slot: "L1" }, html: "<main></main>" },
            { op: "context", data: { kept: 2 }, replace: true },
            { op: "context", data: { other: 3 } },
            { op: "context", data: "nope", replace: true },
            { op: "url", action: "push" },
          ],
        }),
      ),
    );
    await router.visit("/b/");
    expect(context.kept).toBe(2);
    expect(context.other).toBe(3);
    expect(context.page).toBeUndefined();
    expect(context.$router).toBe(SETTINGS);
  });

  it.each([
    ["names none", { op: "url", action: "push" }, []],
    // An op that fails leaves the page half applied, as any other one does.
    ["parses as no URL", { op: "url", href: "https://[::1" }, ["/b/?q=1"]],
  ])(
    "gives a page whose own address %s that of its visit",
    async (_name, url, loads) => {
      const { router, host } = setup();
      const morph = { op: "morph", target: { slot: "L1" }, html: "<main></main>" };
      serve(answer(envelope(undefined, "/b/", { ops: [morph, url] })));
      const { length } = history;
      await router.visit("/b/?q=1");
      expect(location.pathname + location.search).toBe("/b/?q=1");
      expect(history.length - length).toBe(1);
      expect(host.assigned).toEqual(loads.map(resolved));
    },
  );

  it("rotates the csrf token and flushes the history", async () => {
    const keeper = stubKeeper();
    const { router } = setup({ keeper });
    const setCsrf = vi.spyOn(surface, "setCsrf");
    const csrf = { header: "X-CSRFToken", token: "t2" };
    serve(answer(envelope(undefined, "/b/", { csrf })));
    await router.visit("/b/");
    expect(setCsrf).toHaveBeenCalledExactlyOnceWith(csrf);
    expect(keeper.flush).toHaveBeenCalledTimes(1);
  });

  it("strips the scripts of the new slot and keeps its data blocks", async () => {
    const { router } = setup();
    const html =
      '<main><script id="s">0</script><script type="application/ld+json">{}</script>' +
      "<template><script>0</script></template></main>";
    serve(answer(envelope(html)));
    await router.visit("/b/");
    expect(document.querySelectorAll("main script")).toHaveLength(1);
    expect(document.querySelector("main script")!.getAttribute("type")).toBe(
      "application/ld+json",
    );
    expect(document.querySelector("main template")!.innerHTML).toBe("");
  });

  it("closes the open layers and replaces their entry instead of pushing", async () => {
    const { router } = setup();
    serve(answer(envelope()));
    const closed = await openLayer();
    void surface.layers.open(null, undefined, "bare");
    const length = history.length;
    await router.visit("/b/");
    expect(closed).toEqual(["navigate", "navigate"]);
    expect(history.length).toBe(length);
    expect(location.pathname).toBe("/b/");
  });

  it("adds its entry over a layer that wrote none", async () => {
    const { router } = setup();
    serve(answer(envelope()));
    void surface.layers.open(null, undefined, "bare");
    const { length } = history;
    await router.visit("/b/");
    expect([surface.layers.size(), history.length - length]).toEqual([0, 1]);
  });
});

describe("the progress bar", () => {
  it("draws the bar once with the nonce of the runtime", () => {
    const boots: (() => void)[] = [];
    setup({
      router: { ...SETTINGS, progress: true },
      kernel: {
        nonce: "n0",
        onReady: (listener) => {
          boots.push(listener);
          listener();
        },
      },
    });
    boots[0]!();
    const sheets = document.head.querySelectorAll("style");
    expect(sheets).toHaveLength(1);
    expect(sheets[0]!.nonce).toBe("n0");
    expect(sheets[0]!.textContent).toBe(PROGRESS);
  });

  it("draws none when the setting is off", () => {
    setup({ router: { ...SETTINGS, progress: false } });
    expect(document.head.querySelector("style")).toBeNull();
  });

  it("draws one without a nonce on a page that has none", () => {
    setup({ router: { ...SETTINGS, progress: true } });
    expect(document.head.querySelector("style")!.hasAttribute("nonce")).toBe(false);
  });
});

describe("the history seam", () => {
  it("snapshots the slot it leaves unless the page refuses snapshots", async () => {
    const keeper = stubKeeper();
    const { router } = setup({ keeper });
    serve(
      answer(envelope(), { "X-Next-Router": "no_snapshot" }),
      answer(envelope("<main><h1>C</h1></main>", "/c/")),
    );
    await router.visit("/b/");
    await router.visit("/c/");
    expect(keeper.leave.mock.calls).toEqual([[{ slot: "L1" }], [undefined]]);
  });

  it("keeps no snapshot of a document that refuses snapshots", async () => {
    const keeper = stubKeeper();
    const { router } = setup({ router: { ...SETTINGS, snapshot: false }, keeper });
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(keeper.leave).toHaveBeenCalledWith(undefined);
  });

  it("flushes and keeps no snapshot of the page an answer clears", async () => {
    const keeper = stubKeeper();
    const { router } = setup({ keeper });
    serve(answer(envelope(), { "X-Next-Router": "clear" }));
    await router.visit("/b/");
    expect(keeper.flush).toHaveBeenCalledTimes(1);
    expect(keeper.leave).toHaveBeenCalledWith(undefined);
  });

  it("flushes as a mutation starts and ends, and on a clearing response", async () => {
    const keeper = stubKeeper();
    const { router } = setup({ keeper });
    const patches = (): Response => answer({ version: "", ops: [] });
    serve(patches(), patches(), patches());
    await surface.fetch({ url: "/p/", zone: "flash" });
    await surface.fetch({ url: "/p/", method: "POST", abortable: true });
    expect(keeper.flush).not.toHaveBeenCalled();
    const sent = surface.fetch({ url: "/p/", method: "POST" });
    expect(keeper.flush).toHaveBeenCalledTimes(1);
    await sent;
    expect(keeper.flush).toHaveBeenCalledTimes(2);
    const cleared = new Response("", { headers: { "X-Next-Router": "clear" } });
    surface.apply({ version: "", ops: [] }, { response: new Response("") });
    surface.apply({ version: "", ops: [] });
    expect(keeper.flush).toHaveBeenCalledTimes(2);
    surface.apply({ version: "", ops: [] }, { response: cleared });
    expect(keeper.flush).toHaveBeenCalledTimes(3);
    router.flush();
    expect(keeper.flush).toHaveBeenCalledTimes(4);
    expect(keeper.drop.mock.calls).toEqual([[undefined], [true], [undefined], [true]]);
  });

  it("loads the intent chunk and the reader on idle through the runtime's loader", () => {
    vi.useFakeTimers();
    const load = vi.fn<Load>(() => Promise.resolve(undefined));
    setup({
      router: { ...SETTINGS, links: null, intent: "/i.js", boundaries: "/r.js" },
      kernel: { load },
    });
    expect(load).not.toHaveBeenCalled();
    vi.runOnlyPendingTimers();
    expect(load.mock.calls).toEqual([
      ["intent", "/i.js"],
      ["boundaries", "/r.js"],
    ]);
  });

  it("asks for an idle callback with a deadline where the browser has one", () => {
    const idle = vi.fn<(run: () => void, options: IdleRequestOptions) => number>(
      () => 1,
    );
    vi.stubGlobal("requestIdleCallback", idle);
    const load = vi.fn<Load>(() => Promise.resolve(undefined));
    setup({ router: { ...SETTINGS, links: null }, kernel: { load } });
    expect(idle).toHaveBeenCalledTimes(1);
    expect(idle.mock.calls[0]![1]).toEqual({ timeout: 2000 });
    expect(load).not.toHaveBeenCalled();
    idle.mock.calls[0]![0]();
    expect(load).toHaveBeenCalledTimes(2);
  });
});

describe("the reader on idle", () => {
  it("loads the reader once idle and reuses it for a streamed navigation", async () => {
    const idle = vi.fn<(run: () => void) => number>(() => 1);
    vi.stubGlobal("requestIdleCallback", idle);
    let land: () => void = () => undefined;
    const landing = new Promise<never>((done) => {
      land = () => {
        createReader({ ...kernel, onReady: () => undefined });
        done(true as never);
      };
    });
    const load = vi.fn<Load>((name) =>
      name === "boundaries" ? landing : Promise.resolve(undefined),
    );
    const { router } = setup({
      router: { ...SETTINGS, boundaries: "/r.js" },
      kernel: { load },
    });
    idle.mock.calls[0]![0]();
    const frame = JSON.stringify({ e: envelope() });
    serve(
      new Response(`event: patch\ndata: ${frame}\n\n`, {
        headers: { "content-type": "text/event-stream" },
      }),
    );
    const visit = router.visit("/b/");
    const boundaries = (): unknown[] =>
      load.mock.calls.filter(([name]) => name === "boundaries");
    await vi.waitFor(() => expect(boundaries()).toHaveLength(2));
    land();
    await visit;
    expect(heading()).toBe("B");
  });

  it("asks for no reader on idle once one has landed", () => {
    const idle = vi.fn<(run: () => void) => number>(() => 1);
    vi.stubGlobal("requestIdleCallback", idle);
    const load = vi.fn<Load>(() => Promise.resolve(undefined));
    setup({
      router: { ...SETTINGS, links: null, boundaries: "/r.js" },
      kernel: { load },
    });
    createReader({ ...kernel, onReady: () => undefined });
    idle.mock.calls[0]![0]();
    expect(load.mock.calls.map(([name]) => name)).toEqual(["intent"]);
  });
});

describe("history and the pop answer", () => {
  it.each([
    ["names an entry without a state", null, { next: 1, page: NAME, key: NAME }],
    ["keeps the names of a reload", { next: 1, page: "p", key: "k" }, undefined],
    ["leaves a state of the page alone", { app: 1 }, undefined],
  ])("%s as it boots", (_name, state, named) => {
    setup({ state });
    expect(history.state).toEqual(named ?? state);
  });

  it("reads no settings from a payload without them", async () => {
    const { router } = setup({ context: { $router: undefined }, layouts: null });
    serve(answer(bodied("<main><h1>B</h1></main>", "/b/")));
    await router.visit("/b/");
    expect(calls[0]!.headers.get("X-Next-Layouts")).toBe("");
    expect(heading()).toBe("B");
  });

  it("revalidates a popped entry the history holds no snapshot of", async () => {
    const { router } = setup({ keeper: { pop: vi.fn(() => undefined) } });
    serve(answer(envelope()), answer(envelope("<main><h1>Fresh</h1></main>", "/")));
    const home = history.state as Entry;
    await router.visit("/b/");
    const length = history.length;
    await back(home);
    expect(heading()).toBe("Fresh");
    expect(history.length).toBe(length);
    expect(reload).not.toHaveBeenCalled();
    expect(calls[1]!.headers.get("X-Next-Origin")).toBe("/");
    expect(calls[1]!.headers.get("X-Next-Layouts")).toBe("L1.D1");
    expect(scrolled).toHaveBeenCalledWith(0, 0);
  });

  it("hands a pop to the history chunk and places the scroll it did not restore", async () => {
    const keeper = stubKeeper();
    const { router } = setup({ keeper });
    serve(answer(envelope()), answer(envelope("<main><h1>Home</h1></main>", "/")));
    await router.visit("/b/");
    const done = settled();
    await traverse(-1);
    await done;
    expect(keeper.pop.mock.calls).toEqual([[true, expect.any(Function)]]);
    expect(keeper.place.mock.calls).toEqual([[]]);
    expect(keeper.leave).toHaveBeenCalledTimes(1);
  });

  it("drops the page of a pop as the visitor comes back to the one on screen", async () => {
    const keeper = stubKeeper();
    const hop = vi.fn<History["hop"]>();
    const { router, ends } = setup({ keeper: { ...keeper, hop } });
    const [reply] = held();
    serve(answer(envelope()), reply);
    await router.visit("/b/");
    const { key } = kernel.pages.base();
    await traverse(-1);
    expect(calls[1]!.signal!.aborted).toBe(false);
    await traverse(1);
    expect(calls[1]!.signal!.aborted).toBe(true);
    expect(hop).toHaveBeenCalledExactlyOnceWith(key, false);
    expect(ends.at(-1)).toMatchObject({ status: "superseded" });
    expect([heading(), location.pathname]).toEqual(["B", "/b/"]);
  });

  it("visits and pops over a history in memory, the one of the browser left alone", async () => {
    const { router, ends, navigation } = setup({
      keeper: { pop: vi.fn(() => undefined) },
    });
    const shell = memoryHistory();
    navigation.configure({ history: shell });
    const { length } = history;
    serve(answer(envelope()), answer(envelope("<main><h1>Home</h1></main>", "/")));
    await router.visit("/b/");
    expect(shell.urls()).toEqual([resolved("/"), resolved("/b/")]);
    const closed = await openLayer();
    expect(shell.url()).toBe(resolved("/pick/"));
    shell.go(-1);
    expect([closed, heading()]).toEqual([["popstate"], "B"]);
    const done = settled();
    shell.go(-1);
    await done;
    expect([heading(), kernel.pages.pathFor()]).toEqual(["Home", "/"]);
    expect(ends.at(-1)).toMatchObject({ status: "complete" });
    expect([history.length, location.pathname]).toEqual([length, "/"]);
  });

  it("keeps the page of a pop on its way for a jump to a fragment meanwhile", async () => {
    const { router } = setup({ keeper: { pop: vi.fn(() => undefined) } });
    const [reply, release] = held();
    serve(answer(envelope()), reply);
    await router.visit("/b/");
    await traverse(-1);
    await jumpTo("#end");
    expect(calls[1]!.signal!.aborted).toBe(false);
    release(answer(envelope("<main><h1>Home</h1></main>", "/")));
    await vi.waitFor(() => expect(heading()).toBe("Home"));
    expect(location.pathname + location.hash).toBe("/#end");
  });

  it("lands the page of a pop under a layer opened meanwhile", async () => {
    const { router } = setup({ keeper: { pop: vi.fn(() => undefined) } });
    const [reply, release] = held();
    serve(answer(envelope()), reply);
    await router.visit("/b/");
    await traverse(-1);
    await openLayer();
    release(answer(envelope("<main><h1>Home</h1></main>", "/")));
    await vi.waitFor(() => expect(heading()).toBe("Home"));
    expect([location.pathname, surface.layers.size()]).toEqual(["/pick/", 1]);
    surface.layers.close({ dismiss: true });
    expect([location.pathname, document.title]).toEqual(["/", "Page /"]);
  });

  it("asks for a page over the one on screen, not over the one a pop brings", async () => {
    const { router } = setup({ keeper: { pop: vi.fn(() => undefined) } });
    const [page, home] = ["/c/", "/"].map((href) => answer(envelope(undefined, href)));
    serve(answer(envelope()), held()[0], page!, home!);
    await router.visit("/b/");
    await traverse(-1);
    await router.visit("/c/");
    expect(calls.map(({ headers }) => headers.get("X-Next-Origin"))).toEqual([
      "/",
      "/",
      "/b/",
    ]);
    const done = settled();
    await traverse(-1);
    await done;
    expect(location.pathname).toBe("/");
  });

  it("asks nothing for a pop the history chunk restored from a fresh snapshot", async () => {
    const keeper = stubKeeper(undefined, true);
    const { router } = setup({ keeper });
    serve(answer(envelope()));
    const home = history.state as Entry;
    await router.visit("/b/");
    const ended = vi.fn();
    document.addEventListener("router:end", ended, { signal: listening.signal });
    pop(home);
    await wait(10);
    expect(calls).toHaveLength(1);
    expect(ended).not.toHaveBeenCalled();
    expect(keeper.pop).toHaveBeenCalledTimes(1);
  });

  it("revalidates a pop the history chunk restored from a stale snapshot", async () => {
    const keeper = stubKeeper(undefined, false);
    const { router } = setup({ keeper });
    serve(answer(envelope()), answer(envelope("<main><h1>Home</h1></main>", "/")));
    const home = history.state as Entry;
    await router.visit("/b/");
    scrolled.mockClear();
    await back(home);
    expect(calls).toHaveLength(2);
    expect(keeper.place).not.toHaveBeenCalled();
    expect(scrolled).not.toHaveBeenCalled();
  });

  it("goes back to a zone-pushed entry by its snapshot, and requests one without", async () => {
    const { router } = setup();
    const main = (name: string): string => `<main><h1>${name}</h1></main>`;
    serve(answer(envelope()), answer(envelope(main("First"), "/")));
    const url = { op: "url", action: "push", href: "/?q=1" };
    const inner = { op: "inner", target: { css: "main" }, html: "<h1>Q</h1>" };
    surface.apply({ version: "", ops: [url, inner] });
    expect(history.state).toEqual({ next: 1, page: NAME, key: NAME });
    await router.visit("/b/");
    await traverse(-1);
    expect([heading(), location.search, calls.length]).toEqual(["Q", "?q=1", 1]);
    const done = settled();
    await traverse(-1);
    await done;
    expect([heading(), location.search, calls.length]).toEqual(["First", "", 2]);
    expect(reload).not.toHaveBeenCalled();
  });

  it("pops to an entry of the release before this one with a request", async () => {
    setup();
    serve(answer(envelope("<main><h1>X</h1></main>", "/x/")));
    await back({ next: 1, kind: "nav", key: "k" }, "/x/");
    expect(heading()).toBe("X");
    expect(kernel.pages.base()).toMatchObject({ page: "k", key: "k" });
  });

  it("leaves a pop to an entry it never wrote to the runtime", async () => {
    const { router } = setup();
    const fetch = serve(answer(envelope()));
    await router.visit("/b/");
    pop(null, "/x/");
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("scrolls between the fragments of a page and asks for nothing", async () => {
    setup({ page: `${PAGE}<p id="frag">f</p><a id="l" href="#frag">to</a>` });
    const fetch = serve();
    vi.stubGlobal("scrollY", 300);
    expect(click(document.getElementById("l")!)).toBe(false);
    vi.stubGlobal("scrollY", 900);
    await jumpTo("#frag");
    expect(intoView).toHaveBeenCalledTimes(1);
    await traverse(-1);
    expect(scrolled.mock.calls).toEqual([[0, 300]]);
    expect(fetch).not.toHaveBeenCalled();
    expect(reload).not.toHaveBeenCalled();
  });

  it("saves the scroll ahead of a visit that only jumps on the page", async () => {
    const jump = vi.fn<History["jump"]>();
    const { router, host } = setup({ keeper: { jump } });
    host.jump = () => expect(jump).toHaveBeenCalledTimes(1);
    await router.visit("#frag");
    expect(jump).toHaveBeenCalledTimes(1);
  });

  it("brings the page back at the fragment entry the browser made on it", async () => {
    const { router } = setup({ keeper: { pop: vi.fn(() => undefined) } });
    serve(answer(envelope()), answer(envelope("<main><h1>Home</h1></main>", "/")));
    const { page, key } = kernel.pages.base();
    await jumpTo("#part");
    expect(history.state).toEqual({ next: 1, page, key: NAME });
    expect((history.state as Entry).key).not.toBe(key);
    await router.visit("/b/");
    const done = settled();
    await traverse(-1);
    await done;
    expect(reload).not.toHaveBeenCalled();
    expect([heading(), location.hash]).toEqual(["Home", "#part"]);
  });

  it("shows its own page on each Back past a batch and a filter of it", async () => {
    const { router } = setup();
    const move = (href: string, action: "push" | "replace", quiet = false): void =>
      kernel.pages.move(document.body, resolved(href), action, quiet);
    move("/?page=2", "replace", true);
    move("/?page=2&q=a", "replace");
    vi.stubGlobal("scrollY", 700);
    serve(answer(envelope()));
    await router.visit("/b/");
    scrolled.mockClear();
    await traverse(-1);
    expect([heading(), location.search]).toEqual(["Home", "?page=2&q=a"]);
    expect(scrolled).toHaveBeenCalledWith(0, 700);
    expect(calls).toHaveLength(1);
  });

  it("scrolls a pushed page to the top once the history chunk loaded", async () => {
    const { router } = setup();
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(scrolled.mock.calls).toEqual([[0, 0]]);
  });

  it("scrolls to a missing fragment once a later growth of the page brings it", async () => {
    const { router, host } = setup();
    serve(answer(envelope()));
    await router.visit("/b/#late");
    expect(scrolled.mock.calls).toEqual([[0, 0]]);
    expect(host.watching).toBe(1);
    host.grow();
    expect(scrolled).toHaveBeenCalledTimes(1);
    const into = vi.fn();
    document
      .querySelector("main")!
      .insertAdjacentHTML("beforeend", '<p id="late">x</p>');
    document.getElementById("late")!.scrollIntoView = into;
    host.grow();
    expect(into).toHaveBeenCalledTimes(1);
    expect(host.watching).toBe(0);
  });

  it("drops the wait of the visit it leaves when a pop restores a snapshot", async () => {
    const { router, host } = setup();
    serve(answer(envelope()));
    const home = history.state as Entry;
    await router.visit("/b/#late");
    expect(host.watching).toBe(1);
    pop(home);
    await wait(0);
    expect(heading()).toBe("Home");
    expect(host.watching).toBe(0);
    scrolled.mockClear();
    host.grow();
    expect(scrolled).not.toHaveBeenCalled();
  });

  it("drops the wait of the visit it leaves on a same-path pop", async () => {
    const { router, host } = setup();
    serve(answer(envelope()));
    const entry = history.state as Entry;
    await router.visit("/b/#late");
    expect(host.watching).toBe(1);
    pop(entry, "/b/");
    expect(host.watching).toBe(0);
    scrolled.mockClear();
    host.grow();
    expect(scrolled).not.toHaveBeenCalled();
  });

  it.each(["wheel", "keydown", "mousedown", "touchstart"])(
    "stops waiting for the page to grow on %s",
    async (type) => {
      const { router, host } = setup();
      serve(answer(envelope()));
      await router.visit("/b/#late");
      expect(host.watching).toBe(1);
      dispatchEvent(new Event(type));
      expect(host.watching).toBe(0);
    },
  );

  it("stops waiting for the page to grow at its deadline", async () => {
    const { router, host } = setup();
    serve(answer(envelope()));
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const visit = router.visit("/b/#late");
    await vi.advanceTimersByTimeAsync(0);
    await visit;
    expect(host.watching).toBe(1);
    vi.advanceTimersByTime(4_999);
    expect(host.watching).toBe(1);
    vi.advanceTimersByTime(1);
    expect(host.watching).toBe(0);
  });

  it("stops waiting on a scroll it did not make, not on one it did", async () => {
    const { router, host } = setup();
    serve(answer(envelope()));
    await router.visit("/b/#late");
    dispatchEvent(new Event("scroll"));
    expect(host.watching).toBe(1);
    host.grow();
    vi.stubGlobal("scrollY", 40);
    dispatchEvent(new Event("scroll"));
    expect(host.watching).toBe(0);
  });

  it("restores a saved scroll that lands as the page grows, then stops", () => {
    sessionStorage.setItem("nx:scroll", JSON.stringify([["kept", [300]]]));
    serve();
    const { host } = setup({ state: { next: 1, kind: "nav", key: "kept" } });
    expect(scrolled.mock.calls.at(-1)).toEqual([0, 300]);
    expect(host.watching).toBe(1);
    host.grow();
    expect(host.watching).toBe(1);
    vi.stubGlobal("scrollY", 300);
    host.grow();
    expect(host.watching).toBe(0);
  });
});

describe("the navigated event of a pop", () => {
  const HOME = envelope("<main><h1>Home</h1></main>", "/");

  function recorded(events: string[]): Detail[] {
    const details: Detail[] = [];
    document.addEventListener(
      "next:navigated",
      (event) => {
        const { path, title, action } = (event as CustomEvent<Detail>).detail;
        events.push("navigated");
        details.push({ path, title, action });
      },
      { signal: listening.signal },
    );
    return details;
  }

  async function left(router: Router, events: string[]): Promise<Entry> {
    const home = history.state as Entry;
    await router.visit("/b/");
    events.length = 0;
    return home;
  }

  it("fires once with the title of the revalidated page", async () => {
    const { router, events } = setup({ keeper: { pop: vi.fn(() => undefined) } });
    serve(answer(envelope()), answer(HOME));
    const home = await left(router, events);
    const details = recorded(events);
    const done = back(home);
    expect(details).toEqual([]);
    await done;
    expect(details).toEqual([{ path: "/", title: "Page /", action: "pop" }]);
    expect(events).toEqual(["start", "before-swap", "navigated", "commit", "end"]);
  });

  it("fires once with the title of a restored snapshot", async () => {
    const { router, events } = setup();
    serve(answer(envelope()));
    const home = await left(router, events);
    const details = recorded(events);
    pop(home);
    await wait(0);
    expect(heading()).toBe("Home");
    expect(details).toEqual([{ path: "/", title: "Home", action: "pop" }]);
    expect(events).toEqual(["navigated"]);
  });

  it("fires once for a streamed revalidation", async () => {
    const { router, events } = setup({ keeper: { pop: vi.fn(() => undefined) } });
    createReader({ ...kernel, onReady: () => undefined });
    const frame = JSON.stringify({ e: HOME });
    serve(
      answer(envelope()),
      new Response(`event: patch\ndata: ${frame}\n\nevent: end\ndata: 1\n\n`, {
        headers: { "content-type": "text/event-stream" },
      }),
    );
    const home = await left(router, events);
    const details = recorded(events);
    await back(home);
    expect(details).toEqual([{ path: "/", title: "Page /", action: "pop" }]);
    expect(events).toEqual(["start", "before-swap", "navigated", "commit", "end"]);
  });

  it("stays a pop when the revalidation redirects", async () => {
    const { router, events } = setup({ keeper: { pop: vi.fn(() => undefined) } });
    serve(answer(envelope()), answer(envelope("<main><h1>Home</h1></main>", "/home/")));
    const home = await left(router, events);
    const details = recorded(events);
    await back(home);
    expect(details).toEqual([{ path: "/home/", title: "Page /home/", action: "pop" }]);
  });

  it("leaves a pop the next visit supersedes to that visit", async () => {
    const { router, events } = setup({ keeper: { pop: vi.fn(() => undefined) } });
    let release = (): void => undefined;
    serve(
      answer(envelope()),
      (signal) =>
        new Promise((resolve, reject) => {
          release = () => resolve(answer(HOME));
          signal?.addEventListener("abort", () => reject(signal.reason as Error));
        }),
      answer(envelope("<main><h1>C</h1></main>", "/c/")),
    );
    const home = await left(router, events);
    const details = recorded(events);
    pop(home);
    await wait(0);
    expect(calls).toHaveLength(2);
    await router.visit("/c/");
    release();
    expect(details).toEqual([{ path: "/c/", title: "Page /c/", action: "push" }]);
  });

  it("lands a pop within its popstate, ahead of a visit the same task starts", async () => {
    const { router, events } = setup();
    serve(answer(envelope()), answer(envelope("<main><h1>C</h1></main>", "/c/")));
    const home = await left(router, events);
    const details = recorded(events);
    pop(home);
    expect(heading()).toBe("Home");
    await router.visit("/c/");
    await wait(0);
    expect(calls).toHaveLength(2);
    expect(details).toEqual([
      { path: "/", title: "Home", action: "pop" },
      { path: "/c/", title: "Page /c/", action: "push" },
    ]);
  });
});

describe("focus, announcement and progress", () => {
  it.each([
    ['<main><h1 id="t">B</h1></main>', "-1"],
    ['<section id="t" data-next-focus tabindex="0">S</section>', "0"],
    ['<main><h1>B</h1><div id="t" data-next-focus>F</div></main>', "-1"],
    ['<p id="t">plain</p>', "-1"],
  ])("moves focus into the new slot of %s", async (html, tabindex) => {
    const { router } = setup();
    serve(answer(envelope(html)));
    await router.visit("/b/");
    const target = document.getElementById("t")!;
    expect(document.activeElement).toBe(target);
    expect(target.getAttribute("tabindex")).toBe(tabindex);
    target.blur();
    expect(target.getAttribute("tabindex")).toBe(tabindex === "-1" ? null : "0");
  });

  it("focuses the new slot from script without a focus ring", async () => {
    const { router } = setup();
    const focus = vi.spyOn(HTMLElement.prototype, "focus");
    serve(answer(envelope('<main><h1 id="t">B</h1></main>')));
    await router.visit("/b/");
    expect(focus.mock.contexts).toContain(document.getElementById("t"));
    expect(focus).toHaveBeenCalledWith({ focusVisible: false, preventScroll: true });
  });

  it("announces the title when focus has nowhere to go", async () => {
    const { router } = setup();
    const empty = (href: string): Detail =>
      envelope(undefined, href, {
        ops: [
          { op: "morph", target: { slot: "L1" } },
          { op: "url", action: "push", href },
          { op: "meta", title: `Page ${href}` },
        ],
      });
    serve(answer(empty("/b/")), answer(empty("/c/")));
    const region = document.querySelector("[aria-live=polite]")!;
    expect(region.textContent).toBe("");
    expect(region.parentElement).toBe(document.documentElement);
    await router.visit("/b/");
    expect(region.textContent).toBe("Page /b/");
    const said = region.firstChild;
    await router.visit("/c/");
    expect(document.querySelectorAll("[aria-live=polite]")).toHaveLength(1);
    expect(region.textContent).toBe("Page /c/");
    expect(region.firstChild).not.toBe(said);
  });

  it("keeps the region that announces a page through a morph of the whole body", async () => {
    const { router } = setup();
    const region = document.querySelector("[aria-live=polite]")!;
    serve(answer(bodied("<!--all new-->", "/b/")));
    await router.visit("/b/");
    expect(document.body.innerHTML).toBe("<!--all new-->");
    expect(region.isConnected).toBe(true);
    expect(region.textContent).toBe(document.title);
    expect(document.title).not.toBe("");
  });

  it("keeps the scroll and focus of a link that asks to preserve them", async () => {
    setup({
      page: PAGE.replace(
        'id="b" href="/b/"',
        'id="b" href="/b/" data-next-scroll="preserve"',
      ),
    });
    serve(answer(envelope()));
    const done = settled();
    click(document.getElementById("b")!);
    await done;
    expect(scrolled).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(document.body);
  });

  it("lets custom focus and announce functions take over", async () => {
    const { router } = setup();
    const focus = vi.fn(() => false);
    const announce = vi.fn();
    router.configure({ focus, announce });
    router.configure({});
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(focus).toHaveBeenCalledWith([document.querySelector("main")]);
    expect(announce).toHaveBeenCalledWith("Page /b/");
  });

  it("marks the activated link at once and the document after the progress delay", async () => {
    setup();
    let release: (response: Response) => void = () => undefined;
    serve(() => new Promise<Response>((resolve) => (release = resolve)));
    vi.useFakeTimers();
    const link = document.getElementById("b")!;
    const done = settled();
    click(link);
    expect(link.hasAttribute("data-next-pending")).toBe(true);
    vi.advanceTimersByTime(149);
    expect(document.documentElement.hasAttribute("data-next-navigating")).toBe(false);
    vi.advanceTimersByTime(1);
    expect(document.documentElement.hasAttribute("data-next-navigating")).toBe(true);
    expect(document.body.getAttribute("aria-busy")).toBe("true");
    vi.useRealTimers();
    await vi.waitFor(() => expect(calls).toHaveLength(1));
    release(answer(envelope()));
    await done;
    expect(link.hasAttribute("data-next-pending")).toBe(false);
    expect(document.documentElement.hasAttribute("data-next-navigating")).toBe(false);
    expect(document.body.hasAttribute("aria-busy")).toBe(false);
  });

  it("keeps the marks of a newer visit when the one it superseded settles", async () => {
    setup({ page: `${PAGE}<a id="c" href="/c/">C</a>` });
    let release: (response: Response) => void = () => undefined;
    serve(
      (signal) =>
        new Promise<Response>((_resolve, reject) =>
          signal!.addEventListener("abort", () =>
            reject(new DOMException("aborted", "AbortError")),
          ),
        ),
      () => new Promise<Response>((resolve) => (release = resolve)),
    );
    const first = document.getElementById("b")!;
    const second = document.getElementById("c")!;
    const superseded = settled();
    click(first);
    click(second);
    expect((await superseded).status).toBe("superseded");
    expect(first.hasAttribute("data-next-pending")).toBe(true);
    expect(second.hasAttribute("data-next-pending")).toBe(true);
    const done = settled();
    release(answer(envelope("<main><h1>C</h1></main>", "/c/")));
    await done;
    expect(first.hasAttribute("data-next-pending")).toBe(false);
    expect(second.hasAttribute("data-next-pending")).toBe(false);
  });

  it("clears the progress once the first frame of a stream commits", async () => {
    const { router } = setup({ router: { ...SETTINGS, progress_delay: 0.05 } });
    createReader({ ...kernel, onReady: () => undefined });
    let finish = (): void => undefined;
    const frame = JSON.stringify({ e: envelope() });
    const body = new ReadableStream<Uint8Array<ArrayBuffer>>({
      start(controller) {
        controller.enqueue(
          new TextEncoder().encode(`event: patch\ndata: ${frame}\n\n`),
        );
        finish = () => controller.close();
      },
    });
    serve(new Response(body, { headers: { "content-type": "text/event-stream" } }));
    const committed = new Promise<void>((resolve) =>
      document.addEventListener("router:commit", () => resolve(), { once: true }),
    );
    const ended = vi.fn();
    document.addEventListener("router:end", ended, { signal: listening.signal });
    const visit = router.visit("/b/");
    await committed;
    await wait(80);
    expect(ended).not.toHaveBeenCalled();
    expect(document.documentElement.hasAttribute("data-next-navigating")).toBe(false);
    finish();
    await visit;
    expect(ended).toHaveBeenCalledTimes(1);
  });
});

describe("a visit and a mutation", () => {
  const MUTATION = { url: "/act/", method: "POST" };
  const CLEAR = { "X-Next-Router": "clear" };
  const at = (path: string): string => `${location.origin}${path}`;
  const urls = (): string[] => calls.map(({ url }) => url);
  const visits = (href: string): Detail => ({ op: "visit", href });

  function patches(
    ops: Detail[] = [],
    headers: Record<string, string> = {},
    extra: Detail = {},
  ): Response {
    return answer({ version: "", ops, ...extra }, headers);
  }

  // The answers in the order the requests leave, each one released by the case.
  function holding(count: number, options: Options = {}) {
    const answers = Array.from({ length: count }, held);
    serve(...answers.map(([reply]) => reply));
    const made = setup(options);
    const release = async (index: number, response: Response): Promise<void> => {
      answers[index]![1](response);
      await wait(0);
    };
    return { ...made, release };
  }

  const crumbs = envelope("<main><h1>B</h1></main>");

  it("asks for the visit again once the mutation left the page in place", async () => {
    const h = holding(3);
    const first = h.router.visit("/b/", { replace: true });
    const sent = surface.fetch(MUTATION);
    await first;
    expect(calls[0]!.signal!.aborted).toBe(true);
    expect(h.ends.at(-1)).toMatchObject({ status: "superseded" });
    await h.release(1, patches());
    await expect(sent).resolves.toMatchObject({ status: "ok" });
    const length = history.length;
    await h.release(2, answer(crumbs));
    expect(urls()).toEqual([at("/b/"), at("/act/"), at("/b/")]);
    expect(heading()).toBe("B");
    expect(history.length).toBe(length);
    expect(h.events.filter((name) => name === "before")).toHaveLength(1);
    expect(h.events.filter((name) => name === "start")).toHaveLength(2);
    expect(h.ends.at(-1)).toMatchObject({ status: "complete" });
    expect(h.host.assigned).toEqual([]);
  });

  it("names the form of a visit on its first start alone", async () => {
    const h = holding(3);
    const triggers: unknown[] = [];
    document.addEventListener(
      "router:start",
      (event) => triggers.push((event as CustomEvent<Detail>).detail.trigger),
      { signal: listening.signal },
    );
    document.body.insertAdjacentHTML("beforeend", '<form action="/b/"></form>');
    const form = document.querySelector<HTMLFormElement>('form[action="/b/"]')!;
    submit(form, null);
    const sent = surface.fetch(MUTATION);
    await wait(0);
    await h.release(1, patches());
    await sent;
    await h.release(2, answer(crumbs));
    expect(triggers).toEqual([form, undefined]);
  });

  it.each<[string, () => Response]>([
    [
      "an invalid form",
      () =>
        patches([], {}, { form: { uid: "u", valid: false, errors: { a: ["no"] } } }),
    ],
    ["a server error", () => new Response("boom", { status: 500 })],
  ])("leaves the visitor on the page with %s", async (_name, reply) => {
    const h = holding(2);
    void h.router.visit("/b/");
    void surface.fetch(MUTATION);
    await h.release(1, reply());
    await wait(0);
    expect(urls()).toEqual([at("/b/"), at("/act/")]);
    expect(heading()).toBe("Home");
    expect(document.documentElement.hasAttribute("data-next-navigating")).toBe(false);
    expect(kernel.once("")).toBe(true);
  });

  it("leaves for the mutation that asks to, the visit forgotten", async () => {
    const h = holding(2);
    void h.router.visit("/b/");
    void surface.fetch(MUTATION);
    await h.release(1, patches([visits("/done/")]));
    expect(h.host.assigned).toEqual([at("/done/")]);
    expect(calls).toHaveLength(2);
  });

  it("asks again when the mutation was told to stay where it is", async () => {
    const h = holding(3);
    void h.router.visit("/b/");
    void surface.fetch({ ...MUTATION, navigate: false });
    await h.release(1, patches([visits("/done/")]));
    await h.release(2, answer(crumbs));
    expect(heading()).toBe("B");
    expect(h.host.assigned).toEqual([]);
  });

  it.each([
    [
      "a refused mutation",
      { op: "visit", href: "/login/", refused: true },
      ["/login/"],
    ],
    ["one that moved the page", { op: "url", href: "/moved/" }, []],
  ])("never asks again after %s", async (_name, op, assigned) => {
    const h = holding(2);
    void h.router.visit("/b/");
    void surface.fetch(MUTATION);
    await h.release(1, patches([op]));
    expect(calls).toHaveLength(2);
    expect(h.host.assigned).toEqual(assigned.map(at));
  });

  it("is stopped once, whatever mutations follow", async () => {
    const h = holding(4);
    void h.router.visit("/b/");
    void surface.fetch(MUTATION);
    await h.release(1, patches());
    void surface.fetch({ ...MUTATION, url: "/next/" });
    expect(calls[2]!.signal!.aborted).toBe(false);
    await h.release(3, patches());
    expect(calls[2]!.signal!.aborted).toBe(false);
    await h.release(2, answer(crumbs));
    expect(heading()).toBe("B");
    expect(urls()).toEqual(["/b/", "/act/", "/b/", "/next/"].map(at));
    expect(h.seams.going()).toBe("");
  });

  it("is stopped by a form sent after an older one has ended", async () => {
    const h = holding(4);
    void surface.fetch(MUTATION);
    void h.router.visit("/b/");
    await h.release(0, patches());
    void surface.fetch({ ...MUTATION, url: "/next/" });
    expect(calls[2]!.signal!.aborted).toBe(true);
    await h.release(
      3,
      patches([], {}, { form: { uid: "u", valid: false, errors: {} } }),
    );
    expect([calls.length, heading()]).toEqual([4, "Home"]);
    expect(h.seams.going()).toBe("");
  });

  it("gives way to a visit asked while the mutation was in flight", async () => {
    const h = holding(4);
    void h.router.visit("/b/");
    void surface.fetch(MUTATION);
    void h.router.visit("/c/");
    await h.release(1, patches());
    await h.release(3, answer(envelope("<main><h1>C</h1></main>", "/c/")));
    expect(heading()).toBe("C");
    expect(urls()).toEqual([at("/b/"), at("/act/"), at("/c/"), at("/c/")]);
  });

  describe("a page asked for beside a mutation", () => {
    const page = (): Response => answer(envelope("<main><h1>Page</h1></main>"));

    it("is asked for again once that wrote before it came", async () => {
      const h = holding(3);
      void surface.fetch(MUTATION);
      void h.router.visit("/b/");
      await h.release(0, patches());
      expect(calls[1]!.signal!.aborted).toBe(true);
      expect(heading()).toBe("Home");
      const { length } = history;
      await h.release(2, page());
      expect([heading(), history.length]).toEqual(["Page", length + 1]);
      expect(urls()).toEqual([at("/act/"), at("/b/"), at("/b/")]);
      expect(h.events.filter((name) => name === "before")).toHaveLength(1);
      expect(h.seams.going()).toBe("");
    });

    it("is asked for again once, after the last mutation it was asked beside", async () => {
      const h = holding(4);
      void surface.fetch(MUTATION);
      void surface.fetch({ ...MUTATION, url: "/next/" });
      void h.router.visit("/b/");
      await h.release(0, patches());
      expect(calls).toHaveLength(3);
      await h.release(1, patches());
      await h.release(3, page());
      expect([calls.length, heading()]).toEqual([4, "Page"]);
    });

    it.each<[string, () => Response]>([
      [
        "was invalid",
        () => patches([], {}, { form: { uid: "u", valid: false, errors: {} } }),
      ],
      ["asked to leave", () => patches([visits("/done/")])],
    ])("goes on once the mutation %s", async (_name, reply) => {
      const h = holding(2);
      void surface.fetch(MUTATION);
      void h.router.visit("/b/");
      await h.release(0, reply());
      expect(calls[1]!.signal!.aborted).toBe(false);
      await h.release(1, page());
      expect([calls.length, heading()]).toEqual([2, "Page"]);
      expect(h.seams.going()).toBe("");
      expect(h.host.assigned).toEqual([]);
    });

    it("goes on past a mutation its lock dropped", async () => {
      const h = holding(3);
      const locked = { ...MUTATION, uid: "u" };
      void surface.fetch(locked);
      const twin = surface.fetch(locked);
      void h.router.visit("/b/");
      await expect(twin).resolves.toMatchObject({ status: "dropped" });
      await h.release(1, page());
      expect([calls.length, heading()]).toEqual([2, "Page"]);
    });

    it("stays as it is once it is on screen", async () => {
      const h = holding(2);
      void surface.fetch(MUTATION);
      void h.router.visit("/b/");
      await h.release(1, page());
      await h.release(0, patches());
      expect([calls.length, heading()]).toEqual([2, "Page"]);
      expect(h.seams.going()).toBe("");
    });

    it("keeps its address and shows no layer of a form it overtook", async () => {
      const open = vi.fn(() => Promise.resolve());
      const h = holding(2);
      vi.spyOn(surface.layers, "open").mockImplementation(open);
      void surface.fetch(MUTATION);
      void h.router.visit("/b/");
      await h.release(1, page());
      const ops = [{ op: "url", href: "/step/2/" }, { op: "layer.open" }];
      await h.release(0, patches(ops));
      expect([location.pathname, heading()]).toEqual(["/b/", "Page"]);
      expect(open).not.toHaveBeenCalled();
    });
  });

  it("lands nothing over what a later action put on the page it was to replace", async () => {
    const h = holding(1);
    void h.router.visit("/b/");
    const layer = kernel.act();
    layer.land();
    layer.end();
    await h.release(0, answer(crumbs));
    expect([heading(), h.host.assigned]).toEqual(["Home", []]);
    expect(h.seams.going()).toBe("");
  });

  it("goes as a document over the one on its way, asked once by the page", async () => {
    const h = holding(1);
    void surface.fetch(MUTATION);
    await h.release(0, patches([visits("/done/")]));
    expect(click(document.getElementById("b")!)).toBe(true);
    await wait(0);
    expect(h.host.assigned).toEqual([at("/done/"), at("/b/")]);
    expect(h.events.filter((name) => name === "before")).toHaveLength(1);
    expect(calls).toHaveLength(1);
    expect(h.seams.going()).toBe("");
  });

  it("goes on through a mutation in the background and through a validation", async () => {
    const h = holding(3);
    void h.router.visit("/b/");
    void surface.fetch({ ...MUTATION, background: true });
    void surface.fetch({ ...MUTATION, abortable: true });
    expect(calls[0]!.signal!.aborted).toBe(false);
    await h.release(0, answer(crumbs));
    expect(heading()).toBe("B");
  });

  it("asks again for a visit set aside while it waited for the reader", async () => {
    const load = vi.fn<Load>(() => new Promise(() => undefined));
    const h = holding(3, { kernel: { load } });
    void h.router.visit("/b/");
    await h.release(
      0,
      new Response("", { headers: { "content-type": "text/event-stream" } }),
    );
    void surface.fetch(MUTATION);
    await h.release(1, patches());
    await h.release(2, answer(crumbs));
    expect(heading()).toBe("B");
  });

  describe("while the route table is on its way", () => {
    const ROUTES = "/_next/routes/abc/";
    const PAGES = { ...SETTINGS, scope: undefined, routes: ROUTES };
    const table = (): Response =>
      new Response(JSON.stringify({ base: "/", slash: true, routes: ["+b/$"] }), {
        headers: { "content-type": "application/json" },
      });
    const questions = (events: string[]): number =>
      events.filter((name) => name === "before").length;
    const link = (): Element => document.getElementById("b")!;

    function refusing(): void {
      document.addEventListener("router:before", (event) => event.preventDefault(), {
        signal: listening.signal,
      });
    }

    it("sets the visit aside and decides it again, asking the page once", async () => {
      const h = holding(3, { router: PAGES });
      expect(click(link())).toBe(true);
      void surface.fetch(MUTATION);
      await h.release(1, patches());
      expect(urls()).toEqual([at(ROUTES), at("/act/")]);
      expect(questions(h.events)).toBe(0);
      await h.release(0, table());
      await h.release(2, answer(crumbs));
      expect(urls()).toEqual([at(ROUTES), at("/act/"), at("/b/")]);
      expect(heading()).toBe("B");
      expect(questions(h.events)).toBe(1);
    });

    it("asks the page once for a visit whose question sends a form", async () => {
      const h = holding(4, { router: PAGES });
      document.addEventListener("router:before", () => void surface.fetch(MUTATION), {
        signal: listening.signal,
      });
      click(link());
      await h.release(0, table());
      expect(urls()).toEqual([at(ROUTES), at("/act/"), at("/b/")]);
      await h.release(1, patches());
      await h.release(3, answer(crumbs));
      expect(heading()).toBe("B");
      expect(questions(h.events)).toBe(1);
      expect(calls).toHaveLength(4);
    });

    it.each([
      ["waits for the click that took the place of one", false, []],
      ["goes once the page refused the click that took its place", true, ["/done/"]],
    ])("an older leave %s", async (_name, vetoed, assigned) => {
      const h = holding(3, { router: PAGES });
      if (vetoed) refusing();
      void surface.fetch(MUTATION);
      click(link());
      await h.release(1, patches([visits("/done/")]));
      click(link());
      await wait(0);
      expect(h.host.assigned).toEqual([]);
      await h.release(0, table());
      if (!vetoed) await h.release(2, answer(crumbs));
      expect(h.host.assigned).toEqual(assigned.map(at));
      expect(heading()).toBe(vetoed ? "Home" : "B");
    });

    it("keeps an older leave waiting for the visit the page asks instead", async () => {
      const h = holding(3, { router: PAGES });
      document.addEventListener(
        "router:before",
        (event) => {
          event.preventDefault();
          void h.router.visit("/b/?instead");
        },
        { once: true, signal: listening.signal },
      );
      void surface.fetch(MUTATION);
      click(link());
      await h.release(1, patches([visits("/done/")]));
      click(link());
      await h.release(0, table());
      expect(h.host.assigned).toEqual([]);
      await h.release(2, answer(crumbs));
      expect(h.host.assigned).toEqual([]);
      expect(heading()).toBe("B");
    });

    it("lets the page refuse a visit a mutation set aside", async () => {
      const h = holding(2, { router: PAGES });
      refusing();
      click(link());
      void surface.fetch(MUTATION);
      await h.release(1, patches());
      await h.release(0, table());
      expect(urls()).toEqual([at(ROUTES), at("/act/")]);
      expect(h.seams.going()).toBe("");
      expect(kernel.once("")).toBe(true);
    });

    it("forgets a visit the page refused, whatever a mutation answers later", async () => {
      const h = holding(3, { router: PAGES });
      refusing();
      click(link());
      await h.release(0, table());
      expect(h.seams.going()).toBe("");
      void surface.fetch(MUTATION);
      await h.release(1, patches());
      void surface.fetch({ ...MUTATION, url: "/out/" });
      await h.release(2, patches([], CLEAR));
      expect(urls()).toEqual([at(ROUTES), at("/act/"), at("/out/")]);
      expect(h.host.assigned).toEqual([]);
    });

    it.each([
      ["asks it as a document once the page let it through", false, ["/b/"]],
      ["drops it once the page refused it", true, ["/login/"]],
    ])("%s when the session ends meanwhile", async (_name, vetoed, assigned) => {
      const h = holding(2, { router: PAGES });
      if (vetoed) refusing();
      void surface.fetch(MUTATION);
      click(link());
      await h.release(1, patches([visits("/login/")], CLEAR));
      await h.release(0, table());
      expect(h.host.assigned).toEqual(assigned.map(at));
      expect(calls).toHaveLength(2);
      expect(questions(h.events)).toBe(1);
      expect(h.seams.going()).toBe("");
    });
  });

  it.each<[string, () => Response]>([
    [
      "an invalid form",
      () => patches([], {}, { form: { uid: "u", valid: false, errors: {} } }),
    ],
    ["a server error", () => new Response("boom", { status: 500 })],
  ])("asks again for the page Back moved to, even after %s", async (_name, reply) => {
    const h = holding(4, { keeper: { pop: vi.fn(() => undefined) } });
    const home = history.state as Entry;
    void h.router.visit("/b/");
    await h.release(0, answer(crumbs));
    pop(home);
    await wait(0);
    void surface.fetch(MUTATION);
    await h.release(2, reply());
    await h.release(3, answer(envelope("<main><h1>Fresh</h1></main>", "/")));
    expect(urls()).toEqual([at("/b/"), at("/"), at("/act/"), at("/")]);
    expect(heading()).toBe("Fresh");
  });

  it("leaves Back behind for a mutation that asks to leave", async () => {
    const h = holding(3, { keeper: { pop: vi.fn(() => undefined) } });
    const home = history.state as Entry;
    void h.router.visit("/b/");
    await h.release(0, answer(crumbs));
    pop(home);
    await wait(0);
    void surface.fetch(MUTATION);
    await h.release(2, patches([visits("/done/")]));
    expect(calls).toHaveLength(3);
    expect(h.host.assigned).toEqual([at("/done/")]);
  });

  it("asks again after a mutation its lock dropped, as nothing changed", async () => {
    const h = holding(4);
    const locked = { ...MUTATION, uid: "u" };
    void surface.fetch(locked);
    void h.router.visit("/b/");
    await expect(surface.fetch(locked)).resolves.toMatchObject({ status: "dropped" });
    await wait(0);
    await h.release(2, answer(crumbs));
    expect(urls()).toEqual([at("/act/"), at("/b/"), at("/b/")]);
    expect(heading()).toBe("B");
  });

  it("asks again after a queued mutation a later one replaced", async () => {
    const h = holding(4);
    const submit = () => surface.submit({ action: "/act/", key: "k" });
    void submit();
    void h.router.visit("/b/");
    const queued = submit();
    void submit();
    await expect(queued).resolves.toMatchObject({ status: "dropped" });
    await h.release(0, patches());
    expect(urls()).toEqual([at("/act/"), at("/b/"), at("/act/")]);
    await h.release(2, patches());
    await h.release(3, answer(crumbs));
    expect(heading()).toBe("B");
  });

  it("waits for no mutation that starts once the first it waits for ended", async () => {
    const h = holding(5);
    void h.router.visit("/b/");
    void surface.fetch(MUTATION);
    void surface.fetch({ ...MUTATION, url: "/next/" });
    await h.release(1, patches());
    void surface.fetch({ ...MUTATION, url: "/later/" });
    await h.release(2, patches());
    expect(urls().at(-1)).toBe(at("/b/"));
    await h.release(4, answer(crumbs));
    expect(heading()).toBe("B");
  });

  it("keeps the message of either mutation that stopped a visit", async () => {
    const h = holding(3);
    void h.router.visit("/b/");
    void surface.fetch(MUTATION);
    void surface.fetch({ ...MUTATION, url: "/next/" });
    await h.release(
      1,
      patches([], {}, { form: { uid: "u", valid: false, errors: {} } }),
    );
    await h.release(2, patches());
    expect(calls).toHaveLength(3);
    expect(h.seams.going()).toBe("");
  });

  it("asks again once for two mutations of one moment", async () => {
    const h = holding(4);
    void h.router.visit("/b/");
    void surface.fetch(MUTATION);
    void surface.fetch({ ...MUTATION, url: "/next/" });
    await h.release(1, patches());
    expect(calls).toHaveLength(3);
    await h.release(2, patches());
    const length = history.length;
    await h.release(3, answer(crumbs));
    expect(urls()).toEqual([at("/b/"), at("/act/"), at("/next/"), at("/b/")]);
    expect(heading()).toBe("B");
    expect(history.length).toBe(length + 1);
  });

  it("counts a layer it opened as a move of the page", async () => {
    const h = holding(3, { router: { ...SETTINGS, intercept: "links" } });
    void surface.fetch(MUTATION);
    void h.router.visit("/b/");
    await h.release(
      1,
      answer({ version: "", ops: [{ op: "layer.open", href: "/b/", zone: "z" }] }),
    );
    expect(surface.layers.size()).toBe(1);
    await h.release(0, patches([visits("/done/")]));
    expect(h.host.assigned).toEqual([]);
  });

  it("replaces the entry of the layers it closed through every request for it", async () => {
    const h = holding(3);
    const closed = await openLayer();
    void h.router.visit("/b/");
    expect(closed).toEqual(["navigate"]);
    void surface.fetch(MUTATION);
    await h.release(1, patches());
    const { length } = history;
    await h.release(2, answer(crumbs));
    expect(heading()).toBe("B");
    expect(history.length).toBe(length);
  });

  it("drops the leave of a mutation once a later visit is on screen", async () => {
    const h = holding(2);
    void surface.fetch(MUTATION);
    void h.router.visit("/b/");
    await h.release(1, answer(crumbs));
    await h.release(0, patches([visits("/done/")]));
    expect(heading()).toBe("B");
    expect([h.host.assigned, reload.mock.calls]).toEqual([[], []]);
  });

  describe("a leave of an older mutation that waits for a visit", () => {
    const DONE = [visits("/done/")];
    const page = (name: string): Response =>
      answer(envelope(`<main><h1>${name}</h1></main>`, `/${name.toLowerCase()}/`));
    const leaving = (): boolean =>
      document.documentElement.hasAttribute("data-next-navigating");

    it.each([
      ["the same link", "/b/", "B"],
      ["another link", "/c/", "C"],
    ])(
      "waits for the one a click on %s put in its place",
      async (_name, href, name) => {
        const h = holding(3);
        void surface.fetch(MUTATION);
        void h.router.visit("/b/");
        await h.release(0, patches(DONE));
        void h.router.visit(href);
        await wait(0);
        expect(h.host.assigned).toEqual([]);
        await h.release(2, page(name));
        expect(heading()).toBe(name);
        expect(h.host.assigned).toEqual([]);
        expect(kernel.once("")).toBe(true);
      },
    );

    it("goes on once the last visit in that place ends nowhere", async () => {
      const h = holding(5);
      void surface.fetch(MUTATION);
      void h.router.visit("/b/");
      await h.release(0, patches(DONE));
      void h.router.visit("/c/");
      void h.router.visit("/d/");
      void surface.fetch({ ...MUTATION, url: "/next/" });
      await wait(0);
      expect(h.host.assigned).toEqual([]);
      await h.release(4, new Response("boom", { status: 500 }));
      expect(h.host.assigned).toEqual([at("/done/")]);
    });

    it.each([
      ["a snapshot", true, 2],
      ["no snapshot", undefined, 3],
    ])("is dropped for Back to a page with %s", async (_name, restored, asked) => {
      const h = holding(4, { keeper: { pop: vi.fn(() => restored) } });
      const home = history.state as Entry;
      void h.router.visit("/b/");
      await h.release(0, page("B"));
      void surface.fetch(MUTATION);
      void h.router.visit("/c/");
      await h.release(1, patches(DONE));
      pop(home);
      await wait(0);
      expect(h.host.assigned).toEqual([]);
      if (!restored) await h.release(3, answer(envelope("<main></main>", "/")));
      expect(h.host.assigned).toEqual([]);
      expect(calls).toHaveLength(asked + 1);
      expect(kernel.once("")).toBe(true);
    });

    it("waits for the visit on its way when the page refuses the next one", async () => {
      const h = holding(2);
      void surface.fetch(MUTATION);
      void h.router.visit("/b/");
      await h.release(0, patches(DONE));
      document.addEventListener("router:before", (event) => event.preventDefault(), {
        signal: listening.signal,
      });
      void h.router.visit("/c/");
      await wait(0);
      expect(h.host.assigned).toEqual([]);
      await h.release(1, page("B"));
      expect(heading()).toBe("B");
      expect(h.host.assigned).toEqual([]);
    });

    it.each<[string, () => Response, string]>([
      ["lands", () => page("B"), "B"],
      ["fails", () => new Response("boom", { status: 500 }), "Home"],
    ])(
      "shows the page on its way past an older visit that %s",
      async (_name, reply, name) => {
        const h = holding(5);
        void h.router.visit("/b/");
        void surface.fetch(MUTATION);
        await h.release(1, patches());
        void surface.fetch(MUTATION);
        void surface.fetch({ ...MUTATION, url: "/next/" });
        await h.release(3, patches(DONE));
        await h.release(2, reply());
        expect(heading()).toBe(name);
        expect([h.host.assigned, leaving()]).toEqual([[], true]);
        await h.release(4, patches());
        expect([h.host.assigned, leaving()]).toEqual([[at("/done/")], false]);
      },
    );

    it("shows the page on its way until it goes, whatever visit it ended", async () => {
      const h = holding(3);
      void h.router.visit("/b/");
      void surface.fetch(MUTATION);
      void surface.fetch({ ...MUTATION, url: "/next/" });
      await h.release(1, patches(DONE));
      await wait(0);
      expect([h.host.assigned, leaving()]).toEqual([[], true]);
      await h.release(2, patches());
      expect([h.host.assigned, leaving()]).toEqual([[at("/done/")], false]);
    });
  });

  it("asks again for a visit let through although its link left the page", async () => {
    const h = holding(3, {
      router: { ...SETTINGS, scope: "opt_in" },
      page:
        '<div data-next-router id="region"><a id="in" href="/b/">B</a></div>' +
        "<!--nx:s L1 S1--><main><h1>Home</h1></main><!--/nx:s L1 S1-->",
    });
    expect(click(document.getElementById("in")!)).toBe(true);
    void surface.fetch(MUTATION);
    document.getElementById("in")!.remove();
    await h.release(1, patches());
    await h.release(2, answer(crumbs));
    expect(h.host.assigned).toEqual([]);
    expect(heading()).toBe("B");
  });

  it("loads the page again once a mutation that ended its session answers late", async () => {
    const h = holding(2);
    void surface.fetch(MUTATION);
    void h.router.visit("/b/");
    await h.release(1, answer(crumbs));
    await h.release(0, patches([visits("/login/")], CLEAR));
    expect(h.host.assigned).toEqual([]);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("asks for a visit as a document once the session it was asked in ended", async () => {
    const h = holding(2);
    void surface.fetch(MUTATION);
    void h.router.visit("/b/#part");
    await h.release(0, patches([visits("/login/")], CLEAR));
    expect(calls[1]!.signal!.aborted).toBe(true);
    expect(h.host.assigned).toEqual([at("/b/#part")]);
    expect(h.ends.at(-1)).toMatchObject({ status: "superseded" });
  });

  it("keeps that document over a mutation refused for the session that ended", async () => {
    const h = holding(3);
    void surface.fetch(MUTATION);
    void h.router.visit("/b/");
    await h.release(0, patches([visits("/login/")], CLEAR));
    void surface.fetch({ ...MUTATION, url: "/save/" });
    await h.release(2, patches([{ op: "visit", href: "/login/", refused: true }]));
    expect(h.host.assigned).toEqual([at("/b/")]);
  });

  it("drops the leave of a mutation once Back put an earlier page on screen", async () => {
    const h = holding(2, { keeper: { pop: vi.fn(() => true) } });
    const home = history.state as Entry;
    void h.router.visit("/b/");
    await h.release(0, answer(crumbs));
    void surface.fetch(MUTATION);
    pop(home);
    await wait(0);
    await h.release(1, patches([visits("/done/")]));
    expect(h.host.assigned).toEqual([]);
  });

  it("counts mutations and cleared sessions, equal to nothing amid a mutation", async () => {
    const h = holding(1);
    expect(h.seams.epoch()).toBe(0);
    void surface.fetch(MUTATION);
    expect(h.seams.epoch()).toBeNaN();
    await h.release(0, patches());
    expect(h.seams.epoch()).toBe(1);
    h.seams.flush();
    expect(h.seams.epoch()).toBe(2);
  });

  it.each([
    ["during", true],
    ["before", false],
  ])("keeps no snapshot of a page asked %s a mutation", async (_name, during) => {
    const keeper = { ...stubKeeper(), take: undefined };
    const { release, router } = holding(3, { keeper: keeper as never });
    const [act, page] = during ? [0, 1] : [1, 0];
    const mutate = () => surface.fetch({ ...MUTATION, background: true });
    if (during) void mutate();
    void router.visit("/b/");
    if (!during) void mutate();
    await release(act, patches());
    await release(page, answer(crumbs));
    expect(heading()).toBe("B");
    void router.visit("/c/");
    await release(2, answer(envelope("<main><h1>C</h1></main>", "/c/")));
    expect(keeper.leave).toHaveBeenLastCalledWith(undefined);
  });

  it("goes on reading a page that streams while a mutation answers", async () => {
    let send: (text: string) => void = () => undefined;
    let finish = (): void => undefined;
    const body = new ReadableStream<Uint8Array<ArrayBuffer>>({
      start(controller) {
        send = (text) => controller.enqueue(new TextEncoder().encode(text));
        finish = () => controller.close();
      },
    });
    const { router, ends } = setup();
    createReader({ ...kernel, onReady: () => undefined });
    serve(
      new Response(body, { headers: { "content-type": "text/event-stream" } }),
      patches(),
    );
    const visit = router.visit("/b/");
    send(`event: patch\ndata: ${JSON.stringify({ e: crumbs })}\n\n`);
    await vi.waitFor(() => expect(heading()).toBe("B"));
    await surface.fetch(MUTATION);
    expect(calls[0]!.signal!.aborted).toBe(false);
    finish();
    await visit;
    expect(ends.at(-1)).toMatchObject({ status: "complete" });
    expect(calls).toHaveLength(2);
  });

  describe("a page whose shell is on screen", () => {
    // The shell of /b/ landed, its whole page the first request of the case.
    async function shelled(count: number, options: Options = {}) {
      const raw = envelope("<main><h1>Shell</h1></main>");
      const hit = { raw, response: answer(raw) };
      const h = holding(count, { keeper: stubKeeper(hit), ...options });
      void h.router.visit("/b/");
      await wait(0);
      expect(heading()).toBe("Shell");
      return h;
    }

    it.each<[string, () => Response, string]>([
      ["stayed", () => patches(), "/b/"],
      [
        "failed",
        () => patches([], {}, { form: { uid: "u", valid: false, errors: {} } }),
        "/b/",
      ],
      [
        "moved the page",
        () => patches([{ op: "url", href: "/b/?q", action: "replace" }]),
        "/b/?q",
      ],
    ])("is asked for whole again once a mutation %s", async (_name, reply, href) => {
      const h = await shelled(3);
      void surface.fetch(MUTATION);
      expect(calls[0]!.signal!.aborted).toBe(true);
      await h.release(1, reply());
      expect(urls()).toEqual([at("/b/"), at("/act/"), at(href)]);
      await h.release(2, answer(envelope("<main><h1>Whole</h1></main>", href)));
      expect(heading()).toBe("Whole");
      expect(location.pathname + location.search).toBe(href);
      expect(h.host.assigned).toEqual([]);
    });

    it("is no page yet while its styles load, so the visit is asked for again", async () => {
      const raw = envelope("<main><h1>Shell</h1></main>");
      const hit = { raw, response: answer(raw) };
      const keeper = stubKeeper();
      keeper.take.mockReturnValueOnce(hit);
      const h = holding(3, { keeper });
      let free = (): void => undefined;
      document.addEventListener(
        "partial:before-apply",
        (event) => (free = (event as CustomEvent<BeforeApply>).detail.hold()),
        { once: true },
      );
      void h.router.visit("/b/");
      void surface.fetch(MUTATION);
      free();
      await h.release(1, patches());
      expect([heading(), urls().at(-1)]).toEqual(["Home", at("/b/")]);
      const { length } = history;
      await h.release(2, answer(crumbs));
      expect([heading(), location.pathname]).toEqual(["B", "/b/"]);
      expect(history.length).toBe(length + 1);
    });

    it("leaves the next attempt to bring the page once a mutation stopped it", async () => {
      const h = holding(3);
      void h.router.visit("/b/");
      const text = (): Promise<string> => {
        void surface.fetch(MUTATION);
        return Promise.resolve(JSON.stringify(crumbs));
      };
      await h.release(0, Object.assign(answer(crumbs), { text }));
      await h.release(1, patches());
      await h.release(2, answer(crumbs));
      expect(heading()).toBe("B");
      expect(h.seams.going()).toBe("");
    });

    it("fills under a layer opened from it, the bar left to the layer", async () => {
      const h = await shelled(1);
      const closed = await openLayer();
      const state = history.state as unknown;
      kernel.act().land();
      await h.release(0, answer(crumbs));
      expect(heading()).toBe("B");
      expect([location.pathname, history.state]).toEqual(["/pick/", state]);
      expect(closed).toEqual([]);
    });

    it("fills with its address left to a filter the visitor moved it by since", async () => {
      const h = await shelled(1);
      kernel.pages.move(document.body, resolved("/b/?q=a"), "replace");
      await h.release(0, answer(crumbs));
      expect([heading(), location.search]).toEqual(["B", "?q=a"]);
    });

    it("takes the address its whole page answers with", async () => {
      const h = await shelled(1);
      const { length } = history;
      await h.release(0, answer(envelope("<main><h1>Whole</h1></main>", "/b/?v=2")));
      expect([heading(), location.search]).toEqual(["Whole", "?v=2"]);
      expect(history.length).toBe(length);
    });

    it("loads as a document when only a new body would fill it under a layer", async () => {
      const h = await shelled(1);
      await openLayer();
      await h.release(0, answer(bodied("<p>all</p>", "/b/")));
      expect(heading()).toBe("Shell");
      expect(h.host.assigned).toEqual([at("/b/")]);
    });

    it("keeps what the visitor typed since it landed", async () => {
      const raw = envelope('<main><h1>Shell</h1><input name="q"></main>');
      const h = await shelled(1, {
        keeper: stubKeeper({ raw, response: answer(raw) }),
      });
      const field = document.querySelector("input")!;
      field.value = "typed";
      field.dispatchEvent(new Event("input", { bubbles: true }));
      await h.release(
        0,
        answer(envelope('<main><h1>Whole</h1><input name="q" value="s"></main>')),
      );
      expect([heading(), document.querySelector("input")!.value]).toEqual([
        "Whole",
        "typed",
      ]);
    });

    it("is asked for by the page under the layer a mutation opened", async () => {
      const h = await shelled(3);
      void surface.fetch(MUTATION);
      const closed = await openLayer();
      await h.release(1, patches());
      expect(urls().at(-1)).toBe(at("/b/"));
      await h.release(2, answer(crumbs));
      expect([heading(), location.pathname]).toEqual(["B", "/pick/"]);
      expect(closed).toEqual([]);
    });

    it("loads as a document once what asked to leave was a download", async () => {
      const h = await shelled(2);
      vi.useFakeTimers({ toFake: ["performance", "setTimeout", "clearTimeout"] });
      const sent = surface.fetch(MUTATION);
      void h.release(1, patches([visits("/file.csv")]));
      await sent;
      expect([h.host.assigned, reload.mock.calls]).toEqual([[at("/file.csv")], []]);
      vi.advanceTimersByTime(30_000);
      expect(reload).toHaveBeenCalledTimes(1);
      expect(calls).toHaveLength(2);
    });

    it("loads as a document when its whole page is lost past a later move", async () => {
      const h = await shelled(1);
      const later = kernel.act();
      later.land();
      later.end();
      await h.release(
        0,
        new Response("{", { headers: { "content-type": CONTENT_TYPE } }),
      );
      expect(h.host.assigned).toEqual([at("/b/")]);
    });

    it("loads as a document once its whole page outlives the deadline", async () => {
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
      const raw = envelope("<main><h1>Shell</h1></main>");
      const hit = { raw, response: answer(raw) };
      const h = holding(1, { keeper: stubKeeper(hit), context: { $timeout: 1000 } });
      void h.router.visit("/b/");
      await vi.advanceTimersByTimeAsync(999);
      expect([heading(), h.host.assigned]).toEqual(["Shell", []]);
      await vi.advanceTimersByTimeAsync(1);
      expect(h.host.assigned).toEqual([at("/b/")]);
    });

    it("loads as a document once a poll tells that the session ended", async () => {
      const h = await shelled(1);
      surface.apply(
        { version: "", ops: [] },
        { response: new Response(null, { headers: CLEAR }) },
      );
      await wait(0);
      expect(calls[0]!.signal!.aborted).toBe(true);
      expect(h.host.assigned).toEqual([at("/b/")]);
    });
  });

  it("goes on as a document when its session ends while its styles load", async () => {
    const h = holding(1);
    void h.router.visit("/b/");
    let free = (): void => undefined;
    document.addEventListener(
      "partial:before-apply",
      (event) => (free = (event as CustomEvent<BeforeApply>).detail.hold()),
      { once: true },
    );
    await h.release(0, answer(crumbs));
    surface.apply(
      { version: "", ops: [] },
      { response: new Response(null, { headers: CLEAR }) },
    );
    free();
    await wait(0);
    expect(heading()).toBe("Home");
    expect(h.host.assigned).toEqual([at("/b/")]);
  });

  it("ends the turn of a visit a listener refused", async () => {
    const h = holding(0);
    document.addEventListener("router:before", (event) => event.preventDefault(), {
      signal: listening.signal,
    });
    await h.router.visit("/b/");
    expect(kernel.once("")).toBe(true);
  });
});

describe("the router API", () => {
  it("visits an owned URL through the router and loads any other hard", async () => {
    const { router, host } = setup();
    serve(answer(envelope("<main><h1>O</h1></main>", "/other")));
    await router.visit("/other");
    expect(calls).toHaveLength(1);
    await router.visit("/static/x.css");
    await router.visit("javascript:alert(1)");
    expect(host.assigned).toEqual([`${location.origin}/static/x.css`]);
  });

  it("moves to a place on the page itself without a load or a request", async () => {
    const { router, host } = setup();
    const fetch = serve();
    await router.visit("#top");
    expect(location.hash).toBe("#top");
    await router.visit("#top");
    await router.visit("#");
    expect(host.jumped).toEqual(
      ["#top", "#top", "#"].map((hash) => `${location.origin}/${hash}`),
    );
    expect(host.assigned).toEqual([]);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("takes a relative address on the page the visitor sees", async () => {
    const prefetch = vi.fn<Prefetcher["prefetch"]>(() => Promise.resolve());
    const { router } = setup({ keeper: { ...stubKeeper(), prefetch } });
    const opener = document.createElement("button");
    opener.setAttribute("data-next-history", "off");
    await openLayer(opener);
    expect(location.pathname).toBe("/");
    const fetch = serve(answer(envelope()));
    await router.prefetch("next/");
    expect(prefetch).toHaveBeenCalledExactlyOnceWith(resolved("/pick/next/"));
    await router.visit("next/");
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([resolved("/pick/next/")]);
  });

  it("goes to a fragment of a page whose history is not the one of the browser", async () => {
    const { router, host, navigation } = setup();
    document.body.insertAdjacentHTML("beforeend", '<h2 id="spot">spot</h2>');
    navigation.configure({ history: memoryHistory(resolved("/shell/")) });
    const fetch = serve();
    await router.visit("#spot");
    expect(intoView.mock.contexts).toEqual([document.getElementById("spot")]);
    // What names a place on the document is one of another page here.
    await router.visit("/#spot");
    expect([host.jumped, fetch.mock.calls.length]).toEqual([[], 1]);
  });

  it("replaces the entry of a visit that asks to", async () => {
    const { router } = setup();
    serve(answer(envelope()));
    const length = history.length;
    await router.visit("/b/", { replace: true });
    expect(history.length).toBe(length);
    expect(location.pathname).toBe("/b/");
  });

  it("hands the history and the intent chunk their seams", () => {
    const { router, seams } = setup();
    router.flush();
    expect(seams.settings()).toBe(SETTINGS);
    expect(seams.pages).toBe(kernel.pages);
    expect(seams.region({ body: true })).toEqual([document.body, null, null]);
    expect(seams.region({ slot: "L1" })![0]).toBe(document.body);
    expect(seams.region({ zone: "flash" })).toBeUndefined();
    expect(seams.nonce).toBeUndefined();
    expect(seams.chain()).toEqual([["L1", "D1", "S1"]]);
    seams.chain([["L2", "D2", "S2"]]);
    expect(seams.chain()).toEqual([["L2", "D2", "S2"]]);
    expect(seams.context()).toEqual(expect.objectContaining({ $router: SETTINGS }));
    expect(seams.going()).toBe("");
    expect(seams.plain(new URL("/b/", location.href))).toBe(false);
    seams.flush();
    expect(seams.owned(new URL("/b/", location.href))).toBe(true);
    expect(seams.owned(new URL("/static/a.css", location.href))).toBe(false);
  });

  it("asks with the navigation headers a prefetch adds to", async () => {
    const { seams } = setup();
    serve();
    const signal = new AbortController().signal;
    await seams.ask("/c/", signal, { "X-Next-Prefetch": "1" });
    expect(calls[0]!.headers.get("X-Next-Navigate")).toBe("1");
    expect(calls[0]!.headers.get("X-Next-Layouts")).toBe("L1.D1");
    expect(calls[0]!.headers.get("X-Next-Prefetch")).toBe("1");
    expect(calls[0]!.signal).toBe(signal);
  });

  it("prefetches through the intent chunk once it loads", async () => {
    const keeper = stubKeeper();
    let loaded = false;
    const { router } = setup({
      kernel: {
        load: (name) => {
          loaded ||= name === "intent";
          return Promise.resolve(undefined);
        },
        module: (name) =>
          (name === "intent" && loaded ? () => keeper : undefined) as never,
      },
    });
    await router.prefetch("/c/#top");
    expect(keeper.prefetch.mock.calls).toEqual([[`${location.origin}/c/#top`]]);
  });

  it("prefetches nothing while the intent chunk cannot load", async () => {
    const { router } = setup();
    await expect(router.prefetch("/c/")).resolves.toBeUndefined();
  });

  it.each([
    ["a malformed host", "https://[::1"],
    ["a script URL", "javascript:alert(1)"],
  ])("prefetches nothing for %s", async (_label, href) => {
    const keeper = stubKeeper();
    const { router } = setup({ keeper });
    await expect(router.prefetch(href)).resolves.toBeUndefined();
    expect(keeper.prefetch).not.toHaveBeenCalled();
  });

  it("builds the prefetch of the intent chunk once", async () => {
    const factory = vi.fn(() => stubKeeper());
    const { router } = setup({ kernel: { module: () => factory as never } });
    await router.prefetch("/c/");
    await router.prefetch("/d/");
    expect(factory).toHaveBeenCalledTimes(1);
  });

  it("flushes the history and drops the prefetch alike", () => {
    const keeper = stubKeeper();
    const { router } = setup({ keeper });
    router.flush();
    expect(keeper.flush).toHaveBeenCalledTimes(1);
    expect(keeper.drop).toHaveBeenCalledTimes(1);
  });
});

describe("prefetched shells", () => {
  it("applies a prefetched shell at once and revalidates it behind", async () => {
    const shell = envelope('<main><h1>B</h1><p id="w">loading</p></main>');
    const keeper = stubKeeper({ raw: shell, response: answer({}) });
    const { router, events } = setup({ keeper });
    serve(answer(envelope('<main><h1>B</h1><p id="w">ready</p></main>')));
    const cached: unknown[] = [];
    document.addEventListener(
      "router:before",
      (event) => cached.push((event as CustomEvent<Detail>).detail.cached),
      { signal: listening.signal },
    );
    const length = history.length;
    await router.visit("/b/");
    expect(cached).toEqual([true]);
    expect(keeper.take).toHaveBeenCalledWith(`${location.origin}/b/`);
    expect(calls).toHaveLength(1);
    expect(document.getElementById("w")!.textContent).toBe("ready");
    expect(history.length).toBe(length + 1);
    expect(location.pathname).toBe("/b/");
    expect(events.filter((name) => name === "commit")).toHaveLength(1);
    expect(keeper.leave).toHaveBeenCalledTimes(1);
    expect(keeper.swap).toHaveBeenCalledTimes(1);
    expect(keeper.swap.mock.calls[0]![3]).toBe("forward");
    expect(keeper.turn.before).toHaveBeenCalledTimes(1);
    expect(keeper.turn.hold).toHaveBeenCalledTimes(1);
    expect(keeper.turn.after).toHaveBeenCalledWith(
      expect.objectContaining({ version: "v1" }),
      [document.querySelector("main")],
      true,
    );
    expect(history.state).toMatchObject({ key: kernel.pages.base().key });
  });

  it("commits a prefetch that skipped no deferred job without a request", async () => {
    const page = envelope('<main><h1>B</h1><p id="w">ready</p></main>', "/b/", {
      complete: true,
    });
    const keeper = stubKeeper({ raw: page, response: answer({}) });
    const { router, events, ends } = setup({ keeper });
    const fetch = serve();
    await router.visit("/b/");
    expect(fetch).not.toHaveBeenCalled();
    expect(document.getElementById("w")!.textContent).toBe("ready");
    expect(location.pathname).toBe("/b/");
    expect(events.filter((name) => name === "commit")).toHaveLength(1);
    expect(ends.at(-1)!.status).toBe("complete");
  });

  it("fills the boundaries of a stream that answers behind a prefetched shell", async () => {
    const loading =
      '<main><h1>B</h1><div id="w" data-next-boundary="w" ' +
      'data-next-state="loading">loading</div></main>';
    const keeper = stubKeeper({ raw: envelope(loading), response: answer({}) });
    const { router, host, ends } = setup({ keeper });
    createReader({ ...kernel, onReady: () => undefined });
    const shell = JSON.stringify({ e: envelope(loading) });
    const chunk = JSON.stringify({
      z: "w",
      s: "ready",
      e: {
        ops: [{ op: "inner", target: { boundary: "w" }, html: "ready" }],
        assets: [],
      },
    });
    serve(
      new Response(
        `event: patch\ndata: ${shell}\n\nevent: patch\ndata: ${chunk}\n\n` +
          "event: end\ndata: 1\n\n",
        { headers: { "content-type": "text/event-stream" } },
      ),
    );
    await router.visit("/b/");
    const boundary = document.getElementById("w")!;
    expect(boundary.textContent).toBe("ready");
    expect(boundary.getAttribute("data-next-state")).toBe("ready");
    expect(boundary.hasAttribute("data-next-error")).toBe(false);
    expect(host.assigned).toEqual([]);
    expect(ends.at(-1)!.status).toBe("complete");
  });

  it("loads the page hard and drops its request when the shell cannot apply", async () => {
    const shell = { version: "", ops: [{ op: "visit", href: "/b/" }], layouts: [] };
    const keeper = stubKeeper({ raw: shell, response: answer({}) });
    const { router, host, ends } = setup({ keeper });
    serve(
      (signal) =>
        new Promise((_resolve, reject) =>
          signal?.addEventListener("abort", () => reject(signal.reason as Error)),
        ),
    );
    await router.visit("/b/");
    expect(calls).toHaveLength(0);
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
    expect(ends.at(-1)!.status).toBe("hard");
  });

  it("names the transition of a replace and of a pop", async () => {
    const keeper = stubKeeper();
    const { router } = setup({ keeper });
    serve(answer(envelope()), answer(envelope("<main><h1>Home</h1></main>", "/")));
    const home = history.state as Entry;
    await router.visit("/b/", { replace: true });
    await back(home);
    expect(keeper.swap.mock.calls.map((call) => call[3])).toEqual(["replace", "back"]);
  });

  it("hands a layer answer no swap and snapshots nothing", async () => {
    const keeper = stubKeeper();
    const { router } = setup({ router: { ...SETTINGS, intercept: "links" }, keeper });
    const opened = { version: "", ops: [{ op: "layer.open", href: "/b/", zone: "z" }] };
    serve(answer(opened), () => new Promise(() => undefined));
    await router.visit("/b/");
    expect(keeper.swap).not.toHaveBeenCalled();
    expect(keeper.leave).toHaveBeenCalledWith(undefined);
  });

  it("lands a navigation without waiting for the intent chunk", async () => {
    const load = vi.fn<Load>(() => new Promise(() => undefined));
    const { router } = setup({
      router: { ...SETTINGS, intent: "/i.js" },
      kernel: { load },
    });
    void router.prefetch("/c/");
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(heading()).toBe("B");
    expect(load).toHaveBeenCalledWith("intent", "/i.js");
  });

  it("visits hard once a navigation outlives the request deadline", async () => {
    const { router, host, ends } = setup({ context: { $timeout: 20 } });
    let aborted: AbortSignal | null = null;
    serve((signal) => {
      aborted = signal;
      return new Promise<Response>((_resolve, reject) =>
        signal!.addEventListener("abort", () => reject(signal!.reason as Error)),
      );
    });
    await router.visit("/b/");
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
    expect(aborted!.aborted).toBe(true);
    expect(document.documentElement.hasAttribute("data-next-navigating")).toBe(false);
    expect(ends.at(-1)).toMatchObject({ status: "hard" });
  });

  it("leaves a navigation without a deadline when the payload turns it off", async () => {
    vi.useFakeTimers();
    const { router, host } = setup({ context: { $timeout: 0 } });
    serve(() => new Promise<Response>(() => undefined));
    void router.visit("/b/");
    await vi.advanceTimersByTimeAsync(60_000);
    expect(host.assigned).toEqual([]);
  });

  // A prefetch still on its way, which the visit adopts and may stop.
  function flying(keeper: ReturnType<typeof stubKeeper>) {
    let arrive: (kept?: Kept) => void = () => undefined;
    const answer = new Promise<Kept | undefined>((done) => (arrive = done));
    const stop = vi.fn(() => arrive(undefined));
    keeper.take.mockReturnValue({ pending: { answer, stop } });
    return { arrive: (kept?: Kept) => arrive(kept), stop };
  }

  it("loads the page hard once when the prefetched shell throws as it lands", async () => {
    const keeper = stubKeeper({ raw: envelope(), response: answer({}) });
    keeper.swap.mockImplementation(() => {
      throw new Error("broken keeper");
    });
    const { router, host, ends, events } = setup({ keeper });
    const [reply] = held();
    serve(reply);
    await expect(router.visit("/b/")).resolves.toBeUndefined();
    expect(calls).toHaveLength(0);
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
    expect(events.filter((name) => name === "error")).toHaveLength(1);
    expect(ends.at(-1)!.status).toBe("hard");
  });

  it("asks for the page at once while it lands a prefetched shell", async () => {
    const shell = envelope('<main><h1>B</h1><p id="w">loading</p></main>');
    const keeper = stubKeeper({ raw: shell, response: answer({}) });
    const { router } = setup({ keeper });
    const [reply] = held();
    serve(reply);
    void router.visit("/b/");
    await Promise.resolve();
    expect(calls).toHaveLength(1);
    expect(calls[0]!.headers.has("X-Next-Prefetch")).toBe(false);
  });

  it("asks for the page at once beside a prefetch in flight and lands its shell first", async () => {
    const shell = envelope('<main><h1>B</h1><p id="w">loading</p></main>');
    const keeper = stubKeeper();
    const prefetch = flying(keeper);
    const { router } = setup({ keeper });
    const [reply, release] = held();
    serve(reply);
    const shown = commits();
    const visit = router.visit("/b/");
    await wait(0);
    expect(calls).toHaveLength(1);
    prefetch.arrive({ raw: shell, response: answer({}) });
    await wait(0);
    expect(shown).toEqual(["loading"]);
    release(answer(envelope('<main><h1>B</h1><p id="w">ready</p></main>')));
    await visit;
    expect(document.getElementById("w")!.textContent).toBe("ready");
    expect(keeper.swap).toHaveBeenCalledTimes(1);
    expect(prefetch.stop).toHaveBeenCalledTimes(1);
  });

  it("stops a prefetch in flight once the page request answers first", async () => {
    const keeper = stubKeeper();
    const prefetch = flying(keeper);
    const { router } = setup({ keeper });
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(prefetch.stop).toHaveBeenCalledTimes(1);
    expect(heading()).toBe("B");
    expect(keeper.swap).toHaveBeenCalledTimes(1);
  });

  it("lands the page alone once a prefetch in flight brings nothing", async () => {
    const keeper = stubKeeper();
    const prefetch = flying(keeper);
    const { router } = setup({ keeper });
    const [reply, release] = held();
    serve(reply);
    const visit = router.visit("/b/");
    prefetch.arrive();
    await wait(0);
    release(answer(envelope()));
    await visit;
    expect(calls).toHaveLength(1);
    expect(heading()).toBe("B");
  });

  it("adopts a prefetch in flight that arrives complete and stops the page request", async () => {
    const page = envelope('<main><h1>B</h1><p id="w">whole</p></main>', "/b/", {
      complete: true,
    });
    const keeper = stubKeeper();
    const prefetch = flying(keeper);
    const { router, ends, host } = setup({ keeper });
    const [reply] = held();
    serve(reply);
    const visit = router.visit("/b/");
    await wait(0);
    prefetch.arrive({ raw: page, response: answer({}) });
    await visit;
    expect(calls[0]!.signal!.aborted).toBe(true);
    expect(document.getElementById("w")!.textContent).toBe("whole");
    expect(host.assigned).toEqual([]);
    expect(ends.at(-1)!.status).toBe("complete");
  });

  it("stops the press beside a prefetch in flight that arrives complete", async () => {
    const page = envelope('<main><h1>B</h1><p id="w">whole</p></main>', "/b/", {
      complete: true,
    });
    const keeper = stubKeeper();
    let arrive: (kept?: Kept) => void = () => undefined;
    const answer$ = new Promise<Kept | undefined>((done) => (arrive = done));
    const stop = vi.fn<() => void>();
    let finish: (response?: Response) => void = () => undefined;
    const flight = {
      answer: new Promise<Response | undefined>((done) => (finish = done)),
      stop: vi.fn(() => finish(undefined)),
    };
    keeper.take.mockReturnValue({ pending: { answer: answer$, stop }, flight });
    const { router, host } = setup({ keeper });
    const fetch = serve();
    const visit = router.visit("/b/");
    arrive({ raw: page, response: answer({}) });
    await visit;
    expect(flight.stop).toHaveBeenCalledTimes(1);
    expect(fetch).not.toHaveBeenCalled();
    expect(document.getElementById("w")!.textContent).toBe("whole");
    expect(host.assigned).toEqual([]);
  });
});

describe("pressed flights", () => {
  function pressed(extra: Prefetched = {}) {
    let arrive: (response?: Response) => void = () => undefined;
    const flight = new Promise<Response | undefined>((done) => (arrive = done));
    const stop = vi.fn(() => arrive(undefined));
    return {
      hit: { ...extra, flight: { answer: flight, stop } },
      stop,
      arrive: (r?: Response) => arrive(r),
    };
  }

  it("adopts a streamed flight and hands its response to the reader", async () => {
    const press = pressed();
    const keeper = stubKeeper(press.hit);
    const { router } = setup({ keeper });
    let spy: Mock<StreamReader> | undefined;
    createReader({
      ...kernel,
      onReady: () => undefined,
      serve: (name, handler) =>
        kernel.serve(name, (spy = vi.fn(handler as StreamReader)) as never),
    });
    const reader = spy!;
    const fetch = serve();
    const frame = JSON.stringify({ e: envelope() });
    const response = new Response(`event: patch\ndata: ${frame}\n\n`, {
      headers: { "content-type": "text/event-stream" },
    });
    const visit = router.visit("/b/");
    press.arrive(response);
    await visit;
    expect(fetch).not.toHaveBeenCalled();
    expect(reader.mock.calls[0]![0]).toBe(response);
    expect(heading()).toBe("B");
    expect(press.stop).not.toHaveBeenCalled();
  });

  it("adopts a flight that answers an envelope and lands it", async () => {
    const press = pressed();
    const keeper = stubKeeper(press.hit);
    const { router, ends } = setup({ keeper });
    const fetch = serve();
    const visit = router.visit("/b/");
    press.arrive(answer(envelope()));
    await visit;
    expect(fetch).not.toHaveBeenCalled();
    expect(heading()).toBe("B");
    expect(location.pathname).toBe("/b/");
    expect(ends.at(-1)!.status).toBe("complete");
  });

  it("asks for the page itself once the flight brings nothing", async () => {
    const press = pressed();
    const keeper = stubKeeper(press.hit);
    const { router } = setup({ keeper });
    serve(answer(envelope()));
    const visit = router.visit("/b/");
    await wait(10);
    expect(calls).toHaveLength(0);
    press.arrive(undefined);
    await visit;
    expect(calls).toHaveLength(1);
    expect(calls[0]!.headers.get("X-Next-Navigate")).toBe("1");
    expect(calls[0]!.headers.has("X-Next-Prefetch")).toBe(false);
    expect(heading()).toBe("B");
  });

  it("lands a kept shell first and fills it from the flight", async () => {
    const shell = envelope('<main><h1>B</h1><p id="w">loading</p></main>');
    const press = pressed({ raw: shell, response: answer({}) });
    const keeper = stubKeeper(press.hit);
    const { router } = setup({ keeper });
    const fetch = serve();
    const shown = commits();
    const visit = router.visit("/b/");
    await wait(10);
    expect(document.getElementById("w")!.textContent).toBe("loading");
    press.arrive(answer(envelope('<main><h1>B</h1><p id="w">ready</p></main>')));
    await visit;
    expect(fetch).not.toHaveBeenCalled();
    expect(shown).toEqual(["loading"]);
    expect(document.getElementById("w")!.textContent).toBe("ready");
  });

  it("lands a kept complete answer and stops the flight unread", async () => {
    const page = envelope('<main><h1>B</h1><p id="w">whole</p></main>', "/b/", {
      complete: true,
    });
    const press = pressed({ raw: page, response: answer({}) });
    const keeper = stubKeeper(press.hit);
    const { router } = setup({ keeper });
    const fetch = serve();
    const late = answer(envelope('<main><h1>B</h1><p id="w">late</p></main>'));
    const visit = router.visit("/b/");
    press.arrive(late);
    await visit;
    expect(press.stop).toHaveBeenCalledTimes(1);
    expect(late.bodyUsed).toBe(false);
    expect(fetch).not.toHaveBeenCalled();
    expect(document.getElementById("w")!.textContent).toBe("whole");
  });

  it.each([
    ["a press", (hit: Prefetched): Prefetched => hit],
    [
      "a prefetch in flight",
      (hit: Prefetched): Prefetched => ({
        pending: { answer: new Promise(() => undefined), stop: hit.flight!.stop },
      }),
    ],
  ])("stops %s a router:before listener vetoes", async (_n, wrap) => {
    const press = pressed();
    const keeper = stubKeeper();
    keeper.take.mockReturnValue(wrap(press.hit));
    const { router } = setup({ keeper });
    const fetch = serve();
    document.addEventListener("router:before", (event) => event.preventDefault(), {
      signal: listening.signal,
    });
    await router.visit("/b/");
    await wait(0);
    expect(press.stop).toHaveBeenCalledTimes(1);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("stops the adopted flight once a newer visit aborts the one it serves", async () => {
    const press = pressed();
    const keeper = stubKeeper();
    keeper.take.mockReturnValueOnce(press.hit);
    const { router, ends } = setup({ keeper });
    const page = envelope("<main><h1>C</h1></main>", "/c/");
    serve(answer(page), answer(page));
    const first = router.visit("/b/");
    const second = router.visit("/c/");
    await Promise.all([first, second]);
    expect(press.stop).toHaveBeenCalledTimes(1);
    expect(heading()).toBe("C");
    expect(
      ends
        .slice(1)
        .map((detail) => detail.status)
        .sort(),
    ).toEqual(["complete", "superseded"]);
  });

  it("stops a prefetch still on its way once a newer visit overtakes the one it serves", async () => {
    const keeper = stubKeeper();
    const stop = vi.fn<() => void>();
    keeper.take.mockReturnValueOnce({
      pending: { answer: new Promise(() => undefined), stop },
    });
    const { router, ends } = setup({ keeper });
    const [reply] = held();
    serve(reply, answer(envelope("<main><h1>C</h1></main>", "/c/")));
    const first = router.visit("/b/");
    const second = router.visit("/c/");
    await Promise.all([first, second]);
    expect(stop).toHaveBeenCalled();
    expect(heading()).toBe("C");
    expect(ends.map((detail) => detail.status)).toContain("superseded");
  });

  it("stops the flight of a path it fetches as a plain document", async () => {
    const press = pressed();
    const keeper = stubKeeper(press.hit);
    const { router } = setup({
      keeper: { ...keeper, plain: (path: string) => path === "/b/" },
    });
    serve(new Response("<p>doc</p>", { headers: { "content-type": "text/html" } }));
    await router.visit("/b/");
    expect(press.stop).toHaveBeenCalledTimes(1);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.headers.has("X-Next-Navigate")).toBe(false);
    expect(keeper.extract).toHaveBeenCalledWith("<p>doc</p>", "/b/");
    expect(heading()).toBe("X");
  });

  it("names the bare URL it loads while a visit is in flight", async () => {
    const { router, seams } = setup();
    const [reply, release] = held();
    serve(reply);
    expect(seams.going()).toBe("");
    const visit = router.visit("/b/#part");
    expect(seams.going()).toBe(`${location.origin}/b/`);
    await vi.waitFor(() => expect(calls).toHaveLength(1));
    release(answer(envelope()));
    await visit;
    expect(seams.going()).toBe("");
  });

  it("names the newer visit while the one it superseded settles", async () => {
    const { router, seams } = setup();
    const [stalled] = held();
    const [reply, release] = held();
    serve(stalled, reply);
    const first = router.visit("/b/");
    const second = router.visit("/c/");
    await first;
    expect(seams.going()).toBe(`${location.origin}/c/`);
    await vi.waitFor(() => expect(calls).toHaveLength(2));
    release(answer(envelope("<main><h1>C</h1></main>", "/c/")));
    await second;
    expect(seams.going()).toBe("");
  });

  it("tells the intent chunk which paths the history fetches plain", () => {
    const { seams } = setup({ keeper: { plain: (path: string) => path === "/b/" } });
    const plain = (path: string) => seams.plain(new URL(path, location.href));
    expect([plain("/b/#top"), plain("/c/")]).toEqual([true, false]);
  });
});

describe("a press inside the router", () => {
  // The router with the prefetch of the intent chunk built at boot.
  function pressing(): { router: Router } {
    const module = (name: string) =>
      name === "intent"
        ? (seams: HistoryHost) => createPrefetch(seams, { signal: listening.signal })
        : undefined;
    return setup({ kernel: { module: module as RouterKernel["module"] } });
  }

  function press(el: Element): void {
    el.dispatchEvent(
      new PointerEvent("pointerdown", { bubbles: true, pointerType: "mouse" }),
    );
  }

  it("answers the click with the request its press sent", async () => {
    pressing();
    serve(answer(envelope()));
    const link = document.getElementById("b")!;
    press(link);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.headers.get("X-Next-Prefetch")).toBe("full");
    const done = settled();
    expect(click(link)).toBe(true);
    expect((await done).status).toBe("complete");
    expect(calls).toHaveLength(1);
    expect(heading()).toBe("B");
  });

  it("keeps a press to its own end when Back restores a snapshot meanwhile", async () => {
    const { router } = pressing();
    const whole = envelope("<main><h1>C</h1></main>", "/c/", { complete: true });
    serve(
      answer(envelope('<main><h1>B</h1><a id="c" href="/c/">C</a></main>')),
      answer(whole),
    );
    const home = history.state as Entry;
    await router.visit("/b/");
    vi.useFakeTimers();
    press(document.getElementById("c")!);
    pop(home);
    await vi.advanceTimersByTimeAsync(0);
    expect(heading()).toBe("Home");
    expect(calls).toHaveLength(2);
    expect(calls[1]!.signal!.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1000);
    vi.useRealTimers();
    expect(calls[1]!.signal!.aborted).toBe(false);
    await router.visit("/c/");
    expect(calls).toHaveLength(2);
    expect(heading()).toBe("C");
  });
});

describe("foreign answers", () => {
  const PAGE_HTML = "<html><body><main><h1>F</h1></main></body></html>";

  function html(body = PAGE_HTML): Response {
    return new Response(body, { headers: { "content-type": "text/html" } });
  }

  it("remembers a URL that answered a document and loads it hard from then on", async () => {
    const { router, host } = setup();
    const fetch = serve(html());
    await router.visit("/b/");
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
    expect(JSON.parse(sessionStorage.getItem("nx:foreign")!)).toEqual(["/b/"]);
    expect(click(document.getElementById("b")!)).toBe(false);
    await router.visit("/b/");
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(host.assigned).toHaveLength(2);
  });

  it("remembers the final URL of a document once and forgets it on a flush", async () => {
    const { router } = setup();
    const login = (): Response => {
      const response = html();
      Object.defineProperty(response, "url", { value: `${location.origin}/login/` });
      return response;
    };
    serve(login(), login());
    await router.visit("/b/");
    await router.visit("/c/");
    expect(JSON.parse(sessionStorage.getItem("nx:foreign")!)).toEqual(["/login/"]);
    router.flush();
    expect(JSON.parse(sessionStorage.getItem("nx:foreign")!)).toEqual([]);
  });

  it("navigates when the session store holds no readable memo", async () => {
    const { router } = setup();
    sessionStorage.setItem("nx:foreign", "{");
    serve(answer(envelope()));
    await router.visit("/b/");
    expect(heading()).toBe("B");
  });

  it("reads the memo once, however many links it checks", () => {
    sessionStorage.setItem("nx:foreign", '["/b/"]');
    setup();
    const read = vi.spyOn(Storage.prototype, "getItem");
    const reads = read.mock.calls.length;
    for (let index = 0; index < 5; index += 1)
      expect(click(document.getElementById("b")!)).toBe(false);
    expect(read).toHaveBeenCalledTimes(reads);
  });

  it("keeps the fifty URLs remembered last", async () => {
    const paths = Array.from({ length: 51 }, (_, index) => `/f${index}/`);
    sessionStorage.setItem("nx:foreign", JSON.stringify(paths.slice(0, 50)));
    const { router } = setup({ kernel: { leaving: () => false } });
    serve(html(), html());
    await router.visit("/f0/");
    expect(calls).toHaveLength(0);
    await router.visit("/f50/");
    const kept = JSON.parse(sessionStorage.getItem("nx:foreign")!) as string[];
    expect(kept).toHaveLength(50);
    expect(kept[0]).toBe("/f1/");
    expect(kept.at(-1)).toBe("/f50/");
  });

  it("remembers a URL for the page when the session store refuses to keep it", async () => {
    const { router, host } = setup();
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    serve(html());
    await router.visit("/b/");
    await router.visit("/b/");
    expect(calls).toHaveLength(1);
    expect(host.assigned).toHaveLength(2);
  });

  it("remembers no stream it could not read", async () => {
    const { router } = setup();
    serve(new Response("", { headers: { "content-type": "text/event-stream" } }));
    await router.visit("/b/");
    expect(sessionStorage.getItem("nx:foreign")).toBeNull();
  });

  it("carves a foreign document into the page and fetches it plain from then on", async () => {
    const keeper = stubKeeper();
    const { router, host } = setup({
      router: { ...SETTINGS, foreign: "extract" },
      keeper: { extract: keeper.extract },
    });
    serve(
      html(),
      answer(envelope("<main><h1>C</h1></main>", "/c/")),
      html("<p>again</p>"),
    );
    await router.visit("/b/");
    expect(keeper.extract).toHaveBeenCalledWith(PAGE_HTML, "/b/");
    expect(heading()).toBe("X");
    expect(host.assigned).toEqual([]);
    await router.visit("/c/");
    await router.visit("/b/");
    expect(calls[2]!.headers.has("X-Next-Request")).toBe(false);
    expect(keeper.extract).toHaveBeenLastCalledWith("<p>again</p>", "/b/");
  });

  it("fetches a page a shared cache may hold as a plain document", async () => {
    const keeper = stubKeeper();
    const { router, host } = setup({ keeper: { extract: keeper.extract } });
    serve(
      answer(envelope(undefined, "/b/", { shared: true })),
      answer(envelope("<main><h1>C</h1></main>", "/c/")),
      html(),
    );
    await router.visit("/b/");
    await router.visit("/c/");
    await router.visit("/b/");
    expect(calls[2]!.headers.has("X-Next-Navigate")).toBe(false);
    expect(keeper.extract).toHaveBeenCalledWith(PAGE_HTML, "/b/");
    expect(host.assigned).toEqual([]);
    await router.visit("/b/");
    expect(host.assigned).toEqual([`${location.origin}/b/`]);
  });
});

describe("mount hooks after a navigation", () => {
  const WIDGET = '<main><h1>B</h1><div data-widget id="w"></div></main>';
  const START =
    '<div data-next-zone="flash">old</div>' +
    "<!--nx:s L1 S1--><main><h1>Home</h1></main><!--/nx:s L1 S1-->";

  function watch(): { roots: Element[]; widgets: Element[]; removed: Element[] } {
    const seen = {
      roots: [] as Element[],
      widgets: [] as Element[],
      removed: [] as Element[],
    };
    surface.onMount("[data-widget]", (el) => seen.widgets.push(el));
    for (const [name, list] of [
      ["next:mounted", seen.roots],
      ["next:removed", seen.removed],
    ] as const)
      document.addEventListener(name, (event) => list.push(event.target as Element), {
        signal: listening.signal,
      });
    return seen;
  }

  it("mounts a component of a swapped slot once per navigation", async () => {
    const { router } = setup({ page: START });
    const seen = watch();
    serve(answer(envelope(WIDGET)), answer(envelope(WIDGET, "/c/")));
    await router.visit("/b/");
    const main = document.querySelector("main")!;
    const widget = document.getElementById("w")!;
    expect(seen.roots).toEqual([main]);
    expect(seen.widgets).toEqual([widget]);
    await router.visit("/c/");
    expect(seen.roots).toEqual([main, main]);
    expect(seen.widgets).toEqual([widget, widget]);
    expect(seen.removed).toEqual([]);
  });

  it("tells the unmount of a component the next page drops", async () => {
    const { router } = setup({ page: START });
    const seen = watch();
    serve(answer(envelope(WIDGET)), answer(envelope("<main><h1>C</h1></main>", "/c/")));
    await router.visit("/b/");
    const widget = document.getElementById("w")!;
    await router.visit("/c/");
    expect(seen.removed).toEqual([widget]);
    expect(seen.widgets).toEqual([widget]);
  });

  it("mounts a zone of the kept chrome once on its own root", async () => {
    const { router } = setup({ page: START });
    const seen = watch();
    const fresh = '<div data-next-zone="flash"><p data-widget id="t">new</p></div>';
    serve(
      answer({
        ...envelope(),
        ops: [
          ...envelope().ops,
          { op: "morph", target: { zone: "flash" }, html: fresh },
        ],
      }),
    );
    await router.visit("/b/");
    const zone = document.querySelector("[data-next-zone=flash]")!;
    expect(zone.textContent).toBe("new");
    expect(seen.roots).toEqual([document.querySelector("main"), zone]);
    expect(seen.widgets).toEqual([document.getElementById("t")]);
  });
});

describe("the zones a page brings", () => {
  const AGES = 600_000;
  // A component of one question, its id new in every render, and what fills it.
  const component = (id: string, mode: string, body = ""): string =>
    `<div id="${id}" data-next-boundary="${id}" data-next-asks="k" ` +
    `data-next-token="t-${id}" data-next-defer="${mode}" data-next-state="idle">` +
    `${body}<button data-next-fetch></button></div>`;
  const filled = (id: string, html = "content") => ({
    op: "inner",
    target: { boundary: id },
    html,
    s: "ready",
  });
  const state = (): string | null =>
    document.querySelector("[data-next-boundary]")!.getAttribute("data-next-state");
  const slot = (body: string): string =>
    `<!--nx:s L1 S1--><main>${body}</main><!--/nx:s L1 S1-->`;
  let page: LivePage;
  let router: Router;

  beforeEach(() => {
    chained([["L1", "D1", "S1"]]);
    history.replaceState(null, "", "/a/1/");
    const context = { $router: SETTINGS, $stream: true };
    page = livePage({}, { context: () => context });
    surface = page.partial;
    createReader(page.kernel, listening);
    router = createRouter(page.kernel, fakeHost(), listening);
  });

  // The page at an address, its slot and each zone of the layout named after it.
  const landing = (href: string, slotted = href, names = ["side"]): Detail => ({
    version: "",
    layouts: [["L1", "D1", null]],
    ops: [
      { op: "morph", target: { slot: "L1" }, html: `<main>${slotted}</main>` },
      ...names.map((name) => zoneOp(name, href)),
      { op: "url", action: "push", href },
    ],
  });
  const land = async (held: HeldRequest, ...of: Parameters<typeof landing>) => {
    await held.reply(200, landing(...of));
    await page.clock.advance(1);
  };
  // Visit an address and answer it, returning the entry it left on.
  const visit = async (...of: Parameters<typeof landing>): Promise<unknown> => {
    void router.visit(of[0]);
    await flush();
    await land(page.last(), ...of);
    return history.state as unknown;
  };
  const traverse = async (state: unknown, href: string): Promise<void> => {
    pop(state, href);
    await flush();
    await page.clock.advance(1);
  };
  const main = (): string => document.querySelector("main")!.textContent;
  // Send a filter of a zone as the forms do, the address bar left alone.
  const filter = async (url: string, zone: string): Promise<HeldRequest> => {
    void page.partial.fetch({ url, zone, turn: "zone" });
    await flush();
    return page.last();
  };
  // Let every snapshot taken so far go stale.
  const stale = (): void =>
    void vi.spyOn(Date, "now").mockReturnValue(Date.now() + 60_000);

  describe("in an element the visitor carries along", () => {
    const carried = (body: string): string =>
      `<div data-next-persist="w">${body}</div>`;

    it.each<[string, () => Promise<unknown>]>([
      ["a refresh", () => page.refresh("cart")],
      ["a filter", () => filter("/a/1/?q=1", "cart")],
    ])("take the answer to %s of the page left", async (_name, ask) => {
      page.show(slot(`1${carried(zoneHtml("cart", "old"))}`));
      await ask();
      await visit("/a/2/", `2${carried(zoneHtml("cart", "two"))}`, []);
      await page.answer(page.sent[0]!, zoneOp("cart", "asked for"));
      await page.clock.advance(AGES);
      expect(page.text("cart")).toBe("asked for");
      expect(page.sent).toHaveLength(2);
    });

    it("take the answer to a filter of the page left after Back", async () => {
      page.show(slot(`1${carried(zoneHtml("cart", "old"))}`));
      const home = history.state as unknown;
      await visit("/a/2/", `2${carried(zoneHtml("cart", "two"))}`, []);
      const late = await filter("/a/2/?q=1", "cart");
      await traverse(home, "/a/1/");
      await page.answer(late, zoneOp("cart", "found"));
      expect(page.text("cart")).toBe("found");
    });

    it("keep the request of a component", async () => {
      createDefer(page.kernel, listening);
      page.show(slot(`1${carried(component("s-1", "load"))}`));
      await flush();
      await visit("/a/2/", `2${carried(component("s-9", "load"))}`, []);
      await page.answer(page.sent[0]!, filled("s-1"));
      expect(state()).toBe("ready");
      expect(page.gets().slice(2)).toEqual(["GET /a/2/ s-9"]);
      expect(page.aborted()).toEqual([false, false, true]);
    });
  });

  describe("with a component on them", () => {
    beforeEach(() => {
      createDefer(page.kernel, listening);
    });

    const press = async (): Promise<HeldRequest> => {
      document.querySelector<HTMLElement>("[data-next-fetch]")!.click();
      await flush();
      return page.last();
    };

    it("ask again for one left loading, after Back and Forward", async () => {
      page.show(slot(component("s-1", "load", "one")));
      await flush();
      await page.answer(page.last(), filled("s-1"));
      const home = history.state as unknown;
      const there = await visit("/a/2/", component("s-2", "load", "two"), []);
      await traverse(home, "/a/1/");
      await traverse(there, "/a/2/");
      const asked = page.gets().filter((get) => get.endsWith("s-2"));
      expect(asked).toHaveLength(2);
      await page.answer(page.last(), filled("s-2", "content"));
      expect(document.querySelector("main")!.textContent).toBe("content");
    });

    it("ask again for one opened over a stale snapshot as its page lands", async () => {
      page.show(slot(zoneHtml("wall", component("s-1", "manual"))));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      stale();
      await traverse(home, "/a/1/");
      const behind = page.last();
      await page.answer(await press(), filled("s-1"));
      const { length } = page.sent;
      const fresh = zoneHtml("wall", component("s-2", "manual"));
      await land(behind, "/a/1/", fresh, []);
      expect(page.gets().slice(length)).toEqual(["GET /a/1/ s-2"]);
    });

    it("ask again for a press still on its way as the page behind it lands", async () => {
      page.show(slot(zoneHtml("wall", component("s-1", "manual"))));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      stale();
      await traverse(home, "/a/1/");
      const behind = page.last();
      const pressed = await press();
      const fresh = zoneHtml("wall", component("s-2", "manual"));
      await land(behind, "/a/1/", fresh, []);
      expect(pressed.signal.aborted).toBe(true);
      expect(page.last().get).toBe("GET /a/1/ s-2");
      await page.answer(page.last(), filled("s-2"));
      expect(state()).toBe("ready");
    });
  });

  it("are written again by the whole page behind a shell", async () => {
    page.show(slot("1"));
    const { now, order } = page.kernel;
    const [at, later] = [now(), step()];
    const live = (): boolean => true;
    const shell = { place: order().place({ kind: "page", at, live }) };
    page.partial.apply(landing("/a/2/", zoneHtml("list", "shell"), []), shell);
    const whole = { place: order().place({ kind: "quiet", at: later, live }) };
    page.partial.apply(landing("/a/2/", zoneHtml("list", "whole"), []), whole);
    expect(page.text("list")).toBe("whole");
  });

  it("are owed past a chunk of the zones that comes after a visit", async () => {
    page.partial._reset();
    const zones = unloaded<ZonesFactory>("zones");
    page = livePage({}, { context: () => ({ $router: SETTINGS }), zones });
    surface = page.partial;
    router = createRouter(page.kernel, fakeHost(), listening);
    page.show(slot(zoneHtml("list", "old")));
    const home = history.state as unknown;
    await page.refresh("list");
    await visit("/a/2/", "two", []);
    zones.land(createZones);
    await flush();
    await traverse(home, "/a/1/");
    expect(page.gets().slice(1)).toEqual(["GET /a/1/ list"]);
  });

  it("wait for no GET that lost them to the page", async () => {
    page.show(zoneHtml("slow", "slow") + slot(zoneHtml("list", "one")));
    void router.visit("/a/1/?p=2");
    await flush();
    await page.refresh("slow,list");
    await land(page.sent[0]!, "/a/1/?p=2", zoneHtml("list", "two"), []);
    expect(page.aborted()[1]).toBe(false);
    expect(page.gets().slice(2)).toEqual(["GET /a/1/?p=2 list"]);
  });

  describe("over the layout it keeps", () => {
    it("end a filter where the visit keeps the scroll", async () => {
      page.show(zoneHtml("side", "one") + slot("1"));
      void router.visit("/a/2/", { scroll: false });
      await flush();
      const late = await filter("/a/1/?q=1", "side");
      await land(page.sent[0]!, "/a/2/");
      await page.answer(late, zoneOp("side", "filtered"));
      expect(page.text("side")).toBe("/a/2/");
    });

    it.each(["/a/2/", "/a/1/?q=2"])("end a tick of the page %s left", async (href) => {
      const attrs = 'data-next-poll="5000"';
      page.show(zoneHtml("side", "one", attrs) + slot("1"));
      await page.clock.advance(5_000);
      await visit(href);
      expect(page.gets()).toEqual(["GET /a/1/ side", `GET ${href}`]);
      expect(page.aborted()[0]).toBe(true);
      expect(page.text("side")).toBe(href);
    });

    it("pay a refresh older than the visit, whose GET they end", async () => {
      page.show(zoneHtml("side", "one") + slot("1"));
      await page.refresh("side");
      await visit("/a/2/");
      expect(page.aborted()[0]).toBe(true);
      await page.clock.advance(AGES);
      expect(page.sent).toHaveLength(2);
    });

    it("are asked for at its address by a refresh younger than the visit", async () => {
      page.show(zoneHtml("side", "one") + slot("1"));
      void router.visit("/a/2/");
      await flush();
      await page.refresh("side");
      await page.answer(page.sent[1]!, zoneOp("side", "newer"));
      await land(page.sent[0]!, "/a/2/");
      expect(page.gets().slice(2)).toEqual(["GET /a/2/ side"]);
    });

    it("end a younger refresh still on its way, which asked the page it left", async () => {
      page.show(zoneHtml("side", "one") + slot("1"));
      void router.visit("/a/2/");
      await flush();
      await page.refresh("side");
      await land(page.sent[0]!, "/a/2/");
      expect(page.aborted()).toEqual([false, true, false]);
      expect(page.gets().slice(2)).toEqual(["GET /a/2/ side"]);
    });

    it.each([
      ["whole", zoneOp("side", "saved")],
      ["in part", { op: "inner", target: { css: "#n" }, html: "saved" }],
    ])("cost no GET over what a save wrote %s meanwhile", async (_name, op) => {
      page.show(zoneHtml("side", '<b id="n">one</b>') + slot("1"));
      void router.visit("/a/2/");
      await flush();
      const save = { action: "/save/", zone: "side", background: true };
      void page.partial.submit(save);
      await flush();
      await page.answer(page.sent[1]!, op);
      expect(page.text("side")).toBe("saved");
      await land(page.sent[0]!, "/a/2/");
      await page.clock.advance(AGES);
      expect(page.sent).toHaveLength(2);
    });

    it("cost no GET as a visit lands over a filter sent after it", async () => {
      page.show(zoneHtml("side", "one") + slot("1"));
      void router.visit("/a/2/");
      await flush();
      void page.partial.fetch({ url: "/a/1/?q=1", zone: "side", turn: "zone" });
      await flush();
      await page.answer(page.sent[1]!, zoneOp("side", "filtered"));
      await land(page.sent[0]!, "/a/2/");
      await page.clock.advance(AGES);
      expect(page.text("side")).toBe("/a/2/");
      expect(page.sent).toHaveLength(2);
    });

    it("take nothing a filter of the last page asked for after the visit", async () => {
      page.show(zoneHtml("side", "one") + slot("1"));
      void router.visit("/a/2/");
      await flush();
      void page.partial.fetch({ url: "/a/1/?q=1", zone: "side", turn: "zone" });
      await flush();
      await land(page.sent[0]!, "/a/2/");
      await page.answer(page.sent[1]!, zoneOp("side", "filtered"));
      expect(page.text("side")).toBe("/a/2/");
    });

    it("take no rows of a batch the last page asked for", async () => {
      const more = '<a data-next-key="side-more" href="/a/1/?page=2">More</a>';
      const layout = zoneHtml("side", "one") + zoneHtml("side-more", more);
      page.show(layout + slot("1"));
      void router.visit("/a/2/");
      await flush();
      void page.partial.fetch({
        url: "/a/1/?page=2",
        zone: "side,side-more",
        turn: "zone",
        headers: { "X-Next-Merge": "append" },
      });
      await flush();
      await land(page.sent[0]!, "/a/2/", "two", ["side", "side-more"]);
      const rows = { op: "append", target: { zone: "side" }, html: "<p>row</p>" };
      await page.answer(page.sent[1]!, rows);
      expect(page.text("side")).toBe("/a/2/");
    });

    it("cost no GET for a reply sent from the page it replaced", async () => {
      page.show(zoneHtml("side", "one") + slot("1"));
      void page.partial.submit({ action: "/act/", zone: "side", background: true });
      await flush();
      await visit("/a/2/");
      await page.answer(page.sent[0]!, zoneOp("side", "late"));
      await page.clock.advance(AGES);
      expect(page.text("side")).toBe("late");
      expect(page.sent).toHaveLength(2);
    });
  });

  it("are asked for again by a refresh a prefetch of them is older than", async () => {
    page.show(zoneHtml("side", "one") + slot("1"));
    const kept = page.kernel.exchange(resolved("/a/2/"), {
      signal: new AbortController().signal,
      kind: "prefetch",
    });
    await flush();
    await page.refresh("side");
    await page.answer(page.sent[1]!, zoneOp("side", "newer"));
    void page.sent[0]!.reply(200, landing("/a/2/"));
    const at = page.kernel.asked(await kept);
    const place = page.kernel.order().place({ kind: "page", at, live: () => true });
    page.partial.apply(landing("/a/2/"), { place });
    await page.clock.advance(1);
    expect(page.gets().slice(2)).toEqual(["GET /a/2/ side"]);
  });

  it("are asked for again where a component of an older streamed page holds them", async () => {
    page.show(slot(zoneHtml("cart", "old")));
    void router.visit("/a/2/");
    await flush();
    await page.refresh("cart");
    await page.answer(page.sent[1]!, zoneOp("cart", "newer"));
    const body =
      '<div id="s-1" data-next-boundary="s-1" data-next-state="loading"></div>';
    const chunks = [
      { e: landing("/a/2/", body, []) },
      fill("s-1", zoneHtml("cart", "older")),
    ];
    const frames = chunks.map((data) => sse("patch", data));
    const painter = manualFrames();
    await page.sent[0]!.reply(200, [HELLO, ...frames].join(""), {
      "content-type": "text/event-stream",
    });
    painter.paint();
    await page.clock.advance(1);
    expect(page.text("cart")).toBe("older");
    expect(page.gets().slice(2)).toEqual(["GET /a/2/ cart"]);
  });

  describe("with a component that streams", () => {
    const box = (id: string): string =>
      `<div id="${id}" data-next-boundary="${id}" data-next-state="loading">wait</div>`;

    it.each([
      ["in a zone", (body: string) => zoneHtml("list", body)],
      ["beside every zone", (body: string) => body],
    ])("show its content %s", async (_name, around) => {
      page.show(slot("1"));
      const painter = manualFrames();
      void router.visit("/a/2/");
      await flush();
      const frames = [
        { e: landing("/a/2/", around(box("s-1")), []) },
        fill("s-1", "content"),
      ].map((data) => sse("patch", data));
      await page.sent[0]!.reply(200, [HELLO, ...frames].join(""), {
        "content-type": "text/event-stream",
      });
      painter.paint();
      await page.clock.advance(1);
      expect(main()).toBe("content");
    });

    it("show that of a layout whose document streams over a visit and Back", async () => {
      vi.spyOn(document, "readyState", "get").mockReturnValue("interactive");
      const painter = manualFrames();
      page.show(zoneHtml("side", box("s-1")) + slot("1"));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      await traverse(home, "/a/1/");
      expect(main()).toBe("1");
      window.$nx!.push(fill("s-1", "content"));
      await flush();
      painter.paint();
      await flush();
      expect(page.text("side")).toBe("content");
      delete window.$nx;
    });
  });

  describe("back from a snapshot", () => {
    it("are asked for again where the page left owed them", async () => {
      page.show(slot(zoneHtml("list", "old") + zoneHtml("calm", "x")));
      await page.refresh("list", 5_000);
      await page.answer(page.sent[0]!, zoneOp("list", "one"));
      await page.refresh("list", 5_000);
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      await traverse(home, "/a/1/");
      // The window the refresh named goes on over the visit and Back.
      expect(page.sent).toHaveLength(2);
      await page.clock.advance(5_000);
      expect(page.gets()).toEqual(["GET /a/1/ list", "GET /a/2/", "GET /a/1/ list"]);
      await page.answer(page.last(), zoneOp("list", "fresh"));
      // Nothing is owed the second time, so Back asks for nothing.
      await visit("/a/2/", "two", []);
      await traverse(home, "/a/1/");
      await page.clock.advance(AGES);
      expect(page.gets().slice(3)).toEqual(["GET /a/2/"]);
      expect(page.text("list")).toBe("fresh");
    });

    it("are asked for again, a list with its link, where Back ends their batch", async () => {
      page.show(listHtml("<p>1</p>", moreHtml(2)) + slot("1"));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      document.querySelector<HTMLElement>('[data-next-zone="feed-more"] a')!.click();
      await flush();
      await traverse(home, "/a/1/");
      expect(page.last().get).toBe("GET /a/1/ feed,feed-more");
      expect(page.aborted()).toEqual([false, true, false]);
    });

    it("are asked for again where a message came since", async () => {
      page.show(slot(zoneHtml("list", "old")));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      await page.refresh("list");
      expect(page.sent).toHaveLength(1);
      await traverse(home, "/a/1/");
      expect(page.gets().slice(1)).toEqual(["GET /a/1/ list"]);
    });

    it("leave the page that answers a stale one to bring them", async () => {
      page.show(slot(zoneHtml("list", "old")) + zoneHtml("side", "one"));
      const home = history.state as unknown;
      await visit("/a/2/");
      await page.refresh("list");
      const now = Date.now();
      vi.spyOn(Date, "now").mockReturnValue(now + 60_000);
      await traverse(home, "/a/1/");
      expect(page.gets().slice(1)).toEqual(["GET /a/1/"]);
      await land(page.last(), "/a/1/", zoneHtml("list", "fresh"));
      await page.clock.advance(AGES);
      expect(page.sent).toHaveLength(2);
    });

    it("take nothing a filter of the page left asked for", async () => {
      page.show(slot(zoneHtml("list", "old")));
      const home = history.state as unknown;
      await visit("/a/2/", zoneHtml("list", "two"), []);
      void page.partial.fetch({ url: "/a/2/?q=1", zone: "list", turn: "zone" });
      await flush();
      await traverse(home, "/a/1/");
      await page.answer(page.sent[1]!, zoneOp("list", "found"));
      expect(page.text("list")).toBe("old");
    });

    it.each([
      ["once", false],
      ["again after an action", true],
    ])("are left to a filter beside a page asked for %s", async (_name, acts) => {
      page.show(slot(zoneHtml("list", "old")));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      vi.spyOn(Date, "now").mockReturnValue(Date.now() + 60_000);
      await traverse(home, "/a/1/");
      void page.partial.fetch({ url: "/a/1/?q=1", zone: "list", turn: "zone" });
      await flush();
      if (acts) await page.act({ op: "event", name: "liked", detail: {} });
      const asked = page.sent.filter((_, index) => page.gets()[index] === "GET /a/1/");
      await land(asked.at(-1)!, "/a/1/", zoneHtml("list", "fresh"), []);
      expect(page.text("list")).toBe("fresh");
      await page.answer(page.sent[2]!, zoneOp("list", "found"));
      expect(page.text("list")).toBe("found");
    });

    it("keep what a filter found over a stale one as its page lands", async () => {
      page.show(slot(zoneHtml("list", "all")));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      stale();
      await traverse(home, "/a/1/");
      const behind = page.last();
      await filter("/a/1/?q=1", "list");
      await page.answer(page.last(), zoneOp("list", "found"));
      await land(behind, "/a/1/", zoneHtml("list", "all"), []);
      expect(page.text("list")).toBe("found");
    });

    it.each([
      ["that filter", "/a/1/", "/a/1/?q=pear"],
      ["the page it was sent to", "/login/", "/login/"],
    ])(
      "are asked for at the address of %s once the page behind a filter lands",
      async (_name, answered, shown) => {
        const form =
          '<form method="get" action="/a/1/" data-next-target="list">' +
          '<input name="q" value="pear" data-next-trigger="input"></form>';
        page.show(slot(zoneHtml("list", "all") + form));
        const home = history.state as unknown;
        await visit("/a/2/", "two", []);
        stale();
        await traverse(home, "/a/1/");
        const behind = page.last();
        await page.filter();
        const filtered = page.last();
        const brought = landing(answered, zoneHtml("list", "all") + form, []);
        (brought.ops as unknown[]).push({ op: "meta", title: "Behind" });
        behind.url = location.origin + answered;
        await behind.reply(200, brought);
        await page.clock.advance(1);
        expect(location.pathname + location.search).toBe(shown);
        expect(document.title).toBe("Behind");
        await page.answer(filtered, zoneOp("list", "pears"));
        await page.refresh("list");
        expect(page.gets().at(-1)).toBe(`GET ${shown} list`);
      },
    );

    // The page behind a stale one, held by its stylesheet until the answer runs it.
    const held = async (body: string): Promise<() => Promise<void>> => {
      let ready = (): void => undefined;
      page.partial._reset();
      page = livePage(
        { loadLink: (_url, _nonce, done) => (ready = () => done(true)) },
        { context: () => ({ $router: SETTINGS }) },
      );
      surface = page.partial;
      router = createRouter(page.kernel, fakeHost(), listening);
      page.show(slot(body));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      stale();
      await traverse(home, "/a/1/");
      const brought = landing("/a/1/", body, []);
      (brought.ops as unknown[]).push({ op: "meta", title: "Behind" });
      const assets = [{ kind: "css", url: "/horse.css", load: "link" }];
      await page.last().reply(200, { ...brought, assets });
      return async () => {
        ready();
        await flush();
        await page.clock.advance(1);
      };
    };

    it("leave the bar to a filter sent as the page behind them waits", async () => {
      const land = await held(zoneHtml("list", "all"));
      history.replaceState(history.state, "", "/a/1/?q=1");
      await page.answer(await filter("/a/1/?q=1", "list"), zoneOp("list", "found"));
      await land();
      expect(location.search).toBe("?q=1");
      expect(page.text("list")).toBe("found");
    });

    const layered = async (land: () => Promise<unknown>): Promise<void> => {
      void page.partial.layers.open(null, "/item/", "sheet");
      await flush();
      await page.answer(page.last(), zoneOp("sheet", "body"));
      await land();
      expect(location.pathname).toBe("/item/");
      page.partial.layers.close({ dismiss: true, reason: "x" });
      await flush();
    };

    it("leave the bar to a layer opened as the page behind them waits", async () => {
      await layered(await held(zoneHtml("list", "all")));
      expect(location.pathname).toBe("/a/1/");
      expect(document.title).toBe("Behind");
    });

    it("give the title to a filtered page under a layer", async () => {
      page.show(slot(zoneHtml("list", "all")));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      stale();
      await traverse(home, "/a/1/");
      const behind = page.last();
      history.replaceState(history.state, "", "/a/1/?q=1");
      await page.answer(await filter("/a/1/?q=1", "list"), zoneOp("list", "found"));
      const brought = landing("/a/1/", zoneHtml("list", "all"), []);
      (brought.ops as unknown[]).push({ op: "meta", title: "Behind" });
      await layered(async () => {
        await behind.reply(200, brought);
        await page.clock.advance(1);
      });
      expect(location.pathname + location.search).toBe("/a/1/?q=1");
      expect(document.title).toBe("Behind");
    });

    it("keep the rows a pager loaded, with the address that records them", async () => {
      const more = (n: number): string =>
        `<a href="?page=${n}" data-next-key="list-more" data-next-url="replace" ` +
        'data-next-target="list,list-more" data-next-merge="append">More</a>';
      const body = zoneHtml("list", "<p>1</p>") + zoneHtml("list-more", more(2));
      createMore(page.kernel);
      page.show(slot(body));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      stale();
      await traverse(home, "/a/1/");
      const behind = page.last();
      document.querySelector<HTMLElement>("[data-next-key=list-more]")!.click();
      await flush();
      await page.answer(
        page.last(),
        { op: "append", target: { zone: "list" }, html: "<p>2</p>" },
        { op: "append", dedupe: "key", target: { zone: "list-more" }, html: more(3) },
      );
      await land(behind, "/a/1/", body, []);
      expect(page.text("list")).toBe("12");
      expect(location.search).toBe("?page=2&_restore=page");
      expect(document.querySelector("[href='?page=3']")).not.toBeNull();
    });

    it("bring nothing on a hash move once a layer over a stale one is closed", async () => {
      page.show(slot(zoneHtml("list", "all")));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      stale();
      await traverse(home, "/a/1/");
      const behind = page.last();
      void page.partial.layers.open(null, "/item/", "sheet");
      await flush();
      await page.answer(page.last(), zoneOp("sheet", "body"));
      await land(behind, "/a/1/", zoneHtml("list", "fresh"), []);
      expect(location.pathname).toBe("/item/");
      page.partial.layers.close({ dismiss: true, reason: "x" });
      await flush();
      const { length } = page.sent;
      await traverse(history.state, "/a/1/#x");
      expect(page.sent).toHaveLength(length);
      expect(page.text("list")).toBe("fresh");
    });

    it("are asked for at the address a filter over a stale one moved it to", async () => {
      page.show(slot(zoneHtml("list", "all")));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      stale();
      await traverse(home, "/a/1/");
      history.replaceState(history.state, "", "/a/1/?q=1");
      await filter("/a/1/?q=1", "list");
      await page.act({ op: "event", name: "liked", detail: {} });
      expect(page.gets().at(-1)).toBe("GET /a/1/?q=1");
    });

    it("are asked for anew where the visitor left ahead of a filter", async () => {
      page.show(slot(zoneHtml("list", "all")));
      history.replaceState(history.state, "", "/a/1/?q=1");
      const home = history.state as unknown;
      await filter("/a/1/?q=1", "list");
      await visit("/a/2/", "two", []);
      await traverse(home, "/a/1/?q=1");
      expect(page.gets().slice(2)).toEqual(["GET /a/1/?q=1"]);
      await land(page.last(), "/a/1/?q=1", zoneHtml("list", "found"), []);
      expect(page.text("list")).toBe("found");
    });

    it("are asked for anew where the visitor left ahead of a fresh render", async () => {
      page.show(slot(zoneHtml("list", "old")));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      stale();
      await traverse(home, "/a/1/");
      await visit("/a/3/", "three", []);
      await traverse(home, "/a/1/");
      expect(page.gets().at(-1)).toBe("GET /a/1/");
      await land(page.last(), "/a/1/", zoneHtml("list", "fresh"), []);
      expect(page.text("list")).toBe("fresh");
    });

    it("end a filter of the page left, also where the snapshot is stale", async () => {
      page.show(zoneHtml("side", "one") + slot("1"));
      const home = history.state as unknown;
      await visit("/a/2/");
      const late = await filter("/a/2/?q=1", "side");
      stale();
      await traverse(home, "/a/1/");
      await land(page.last(), "/a/1/", "1");
      await page.answer(late, zoneOp("side", "filtered"));
      expect(page.text("side")).toBe("/a/1/");
    });

    it("end a filter of the page left where no snapshot stands", async () => {
      page.show(zoneHtml("side", "one") + slot("1"));
      await visit("/a/2/");
      const late = await filter("/a/2/?q=1", "side");
      await traverse({ next: 1, kind: "nav", key: "gone" }, "/a/1/");
      await land(page.last(), "/a/1/");
      await page.answer(late, zoneOp("side", "filtered"));
      expect(page.text("side")).toBe("/a/1/");
    });

    it.each([
      ["no element", (body: string) => body],
      ["a kept one", (body: string) => `<div id="w" data-next-keep>${body}</div>`],
    ])("are asked for inside %s where a message came since", async (_name, around) => {
      page.show(slot(around(zoneHtml("cart", "old"))));
      const home = history.state as unknown;
      await visit("/a/2/", `<section>${zoneHtml("cart", "two")}</section>`, []);
      await page.refresh("cart");
      await page.answer(page.last(), zoneOp("cart", "newest"));
      await traverse(home, "/a/1/");
      expect(page.gets().slice(2)).toEqual(["GET /a/1/ cart"]);
    });

    it("are owed beside a kept node that grew a zone since", async () => {
      const kept = (body: string): string =>
        `<div id="k" data-next-keep>${zoneHtml("kept", body)}</div>`;
      page.show(slot(kept("k") + zoneHtml("list", "old")));
      const home = history.state as unknown;
      await page.refresh("list");
      await visit("/a/2/", kept("k"), []);
      const grown = await filter("/a/2/?q=1", "kept");
      await page.answer(grown, zoneOp("kept", `k${zoneHtml("extra", "")}`));
      await traverse(home, "/a/1/");
      expect(page.gets().slice(3)).toEqual(["GET /a/1/ list"]);
    });

    it("keep no busy mark in a kept node, which no render behind it writes", async () => {
      const kept = `<div id="k" data-next-keep>${zoneHtml("cart", "old")}</div>`;
      page.show(slot(kept));
      const home = history.state as unknown;
      await page.refresh("cart");
      await visit("/a/2/", "two", []);
      stale();
      await traverse(home, "/a/1/");
      await land(page.last(), "/a/1/", kept, []);
      expect(page.text("cart")).toBe("old");
      expect(document.querySelector("[data-next-busy]")).toBeNull();
    });

    it("are asked for with one GET where a later page wrote them", async () => {
      page.show(
        zoneHtml("side", "/a/1/") +
          zoneHtml("top", "/a/1/") +
          slot(zoneHtml("list", "1")),
      );
      const home = history.state as unknown;
      await visit("/a/2/", "two", ["side", "top"]);
      await traverse(home, "/a/1/");
      expect(main()).toBe("1");
      expect(page.gets().slice(1)).toEqual(["GET /a/1/ side,top"]);
    });

    it("are asked for again where a filter of the page left is ended", async () => {
      page.show(zoneHtml("side", "one") + slot("1"));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      void page.partial.fetch({ url: "/a/2/?q=1", zone: "side", turn: "zone" });
      await flush();
      await traverse(home, "/a/1/");
      expect(page.aborted()).toEqual([false, true, false]);
      expect(page.gets().slice(2)).toEqual(["GET /a/1/ side"]);
    });

    it("send nothing where no later page wrote them", async () => {
      page.show(zoneHtml("side", "one") + slot(zoneHtml("list", "1")));
      await page.refresh("side,list");
      await page.answer(page.sent[0]!, zoneOp("side", "1"), zoneOp("list", "1"));
      const home = history.state as unknown;
      await visit("/a/2/", "two", []);
      await traverse(home, "/a/1/");
      await page.clock.advance(AGES);
      expect(page.gets().slice(1)).toEqual(["GET /a/2/"]);
    });

    it("are those of the entry a jump over several lands on, and forth", async () => {
      page.show(zoneHtml("side", "/a/1/") + slot("1"));
      const home = history.state as unknown;
      await visit("/a/2/");
      const far = await visit("/a/3/");
      await traverse(home, "/a/1/");
      expect(main()).toBe("1");
      expect(page.gets().slice(2)).toEqual(["GET /a/1/ side"]);
      await page.answer(page.last(), zoneOp("side", "/a/1/"));
      await traverse(far, "/a/3/");
      expect(main()).toBe("/a/3/");
      expect(page.gets().slice(3)).toEqual(["GET /a/3/ side"]);
    });

    it("let no GET of the page just left land on the next one", async () => {
      page.show(zoneHtml("side", "/a/1/") + slot("1"));
      const home = history.state as unknown;
      const next = await visit("/a/2/");
      await traverse(home, "/a/1/");
      await traverse(next, "/a/2/");
      expect(page.gets().slice(1)).toEqual(["GET /a/1/ side", "GET /a/2/ side"]);
      expect(page.aborted().slice(1)).toEqual([true, false]);
    });

    it("are asked for by no pop that closes a layer over the page", async () => {
      page.show(zoneHtml("side", "/a/1/") + slot("1"));
      const home = history.state as unknown;
      const under = await visit("/a/2/");
      void page.partial.layers.open(null, "/photo/", "photo");
      await flush();
      await page.answer(page.last(), zoneOp("photo", "photo"));
      await traverse(under, "/a/2/");
      expect(document.querySelector("dialog")).toBeNull();
      expect(page.text("side")).toBe("/a/2/");
      await traverse(home, "/a/1/");
      expect(page.gets().slice(2)).toEqual(["GET /a/1/ side"]);
      expect(page.loads).toEqual([]);
    });
  });
});

describe("a layer that shares the history with the router", () => {
  let page: LivePage;
  let router: Router;
  let pipes: PlayedPipe[];
  let seams: HistoryHost;

  const bar = (): string => location.pathname + location.search;
  const step = (href: string, body: string): unknown[] => [
    { op: "url", action: "push", href },
    zoneOp("z", body),
  ];

  beforeEach(() => {
    chained([["L1", "D1", "S1"]]);
    history.pushState(null, "", "/");
    const { adapter, opened } = playedTransport();
    pipes = opened;
    const $router = { ...SETTINGS, intercept: "links", snapshots: 0 };
    page = livePage({ transports: [adapter] }, { context: () => ({ $router }) });
    surface = page.partial;
    router = createRouter(page.kernel, fakeHost(), listening, (given, signal) => {
      seams = given;
      return createHistory(given, signal);
    });
    page.show(`<i data-next-stream="/live/"></i>${PAGE}`);
  });

  // Open the layer a plain link leads to and take it to its second step.
  async function steps(): Promise<void> {
    click(document.getElementById("b")!);
    await flush();
    await page.last().reply(200, {
      version: "",
      ops: [{ op: "layer.open", href: "/b/", zone: "z" }],
    });
    await page.last().answer(zoneOp("z", "one"));
    page.partial.apply({ version: "", ops: step("/b/2/", "two") });
  }

  it.each<[string, () => (by: number) => Promise<void>]>([
    ["of the browser", () => traverse],
    [
      "in memory",
      () => {
        const shell = memoryHistory();
        page.navigation.configure({ history: shell });
        return (by) => (shell.go(by), flush());
      },
    ],
  ])("brings its steps and its host over a history %s", async (_name, history) => {
    const go = history();
    await steps();
    await go(-1);
    const { get, headers } = page.last();
    expect([get, headers.get("X-Next-Origin")]).toEqual(["GET /b/ z", "/"]);
    expect(headers.has("X-Next-Navigate")).toBe(false);
    await page.last().answer(zoneOp("z", "one"));
    expect([page.text("z"), page.kernel.pages.pathFor()]).toEqual(["one", "/b/"]);
    await go(-1);
    expect([surface.layers.size(), heading()]).toEqual([0, "Home"]);
    expect(page.kernel.pages.pathFor()).toBe("/");
    expect([page.gets().length, page.loads]).toEqual([3, []]);
  });

  it("goes with a visit that brings a whole body, its step on the way dropped", async () => {
    await steps();
    await traverse(-1);
    const late = page.last();
    void router.visit("/c/");
    await flush();
    expect([late.signal.aborted, surface.layers.size()]).toEqual([true, 0]);
    await page.last().reply(200, bodied("<main><h1>C</h1></main>", "/c/"));
    await late.answer(zoneOp("z", "one"));
    expect([heading(), bar(), page.loads]).toEqual(["C", "/c/", []]);
    expect(document.querySelector("dialog")).toBeNull();
    void router.visit("/d/");
    await flush();
    expect(page.last().headers.get("X-Next-Origin")).toBe("/c/");
  });

  it("leaves a frame for the page on screen to it while a Back brings another", async () => {
    void router.visit("/c/");
    await flush();
    await page.last().reply(200, envelope("<main><h1>C</h1></main>", "/c/"));
    await traverse(-1);
    const back = page.last();
    void surface.layers.open(null, "/pick/", "z");
    await flush();
    await page.last().answer(zoneOp("z", "pick"));
    const ops = [
      { op: "inner", target: { css: "main h1" }, html: "C, fresh" },
      { op: "url", action: "replace", href: "/c/?n=1" },
      { op: "meta", title: "C (1)" },
      { op: "refresh", zone: "flash" },
    ];
    pipes[0]!.message(JSON.stringify({ version: "", ops }));
    await flush();
    expect([heading(), bar(), document.title]).toEqual(["C, fresh", "/pick/", "C (1)"]);
    expect(page.last().get).toBe("GET /c/?n=1 flash");
    await back.reply(200, envelope("<main><h1>Home</h1></main>", "/"));
    expect([heading(), bar(), surface.layers.size()]).toEqual(["Home", "/pick/", 1]);
    surface.layers.close({ dismiss: true });
    expect([bar(), document.title, page.loads]).toEqual(["/", "Page /", []]);
  });

  describe("and a link to a place", () => {
    const jump = (href = "#spot"): string =>
      `<a id="jump" href="${href}">jump</a><p id="spot">spot</p>`;
    const link = (): HTMLAnchorElement =>
      document.querySelector<HTMLAnchorElement>("#jump")!;
    const place = (): string => bar() + location.hash;

    // Follow the link as the browser does, unless the router took the click.
    async function follow(): Promise<boolean> {
      const taken = click(link());
      if (!taken) await jumpTo(link().hash);
      return taken;
    }

    async function open(html: string, href?: string, attrs = ""): Promise<void> {
      document.body.insertAdjacentHTML("beforeend", `<a id="opener" ${attrs}></a>`);
      void surface.layers.open(document.getElementById("opener"), href, "z");
      await flush();
      if (href) await page.last().answer(zoneOp("z", html));
      else document.querySelector("dialog [data-next-zone]")!.innerHTML = html;
    }

    it.each<[string, () => Promise<void>, string, number]>([
      ["a layer", () => open(jump(), "/w/"), "/w/", 1],
      [
        "a layer, spelled with its address",
        () => open(jump("/w/#spot"), "/w/"),
        "/w/",
        1,
      ],
      [
        "a step of a layer",
        async () => {
          await open("one", "/w/");
          page.partial.apply({ version: "", ops: step("/w/2/", jump()) });
        },
        "/w/2/",
        1,
      ],
      [
        "a layer over a layer",
        async () => {
          await open("lower", "/w/");
          await open(jump(), "/w/upper/");
        },
        "/w/upper/",
        2,
      ],
      ["a layer without an address", () => open(jump()), "/", 1],
      [
        "a layer with its address out of the history",
        () => open(jump(), "/w/", 'data-next-history="off"'),
        "/",
        1,
      ],
      [
        "the page under a layer",
        async () => {
          document.body.insertAdjacentHTML("afterbegin", jump());
          await open("over it", "/w/");
        },
        "/w/",
        1,
      ],
    ])(
      "in %s is left to the browser, and Back from it",
      async (_name, arrange, at, size) => {
        await arrange();
        const { length } = page.sent;
        // So no prefetch asks for it either.
        expect(seams.owned(new URL(seams.pages.link(link())!), link())).toBe(false);
        expect(await follow()).toBe(false);
        expect([place(), surface.layers.size()]).toEqual([`${at}#spot`, size]);
        await traverse(-1);
        expect([place(), surface.layers.size()]).toEqual([at, size]);
        expect([page.sent.length, page.loads]).toEqual([length, []]);
      },
    );

    const unlisted = (attrs = ""): Promise<void> =>
      open(
        jump("/w/#spot").replace("<a", `<a ${attrs}`),
        "/w/",
        'data-next-history="off"',
      );

    it("spelled with an address the bar does not show scrolls there and stays", async () => {
      await unlisted();
      expect(await follow()).toBe(true);
      expect(intoView.mock.contexts).toEqual([document.getElementById("spot")]);
      expect([place(), surface.layers.size(), page.loads]).toEqual(["/", 1, []]);
    });

    it("that the page keeps from the router is the browser's however spelled", async () => {
      await unlisted('data-next-router="off"');
      expect(click(link())).toBe(false);
      expect(intoView).not.toHaveBeenCalled();
    });

    it("a script visits is a jump on the document, a layer over it kept", async () => {
      await open(jump(), "/w/");
      const { length } = page.sent;
      await router.visit("#spot");
      await flush();
      expect([place(), surface.layers.size()]).toEqual(["/w/#spot", 1]);
      expect([page.sent.length, page.loads]).toEqual([length, []]);
      // The scroll of the page under it is not touched, so none is saved.
      expect(sessionStorage.getItem("nx:scroll")).toBeNull();
    });

    it("on the page under its layer visits that page", async () => {
      await open(jump("/#spot"), "/w/");
      expect(await follow()).toBe(true);
      await page.last().reply(200, envelope("<main><p id=spot>s</p></main>", "/"));
      expect([place(), surface.layers.size(), page.loads]).toEqual(["/#spot", 0, []]);
    });
  });
});

describe("the parse hooks of a custom backend", () => {
  it("decodes the answer through the hook its content type names", async () => {
    const type = "application/x-custom";
    const { router } = setup({ router: { ...SETTINGS, type } });
    surface.parseHook(type, (_response, body) => JSON.parse(body.slice(5)) as unknown);
    serve(
      new Response(`)]}'\n${JSON.stringify(envelope())}`, {
        headers: { "content-type": type },
      }),
    );
    await router.visit("/b/");
    expect(heading()).toBe("B");
  });
});
