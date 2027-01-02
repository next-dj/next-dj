import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Mock } from "vitest";
import { createPartial } from "./partial";
import type { PartialSurface } from "./partial";
import type { Applied } from "./apply";
import type { Kernel } from "./kernel";
import { createPrefetch } from "./prefetch";
import { CONTENT_TYPE } from "./protocol";
import type { Layout } from "./layout";
import type { HistoryHost, Prefetched, Prefetcher, Settings } from "./router";
import { chunkModules, historyHost, pagesOf, resolved } from "./test-doubles";
import type { IntersectionAdapter } from "./triggers";
import type { FetchAdapter } from "./wire";

interface Asked {
  href: string;
  signal: AbortSignal;
  extra: Record<string, string> | undefined;
}

type Reply = Response | ((signal: AbortSignal) => Promise<Response>);

type Prefetch = Prefetcher;

const SHELL = { version: "v1", ops: [], layouts: [["L1", "D1", null]] };

let listening: AbortController;
let surface: PartialSurface;
let kernel: Kernel;
let applied: ((detail: Applied) => void)[];
let asked: Asked[];
let replies: Reply[];
let chain: Layout[];
let settings: Settings;
let cleared: Mock<() => void>;
let plains: string[];
let going: string;
let epoch: number;
let redirects: (RequestRedirect | undefined)[];

beforeEach(() => {
  listening = new AbortController();
  epoch = 0;
  redirects = [];
  asked = [];
  replies = [];
  plains = [];
  going = "";
  chain = [["L1", "D1", "S1"]];
  settings = { prefetch: "intent", prefetch_delay: 0.02 };
  cleared = vi.fn<() => void>();
  applied = [];
  vi.stubGlobal("fetch", (_input: string, init: RequestInit) => {
    redirects.push(init.redirect);
    const reply = replies.shift() ?? shell();
    return reply instanceof Response ? Promise.resolve(reply) : reply(init.signal!);
  });
  ({ partial: surface, kernel } = createPartial({
    ...chunkModules,
    dispatch: () => undefined,
    mergeContext: () => undefined,
  }));
});

afterEach(() => {
  listening.abort();
  surface._reset();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  Reflect.deleteProperty(navigator, "connection");
  Reflect.deleteProperty(document, "elementFromPoint");
  document.body.innerHTML = "";
});

function shell(
  body: unknown = SHELL,
  init: { status?: number; headers?: Record<string, string> } = {},
): Response {
  return new Response(JSON.stringify(body), {
    ...init,
    headers: { "content-type": CONTENT_TYPE, ...init.headers },
  });
}

function host(): HistoryHost {
  return historyHost({
    partial: surface,
    exchange: (url, exchange) => kernel.exchange(url, exchange),
    arm: (controller) => kernel.arm(controller),
    backoff: (attempt) => kernel.backoff(attempt),
    version: () => kernel.version(),
    parse: (type, body) => kernel.parse(type, body),
    serve: (name, handler) => kernel.serve(name, handler),
    hook: (phase, order, run) => {
      if (phase === "applied") applied.push(run as (detail: Applied) => void);
      kernel.hook(phase, order, run);
    },
    settings: () => settings,
    chain: () => chain,
    ask: (href, signal, extra, redirect) => {
      asked.push({ href, signal, extra });
      return kernel.exchange(href, {
        signal,
        kind: "prefetch",
        headers: extra,
        speculative: true,
        redirect,
      });
    },
    owned: (url) => url.origin === location.origin && !url.pathname.startsWith("/x/"),
    plain: (url) => plains.includes(url.pathname + url.search),
    going: () => going,
    epoch: () => epoch,
    flush: cleared,
  });
}

function make(observer?: IntersectionAdapter): Prefetch {
  return createPrefetch(host(), { signal: listening.signal }, observer);
}

function hrefs(): string[] {
  return asked.map((call) => new URL(call.href).pathname);
}

function fire(el: EventTarget, type: string, init: MouseEventInit = {}): void {
  el.dispatchEvent(new MouseEvent(type, { bubbles: true, ...init }));
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function held(): (response?: Response) => void {
  let answer: (response: Response) => void = () => undefined;
  replies.push(
    (signal) =>
      new Promise<Response>((done, fail) => {
        answer = done;
        signal.addEventListener("abort", () => fail(signal.reason as Error));
      }),
  );
  return (response = shell()) => answer(response);
}

const at = (path: string): string => `${location.origin}${path}`;

describe("intent", () => {
  it("prefetches a hovered link once the delay passes, as a marked request", async () => {
    document.body.innerHTML = '<a id="l" href="/b/#part"><span id="s">B</span></a>';
    make();
    const link = document.getElementById("l")!;
    const inner = document.getElementById("s")!;
    fire(link, "pointerover");
    fire(link, "pointerout", { relatedTarget: inner });
    fire(inner, "pointerover");
    await wait(5);
    expect(asked).toEqual([]);
    await wait(40);
    expect(asked).toEqual([
      {
        href: at("/b/"),
        signal: expect.any(AbortSignal),
        extra: { "X-Next-Prefetch": "1" },
      },
    ]);
  });

  it("drops a hover or a focus that leaves before the delay", async () => {
    document.body.innerHTML =
      '<a id="l" href="/b/">B</a><p id="p">p</p><a id="x" href="/x/">x</a>';
    make();
    const link = document.getElementById("l")!;
    fire(document.body, "pointerout");
    fire(document.getElementById("x")!, "pointerover");
    fire(link, "pointerover", { clientX: 1 });
    fire(link, "pointerout", { relatedTarget: document.getElementById("p") });
    link.dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
    link.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
    await wait(40);
    expect(asked).toEqual([]);
  });

  it("arms no hover for a link content carries under a resting pointer", async () => {
    document.body.innerHTML =
      '<p id="p">p</p><a id="l" href="/b/"><span id="s">B</span></a>';
    make();
    const link = document.getElementById("l")!;
    fire(document.getElementById("p")!, "pointerover", { clientX: 5, clientY: 5 });
    fire(link, "pointerover", { clientX: 5, clientY: 5 });
    await wait(40);
    expect(asked).toEqual([]);
    fire(document.getElementById("s")!, "pointerover", { clientX: 6, clientY: 5 });
    await wait(40);
    expect(hrefs()).toEqual(["/b/"]);
  });

  it("arms the hover on the spot of a press, and a focus on a resting pointer", async () => {
    document.body.innerHTML =
      '<p id="p">p</p><a id="a" href="/a/">A</a><a id="b" href="/b/">B</a>';
    make();
    const spot = { clientX: 5, clientY: 5 };
    fire(document.getElementById("p")!, "pointerdown", spot);
    fire(document.getElementById("a")!, "pointerover", spot);
    await wait(40);
    fire(document.getElementById("b")!, "pointerover", spot);
    await wait(40);
    expect(hrefs()).toEqual(["/a/"]);
    document
      .getElementById("b")!
      .dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
    await wait(40);
    expect(hrefs()).toEqual(["/a/", "/b/"]);
  });

  it("reads the links under a layer on the page they are on", async () => {
    history.replaceState(null, "", "/list/");
    document.body.innerHTML =
      '<a id="next" href="?page=2">2</a><dialog data-next-dialog="layer:1">' +
      '<a id="host" href="/list/">back</a></dialog>';
    const pages = pagesOf();
    pages.open(document.querySelector("dialog")!, resolved("/w/"));
    expect(location.pathname).toBe("/w/");
    createPrefetch({ ...host(), pages }, { signal: listening.signal });
    fire(document.getElementById("host")!, "pointerover");
    await wait(40);
    expect(asked).toEqual([]);
    fire(document.getElementById("next")!, "pointerover", { clientX: 9 });
    await wait(40);
    expect(asked.map(({ href }) => href)).toEqual([at("/list/?page=2")]);
    history.replaceState(null, "", "/");
  });

  it("prefetches at once on a press or a touch, one request per URL", async () => {
    document.body.innerHTML = '<a id="l" href="/b/">B</a>';
    make();
    const link = document.getElementById("l")!;
    fire(link, "pointerdown");
    link.dispatchEvent(new Event("touchstart", { bubbles: true }));
    fire(document, "pointerdown");
    await wait(0);
    expect(hrefs()).toEqual(["/b/"]);
  });

  it("prefetches nothing for a hovered or pressed link whose href is malformed", async () => {
    document.body.innerHTML = '<a id="l" href="https://[::1">B</a>';
    make();
    const errors = vi.fn();
    window.addEventListener("error", errors, { signal: listening.signal });
    const link = document.getElementById("l")!;
    fire(link, "pointerover");
    fire(link, "pointerdown");
    await wait(40);
    expect(asked).toEqual([]);
    expect(errors).not.toHaveBeenCalled();
  });

  it("prefetches nothing for a link a morph broke under the pointer", async () => {
    document.body.innerHTML = '<a id="l" href="/b/">B</a>';
    make();
    const errors = vi.fn();
    window.addEventListener("error", errors, { signal: listening.signal });
    const link = document.getElementById("l")!;
    fire(link, "pointerover");
    link.setAttribute("href", "https://[::1");
    fire(link, "pointerout");
    await wait(40);
    expect(asked).toEqual([]);
    expect(errors).not.toHaveBeenCalled();
  });

  it("aborts the prefetch of a touched link once the browser takes the touch for a scroll", () => {
    document.body.innerHTML = '<p id="p">p</p><a id="l" href="/b/">B</a>';
    held();
    make();
    const link = document.getElementById("l")!;
    document
      .getElementById("p")!
      .dispatchEvent(new Event("touchstart", { bubbles: true }));
    link.dispatchEvent(
      new PointerEvent("pointerdown", { bubbles: true, pointerType: "touch" }),
    );
    link.dispatchEvent(new Event("touchstart", { bubbles: true }));
    expect(hrefs()).toEqual(["/b/"]);
    fire(document, "pointercancel");
    expect(asked[0]!.signal.aborted).toBe(true);
  });

  it("drops a waiting prefetch of a touched link once the touch scrolls", async () => {
    document.body.innerHTML = '<a id="l" href="/b/">B</a>';
    const answers = [held(), held(), held()];
    const prefetch = make();
    const done = ["/a/", "/c/", "/d/"].map((path) => prefetch.prefetch(at(path)));
    document
      .getElementById("l")!
      .dispatchEvent(new Event("touchstart", { bubbles: true }));
    fire(document, "pointercancel");
    fire(document, "pointercancel");
    for (const answer of answers) answer();
    await Promise.all(done);
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/c/", "/d/"]);
  });

  it("keeps the prefetch of a touched link a visit already took", async () => {
    document.body.innerHTML = '<a id="l" href="/b/">B</a>';
    const answer = held();
    const prefetch = make();
    document
      .getElementById("l")!
      .dispatchEvent(new Event("touchstart", { bubbles: true }));
    const joined = prefetch.take(at("/b/"));
    fire(document, "pointercancel");
    expect(asked[0]!.signal.aborted).toBe(false);
    const response = shell();
    answer(response);
    expect(await joined!.pending!.answer).toEqual({ raw: SHELL, response });
  });

  it.each([
    [
      "an opted-out ancestor",
      '<div data-next-prefetch="off"><a id="l" href="/b/">x</a></div>',
    ],
    ["a confirm", '<a id="l" href="/b/" data-next-confirm="Sure?">x</a>'],
    ["an action", '<a id="l" href="/b/" data-next-action="u">x</a>'],
    ["a download", '<a id="l" href="/b/" download>x</a>'],
    ["an external rel", '<a id="l" href="/b/" rel="external">x</a>'],
    ["a foreign target", '<a id="l" href="/b/" target="_blank">x</a>'],
    ["a link the router does not own", '<a id="l" href="/x/b/">x</a>'],
    ["another origin", '<a id="l" href="https://elsewhere.example/">x</a>'],
    ["an svg link", '<svg><a id="l" href="/b/"><text>x</text></a></svg>'],
    ["an anchor without href", '<a id="l">x</a>'],
  ])("leaves %s alone", async (_name, markup) => {
    document.body.innerHTML = markup;
    make();
    fire(document.getElementById("l")!, "pointerdown");
    await wait(0);
    expect(asked).toEqual([]);
  });

  it.each([
    ["a data saver", { saveData: true }, false, "intent"],
    ["a slow link", { effectiveType: "slow-2g" }, false, "intent"],
    ["a hidden page", {}, true, "intent"],
    ["prefetching off", {}, false, "off"],
  ])("holds back on %s", async (_name, connection, hidden, mode) => {
    Object.defineProperty(navigator, "connection", {
      value: connection,
      configurable: true,
    });
    vi.spyOn(document, "hidden", "get").mockReturnValue(hidden);
    settings = { prefetch: mode as NonNullable<Settings["prefetch"]> };
    document.body.innerHTML = '<a id="l" href="/b/">B</a>';
    make();
    fire(document.getElementById("l")!, "pointerdown");
    await wait(0);
    expect(asked).toEqual([]);
  });

  it("prefetches on a fast link with the default delay", async () => {
    Object.defineProperty(navigator, "connection", {
      value: { effectiveType: "4g" },
      configurable: true,
    });
    settings = {};
    document.body.innerHTML = '<a id="l" href="/b/">B</a>';
    make();
    fire(document.getElementById("l")!, "pointerover");
    await vi.waitFor(() => expect(hrefs()).toEqual(["/b/"]));
  });

  it("listens no more once its signal aborts", async () => {
    document.body.innerHTML = '<a id="l" href="/b/">B</a>';
    make();
    listening.abort();
    fire(document.getElementById("l")!, "pointerdown");
    await wait(0);
    expect(asked).toEqual([]);
  });
});

describe("the queue", () => {
  it("runs three prefetches at once and starts a waiting one as one ends", async () => {
    const answers = [held(), held(), held(), held()];
    const prefetch = make();
    const done = ["/a/", "/b/", "/c/", "/d/"].map((path) =>
      prefetch.prefetch(at(path)),
    );
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/"]);
    answers[0]!();
    await done[0];
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/", "/d/"]);
    for (const answer of answers.slice(1)) answer();
    await Promise.all(done);
    expect(prefetch.take(at("/d/"))).toBeDefined();
  });

  it("starts the latest intent first among those waiting", async () => {
    const answers = [held(), held(), held(), held(), held()];
    const prefetch = make();
    const done = ["/a/", "/b/", "/c/", "/d/", "/e/"].map((path) =>
      prefetch.prefetch(at(path)),
    );
    answers[0]!();
    await done[0];
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/", "/e/"]);
    answers[1]!();
    await done[1];
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/", "/e/", "/d/"]);
  });

  it("drops a waiting intent the pointer leaves before it starts", async () => {
    document.body.innerHTML = '<a id="l" href="/l/">L</a><p id="p">p</p>';
    const answers = [held(), held(), held()];
    const prefetch = make();
    const done = ["/a/", "/b/", "/c/"].map((path) => prefetch.prefetch(at(path)));
    const link = document.getElementById("l")!;
    fire(link, "pointerover");
    await wait(40);
    fire(link, "pointerout", { relatedTarget: document.getElementById("p") });
    for (const answer of answers) answer();
    await Promise.all(done);
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/"]);
  });

  it("moves a waiting prefetch ahead once an intent asks for it", async () => {
    const answers = [held(), held(), held(), held()];
    const prefetch = make();
    const done = ["/a/", "/b/", "/c/"].map((path) => prefetch.prefetch(at(path)));
    void prefetch.prefetch(at("/d/"));
    void prefetch.prefetch(at("/e/"));
    void prefetch.prefetch(at("/d/"));
    answers[0]!();
    await done[0];
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/", "/d/"]);
  });

  it("hands a visit nothing for a waiting URL and asks for it no more", async () => {
    const answers = [held(), held(), held()];
    const prefetch = make();
    const done = ["/a/", "/b/", "/c/"].map((path) => prefetch.prefetch(at(path)));
    const waiting = prefetch.prefetch(at("/d/"));
    expect(prefetch.take(at("/d/"))).toBeUndefined();
    await waiting;
    for (const answer of answers) answer();
    await Promise.all(done);
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/"]);
  });

  it("asks nothing for a URL in flight or freshly cached", async () => {
    const prefetch = make();
    const first = prefetch.prefetch(at("/a/"));
    await prefetch.prefetch(at("/a/#top"));
    await first;
    await prefetch.prefetch(at("/a/"));
    expect(hrefs()).toEqual(["/a/"]);
  });

  it("hands a visit the prefetch still in flight to adopt, never to the cache", async () => {
    let answer: (response: Response) => void = () => undefined;
    replies = [() => new Promise((done) => (answer = done))];
    const prefetch = make();
    const flying = prefetch.prefetch(at("/a/"));
    const joined = prefetch.take(at("/a/#part"))!;
    expect(joined).toMatchObject({ raw: undefined, response: undefined });
    expect(prefetch.take(at("/b/"))).toBeUndefined();
    const response = shell({ ...SHELL, assets: [{ url: "/a.css", load: "link" }] });
    answer(response);
    expect(await joined.pending!.answer).toEqual({
      raw: { ...SHELL, assets: [{ url: "/a.css", load: "link" }] },
      response,
    });
    await flying;
    expect(document.head.querySelector("link")!.rel).toBe("preload");
    expect(prefetch.take(at("/a/"))).toBeUndefined();
    expect(hrefs()).toEqual(["/a/"]);
  });

  it.each([
    ["an answer it cannot keep", () => new Response("down", { status: 500 })],
    ["an answer of another asset version", () => shell({ ...SHELL, version: "v0" })],
  ])("hands an adopting visit nothing for %s", async (_name, reply) => {
    let answer: (response: Response) => void = () => undefined;
    replies = [() => new Promise((done) => (answer = done))];
    vi.spyOn(kernel, "version").mockReturnValue("v1");
    const prefetch = make();
    const flying = prefetch.prefetch(at("/a/"));
    const joined = prefetch.take(at("/a/"))!;
    const response = reply();
    const cancel = vi.spyOn(response.body!, "cancel");
    answer(response);
    expect(await joined.pending!.answer).toBeUndefined();
    await flying;
    expect(cancel).toHaveBeenCalledTimes(1);
  });

  it("stops an adopted prefetch and lets go of an answer that still arrives", async () => {
    replies = [() => Promise.resolve(shell())];
    const prefetch = make();
    const flying = prefetch.prefetch(at("/a/"));
    const joined = prefetch.take(at("/a/"))!;
    const kept = await joined.pending!.answer;
    const cancel = vi.spyOn(kept!.response.body!, "cancel");
    joined.pending!.stop();
    await flying;
    await wait(0);
    expect(asked[0]!.signal.aborted).toBe(true);
    expect(cancel).toHaveBeenCalledTimes(1);
  });

  it("frees the slot of a prefetch that outlives the request deadline", async () => {
    vi.useFakeTimers();
    const answers = [held(), held(), held()];
    const prefetch = make();
    const done = ["/a/", "/b/", "/c/"].map((path) => prefetch.prefetch(at(path)));
    const waiting = prefetch.prefetch(at("/d/"));
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/"]);
    await vi.advanceTimersByTimeAsync(30_000);
    await Promise.all(done);
    expect(asked.slice(0, 3).map(({ signal }) => signal.reason)).toEqual([
      expect.objectContaining({ name: "TimeoutError" }),
      expect.objectContaining({ name: "TimeoutError" }),
      expect.objectContaining({ name: "TimeoutError" }),
    ]);
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/", "/d/"]);
    answers.forEach((answer) => answer());
    await waiting;
  });

  it("keeps nothing of an answer whose body a drop interrupted", async () => {
    let body!: ReadableStreamDefaultController<Uint8Array>;
    const stream = new ReadableStream<Uint8Array>({ start: (made) => (body = made) });
    replies = [new Response(stream, { headers: { "content-type": CONTENT_TYPE } })];
    const prefetch = make();
    const flying = prefetch.prefetch(at("/a/"));
    await wait(0);
    prefetch.drop();
    body.enqueue(new TextEncoder().encode(JSON.stringify(SHELL)));
    body.close();
    await flying;
    expect(prefetch.take(at("/a/"))).toBeUndefined();
  });

  it("aborts the prefetch in flight on a drop and keeps nothing it answers", async () => {
    let answer: (response: Response) => void = () => undefined;
    replies = [() => new Promise((done) => (answer = done))];
    const prefetch = make();
    const flying = prefetch.prefetch(at("/a/"));
    const joined = prefetch.take(at("/a/"))!;
    prefetch.drop();
    expect(asked[0]!.signal.aborted).toBe(true);
    answer(shell());
    await flying;
    expect(await joined.pending!.answer).toBeUndefined();
    expect(prefetch.take(at("/a/"))).toBeUndefined();
  });

  it("settles a prefetch the network refused", async () => {
    replies = [() => Promise.reject(new TypeError("offline"))];
    const prefetch = make();
    await prefetch.prefetch(at("/a/"));
    await prefetch.prefetch(at("/a/"));
    expect(hrefs()).toEqual(["/a/", "/a/"]);
  });
});

describe("back-off and refusals", () => {
  it("holds back while the overload breaker of the wire is open", async () => {
    vi.useFakeTimers({ toFake: ["Date", "performance"], now: 1_000_000 });
    vi.spyOn(Math, "random").mockReturnValue(0);
    replies = [
      new Response(null, { status: 429, headers: { "Retry-After": "5" } }),
      new Response(null, { status: 503 }),
      new Response(null, { status: 500 }),
      shell(),
    ];
    const prefetch = make();
    const step = async (path: string, advance = 0): Promise<void> => {
      vi.advanceTimersByTime(advance);
      await prefetch.prefetch(at(path));
    };
    await step("/a/");
    await step("/b/", 5_499);
    await step("/b/", 2);
    await step("/c/", 999);
    await step("/c/", 2);
    await step("/d/");
    await step("/e/");
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/", "/d/", "/e/"]);
  });

  it("asks no more for a page that refuses prefetches", async () => {
    replies = [new Response(null, { status: 204 })];
    const prefetch = make();
    await prefetch.prefetch(at("/a/"));
    await prefetch.prefetch(at("/a/"));
    await prefetch.prefetch(at("/b/"));
    expect(hrefs()).toEqual(["/a/", "/b/"]);
    expect(prefetch.take(at("/a/"))).toBeUndefined();
  });
});

describe("the refusals a page remembers", () => {
  it("forgets the oldest refusal past two hundred and asks for it again", async () => {
    const prefetch = make();
    for (let page = 0; page <= 200; page += 1) {
      replies = [new Response(null, { status: 204 })];
      await prefetch.prefetch(at(`/p${page}/`));
    }
    await prefetch.prefetch(at("/p1/"));
    await prefetch.prefetch(at("/p0/"));
    expect(hrefs().slice(201)).toEqual(["/p0/"]);
  });
});

describe("the cache", () => {
  it("hands a fresh answer to one visit only", async () => {
    const prefetch = make();
    const response = shell();
    replies = [response];
    await prefetch.prefetch(at("/a/"));
    expect(prefetch.take(at("/a/#part"))).toEqual({ raw: SHELL, response });
    expect(prefetch.take(at("/a/"))).toBeUndefined();
  });

  it("keeps no more answers than allowed and none past their lifetime", async () => {
    vi.useFakeTimers({ toFake: ["Date", "performance"], now: 1_000_000 });
    settings = { prefetch_entries: 2, prefetch_shell_ttl: 1 };
    const prefetch = make();
    for (const path of ["/a/", "/b/", "/c/"]) await prefetch.prefetch(at(path));
    expect(prefetch.take(at("/a/"))).toBeUndefined();
    expect(prefetch.take(at("/b/"))).toBeDefined();
    vi.advanceTimersByTime(1_000);
    expect(prefetch.take(at("/c/"))).toBeUndefined();
  });

  it.each([
    ["the configured ones", { prefetch_ttl: 1, prefetch_shell_ttl: 3 }, 1_000, 3_000],
    ["thirty seconds and five minutes by default", {}, 30_000, 300_000],
  ])(
    "keeps a complete page and a shell for their lifetimes, %s",
    async (_name, config, page, life) => {
      vi.useFakeTimers({ toFake: ["Date", "performance"], now: 1_000_000 });
      settings = config;
      const whole = { ...SHELL, complete: true };
      replies = [shell(), shell(), shell(whole), shell(whole)];
      const prefetch = make();
      for (const path of ["/s/", "/t/", "/c/", "/d/"])
        await prefetch.prefetch(at(path));
      vi.advanceTimersByTime(page - 1);
      expect(prefetch.take(at("/c/"))).toBeDefined();
      vi.advanceTimersByTime(1);
      expect(prefetch.take(at("/d/"))).toBeUndefined();
      vi.advanceTimersByTime(life - page - 1);
      expect(prefetch.take(at("/s/"))).toBeDefined();
      vi.advanceTimersByTime(1);
      expect(prefetch.take(at("/t/"))).toBeUndefined();
    },
  );

  it("evicts the least recently stored answer when one is stored again", async () => {
    vi.useFakeTimers({ toFake: ["Date", "performance"], now: 1_000_000 });
    settings = { prefetch_entries: 2, prefetch_shell_ttl: 1 };
    const prefetch = make();
    await prefetch.prefetch(at("/a/"));
    vi.advanceTimersByTime(600);
    await prefetch.prefetch(at("/b/"));
    vi.advanceTimersByTime(400);
    await prefetch.prefetch(at("/a/"));
    await prefetch.prefetch(at("/c/"));
    expect(hrefs()).toEqual(["/a/", "/b/", "/a/", "/c/"]);
    expect(prefetch.take(at("/b/"))).toBeUndefined();
    expect(prefetch.take(at("/a/"))).toBeDefined();
  });

  it("forgets an answer prefetched under another layout chain", async () => {
    const prefetch = make();
    await prefetch.prefetch(at("/a/"));
    chain = [["L9", "D9", "S9"]];
    expect(prefetch.take(at("/a/"))).toBeUndefined();
  });

  it("drops an answer of an asset version the page no longer runs", async () => {
    const prefetch = make();
    await prefetch.prefetch(at("/a/"));
    await prefetch.prefetch(at("/b/"));
    const version = vi.spyOn(kernel, "version");
    version.mockReturnValue("v2");
    expect(prefetch.take(at("/a/"))).toBeUndefined();
    version.mockReturnValue("v1");
    expect(prefetch.take(at("/b/"))).toBeDefined();
  });

  it.each([
    ["a failed answer", () => shell(SHELL, { status: 404 })],
    [
      "a redirected answer",
      () => {
        const response = shell();
        Object.defineProperty(response, "redirected", { value: true });
        return response;
      },
    ],
    [
      "a document",
      () => new Response("<p></p>", { headers: { "content-type": "text/html" } }),
    ],
    ["an answer without layouts", () => shell({ version: "v1", ops: [] })],
    ["a body that is no record", () => shell([1])],
  ])("keeps no %s", async (_name, reply) => {
    replies = [reply()];
    const prefetch = make();
    await prefetch.prefetch(at("/a/"));
    expect(prefetch.take(at("/a/"))).toBeUndefined();
  });

  it("flushes the router on a clearing answer and drops its own on demand", async () => {
    replies = [shell(SHELL, { headers: { "X-Next-Router": "clear" } })];
    const prefetch = make();
    await prefetch.prefetch(at("/a/"));
    expect(cleared).toHaveBeenCalledTimes(1);
    await prefetch.prefetch(at("/b/"));
    prefetch.drop();
    expect(prefetch.take(at("/a/"))).toBeUndefined();
    expect(prefetch.take(at("/b/"))).toBeUndefined();
  });

  it("drops every answer on a page restored from the cache", async () => {
    const prefetch = make();
    await prefetch.prefetch(at("/a/"));
    await prefetch.prefetch(at("/b/"));
    window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: false }));
    expect(prefetch.take(at("/a/"))).toBeDefined();
    window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
    expect(prefetch.take(at("/b/"))).toBeUndefined();
  });

  it("asks nothing for a URL the router does not own", async () => {
    const prefetch = make();
    await prefetch.prefetch(at("/x/a/"));
    await prefetch.prefetch("https://elsewhere.example/a/");
    expect(asked).toEqual([]);
  });

  it("decodes an answer through the parse hook of a custom backend", async () => {
    const type = "application/x-custom";
    settings = { type };
    surface.parseHook(type, (_response, body) => JSON.parse(body.slice(1)) as unknown);
    replies = [
      new Response(`!${JSON.stringify(SHELL)}`, { headers: { "content-type": type } }),
    ];
    const prefetch = make();
    await prefetch.prefetch(at("/a/"));
    expect(prefetch.take(at("/a/"))!.raw).toEqual(SHELL);
  });
});

describe("viewport", () => {
  function observer(): IntersectionAdapter & {
    watched: Element[];
    stopped: Element[];
    show(el: Element, visible?: boolean): void;
  } {
    const views = new Map<Element, (visible: boolean) => void>();
    const watched: Element[] = [];
    const stopped: Element[] = [];
    return {
      watched,
      stopped,
      observe(el, onView) {
        watched.push(el);
        views.set(el, onView);
        return () => stopped.push(el);
      },
      show(el, visible = true) {
        views.get(el)?.(visible);
      },
    };
  }

  const byId = (id: string): Element => document.getElementById(id)!;

  it("watches every owned link under the viewport mode but a region that opts out", () => {
    settings = { prefetch: "viewport" };
    document.body.innerHTML =
      '<a id="a" href="/a/">a</a><a id="x" href="/x/a/">x</a>' +
      '<div data-next-prefetch="intent"><a id="i" href="/i/">i</a></div>' +
      '<div data-next-prefetch="off"><a id="o" href="/o/">o</a></div>' +
      '<a id="n">n</a>';
    const seen = observer();
    make(seen);
    expect(seen.watched).toEqual([byId("a")]);
  });

  it("watches the links after one whose href is malformed", () => {
    settings = { prefetch: "viewport" };
    document.body.innerHTML =
      '<a id="m" href="https://[::1">m</a><a id="a" href="/a/">a</a>';
    const seen = observer();
    make(seen);
    expect(seen.watched).toEqual([byId("a")]);
  });

  it("watches a layer link under the viewport mode only where it opts in", () => {
    settings = { prefetch: "viewport" };
    document.body.innerHTML =
      '<a id="a" href="/a/">a</a><a id="m" href="/m/" data-next-layer="sheet">m</a>' +
      '<a id="v" href="/v/" data-next-layer="sheet" data-next-prefetch="viewport">v</a>' +
      '<div data-next-prefetch="viewport">' +
      '<a id="w" href="/w/" data-next-layer="sheet">w</a></div>';
    const seen = observer();
    make(seen);
    expect(seen.watched).toEqual([byId("a"), byId("v"), byId("w")]);
  });

  it("keeps a link in view prefetching after a touch on it scrolls", () => {
    settings = { prefetch: "viewport" };
    document.body.innerHTML = '<a id="v" href="/v/">v</a>';
    held();
    const seen = observer();
    make(seen);
    seen.show(byId("v"));
    byId("v").dispatchEvent(new Event("touchstart", { bubbles: true }));
    fire(document, "pointercancel");
    expect(hrefs()).toEqual(["/v/"]);
    expect(asked[0]!.signal.aborted).toBe(false);
  });

  it("asks the router about no link a region keeps out of the viewport mode", () => {
    settings = { prefetch: "viewport" };
    document.body.innerHTML =
      '<a id="a" href="/a/">a</a>' +
      '<div data-next-prefetch="intent"><a href="/i/">i</a><a href="/j/">j</a></div>';
    const seams = host();
    const owned = vi.spyOn(seams, "owned");
    createPrefetch(seams, { signal: listening.signal }, observer());
    expect(owned.mock.calls.map(([url]) => url.pathname)).toEqual(["/a/"]);
  });

  it("watches a region that opts in under the intent mode and nothing else", () => {
    document.body.innerHTML =
      '<div data-next-prefetch="viewport"><a id="v" href="/v/">v</a></div>' +
      '<a id="w" href="/w/" data-next-prefetch="viewport">w</a><a id="o" href="/o/">o</a>';
    const seen = observer();
    make(seen);
    expect(seen.watched).toEqual([byId("v"), byId("w")]);
  });

  it("watches nothing while prefetching is off", () => {
    settings = { prefetch: "off" };
    document.body.innerHTML =
      '<div data-next-prefetch="viewport"><a id="v" href="/v/">v</a></div>';
    const seen = observer();
    make(seen);
    expect(seen.watched).toEqual([]);
  });

  it("prefetches a link in view once and stops watching it once answered", async () => {
    settings = { prefetch: "viewport" };
    document.body.innerHTML = '<a id="v" href="/v/">v</a><a id="t" href="/v/">t</a>';
    const seen = observer();
    const prefetch = make(seen);
    seen.show(byId("v"), false);
    seen.show(byId("v"));
    await wait(0);
    expect(hrefs()).toEqual(["/v/"]);
    expect(seen.stopped).toEqual([byId("v")]);
    seen.show(byId("t"));
    expect(seen.stopped).toEqual([byId("v"), byId("t")]);
    expect(prefetch.take(at("/v/"))).toBeDefined();
    expect(hrefs()).toEqual(["/v/"]);
  });

  it("runs two viewport prefetches at once and keeps the third slot for intent", async () => {
    settings = { prefetch: "viewport", prefetch_delay: 0.02 };
    document.body.innerHTML =
      '<a id="a" href="/a/">a</a><a id="b" href="/b/">b</a><a id="c" href="/c/">c</a>' +
      '<div data-next-prefetch="intent"><a id="i" href="/i/">i</a></div>';
    const answers = [held(), held(), held(), held()];
    const seen = observer();
    make(seen);
    for (const id of ["a", "b", "c"]) seen.show(byId(id));
    expect(hrefs()).toEqual(["/a/", "/b/"]);
    fire(byId("i"), "pointerdown");
    expect(hrefs()).toEqual(["/a/", "/b/", "/i/"]);
    answers[0]!();
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/", "/i/"]);
    answers[2]!();
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/", "/i/", "/c/"]);
  });

  it("drops a waiting link that leaves the view or the document", async () => {
    settings = { prefetch: "viewport" };
    document.body.innerHTML =
      '<a id="a" href="/a/">a</a><a id="b" href="/b/">b</a>' +
      '<a id="c" href="/c/">c</a><a id="d" href="/d/">d</a>';
    const answers = [held(), held()];
    const seen = observer();
    make(seen);
    const [a, b, c, d] = ["a", "b", "c", "d"].map(byId);
    for (const el of [a!, b!, c!, d!]) seen.show(el);
    seen.show(c!, false);
    d!.remove();
    answers[0]!();
    answers[1]!();
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/"]);
    expect(seen.stopped).toEqual([a, b, d]);
  });

  it("watches a link on after its prefetch is aborted", async () => {
    settings = { prefetch: "viewport" };
    document.body.innerHTML = '<a id="v" href="/v/">v</a>';
    held();
    const seen = observer();
    const prefetch = make(seen);
    seen.show(byId("v"));
    prefetch.drop();
    await wait(0);
    expect(seen.stopped).toEqual([]);
    seen.show(byId("v"), false);
    seen.show(byId("v"));
    await wait(0);
    expect(hrefs()).toEqual(["/v/", "/v/"]);
    expect(seen.stopped).toEqual([byId("v")]);
  });

  it("keeps the queue of the links in view over a mutation that stays", async () => {
    settings = { prefetch: "viewport", prefetch_delay: 0.02 };
    document.body.innerHTML = ["a", "b", "c", "d"]
      .map((id) => `<a id="${id}" href="/${id}/">${id}</a>`)
      .join("");
    held();
    held();
    const seen = observer();
    const prefetch = make(seen);
    for (const id of ["a", "b", "c", "d"]) seen.show(byId(id));
    const wished = prefetch.prefetch(at("/e/"));
    const queued = prefetch.prefetch(at("/f/"));
    expect(hrefs()).toEqual(["/a/", "/b/", "/e/"]);
    epoch = NaN;
    prefetch.drop();
    await Promise.all([wished, queued]);
    expect(asked.map((call) => call.signal.aborted)).toEqual([true, true, true]);
    await wait(0);
    expect(asked).toHaveLength(3);
    epoch = 1;
    prefetch.drop(true);
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/", "/e/", "/c/", "/d/"]);
    expect(prefetch.take(at("/c/"))).toBeDefined();
  });

  it("asks for no more links in view than the cache holds", async () => {
    settings = { prefetch: "viewport", prefetch_entries: 2 };
    document.body.innerHTML =
      '<a id="a" href="/a/">a</a><a id="b" href="/b/">b</a><a id="c" href="/c/">c</a>';
    const seen = observer();
    make(seen);
    for (const id of ["a", "b", "c"]) seen.show(byId(id));
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/"]);
  });

  it("makes room for links in view once the answers they wait behind expire", async () => {
    vi.useFakeTimers({ toFake: ["Date", "performance"], now: 1_000_000 });
    settings = { prefetch: "viewport", prefetch_entries: 1, prefetch_ttl: 1 };
    document.body.innerHTML = '<a id="a" href="/a/">a</a><a id="b" href="/b/">b</a>';
    const seen = observer();
    make(seen);
    seen.show(byId("a"));
    await wait(0);
    seen.show(byId("b"));
    await wait(0);
    expect(hrefs()).toEqual(["/a/"]);
    vi.advanceTimersByTime(1_000);
    seen.show(byId("b"), false);
    seen.show(byId("b"));
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/"]);
  });

  it("turns a hovered link in view back into a viewport prefetch once left", async () => {
    settings = { prefetch: "viewport", prefetch_delay: 0.01 };
    document.body.innerHTML =
      '<a id="a" href="/a/">a</a><a id="b" href="/b/">b</a>' +
      '<a id="c" href="/c/">c</a><p id="p">p</p>';
    const answers = [held(), held(), held(), held()];
    const seen = observer();
    const prefetch = make(seen);
    for (const id of ["a", "b"]) seen.show(byId(id));
    void prefetch.prefetch(at("/q/"));
    seen.show(byId("c"));
    fire(byId("c"), "pointerover");
    await wait(30);
    fire(byId("c"), "pointerout", { relatedTarget: byId("p") });
    answers[2]!();
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/", "/q/"]);
    answers[0]!();
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/", "/q/", "/c/"]);
  });

  it("keeps a link in view queued when an intent queued it first", async () => {
    settings = { prefetch: "viewport", prefetch_delay: 0.01 };
    document.body.innerHTML = '<a id="c" href="/c/">c</a><p id="p">p</p>';
    const answers = [held(), held(), held(), held()];
    const seen = observer();
    const prefetch = make(seen);
    for (const path of ["/q/", "/r/", "/s/"]) void prefetch.prefetch(at(path));
    fire(byId("c"), "pointerover");
    await wait(30);
    seen.show(byId("c"));
    fire(byId("c"), "pointerout", { relatedTarget: byId("p") });
    answers[0]!();
    answers[1]!();
    await wait(0);
    expect(hrefs()).toEqual(["/q/", "/r/", "/s/", "/c/"]);
  });

  it("lets the oldest shell past the prefetch lifetime give way to a link in view", async () => {
    vi.useFakeTimers({ toFake: ["Date", "performance"], now: 1_000_000 });
    settings = { prefetch: "viewport", prefetch_entries: 2, prefetch_ttl: 1 };
    document.body.innerHTML =
      '<a id="a" href="/a/">a</a><a id="b" href="/b/">b</a>' +
      '<a id="c" href="/c/">c</a><a id="d" href="/d/">d</a><a id="e" href="/e/">e</a>';
    const seen = observer();
    const prefetch = make(seen);
    for (const id of ["a", "b"]) {
      seen.show(byId(id));
      await wait(0);
    }
    seen.show(byId("c"));
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/"]);
    vi.advanceTimersByTime(1_000);
    fire(byId("a"), "pointerover");
    seen.show(byId("c"), false);
    seen.show(byId("c"));
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/"]);
    seen.show(byId("d"));
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/", "/c/"]);
    expect(prefetch.take(at("/b/"))).toBeUndefined();
    expect(prefetch.take(at("/a/"))).toBeDefined();
  });

  it("holds back links in view on a hidden page", async () => {
    settings = { prefetch: "viewport" };
    vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    document.body.innerHTML = '<a id="v" href="/v/">v</a>';
    const seen = observer();
    make(seen);
    seen.show(byId("v"));
    await wait(0);
    expect(asked).toEqual([]);
  });

  it("drops the waiting links once the server asks for a pause", async () => {
    settings = { prefetch: "viewport" };
    document.body.innerHTML =
      '<a id="a" href="/a/">a</a><a id="b" href="/b/">b</a><a id="c" href="/c/">c</a>';
    const answers = [held(), held()];
    const seen = observer();
    make(seen);
    for (const id of ["a", "b", "c"]) seen.show(byId(id));
    answers[0]!(new Response(null, { status: 429, headers: { "Retry-After": "5" } }));
    answers[1]!();
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/b/"]);
  });

  it("watches the links a later apply inserts", () => {
    settings = { prefetch: "viewport" };
    document.body.innerHTML = '<a id="a" href="/a/">a</a><section id="s"></section>';
    const seen = observer();
    make(seen);
    byId("s").innerHTML = '<a id="b" href="/b/">b</a>';
    for (const run of applied) {
      run({ nodes: [byId("s"), byId("a")] } as unknown as Applied);
      run({} as Applied);
    }
    expect(seen.watched).toEqual([byId("a"), byId("b")]);
  });
});

describe("stylesheets of a prefetched page", () => {
  const sheets = (): string[] =>
    [...document.head.querySelectorAll("link")].map(
      (el) => `${el.rel} ${el.getAttribute("href")} ${el.nonce}`,
    );

  afterEach(() => {
    document.head.innerHTML = "";
  });

  it("preloads each stylesheet the page lists that this one lacks", async () => {
    document.head.innerHTML = '<link rel="stylesheet" href="/site.css">';
    replies = [
      shell({
        ...SHELL,
        assets: [
          { kind: "css", url: "/site.css", load: "link" },
          { kind: "css", url: "/b.css", load: "link" },
          { kind: "css", url: "/b.css", load: "link" },
          { kind: "x", url: "/c.css", load: "link" },
          { kind: "css", url: "", inline: "p{}" },
          { kind: "css", url: "/d.css", inline: "p{}" },
          { kind: "js", url: "/b.js", load: "script" },
          "junk",
        ],
      }),
    ];
    const prefetch = createPrefetch(
      { ...host(), nonce: "n1" },
      { signal: listening.signal },
    );
    await prefetch.prefetch(at("/b/"));
    expect(sheets()).toEqual([
      "stylesheet /site.css ",
      "preload /b.css n1",
      "preload /c.css n1",
    ]);
  });

  it("preloads no twin of a sheet the page holds under another spelling", async () => {
    document.head.innerHTML = '<link rel="stylesheet" href="/site.css#v1">';
    replies = [
      shell({
        ...SHELL,
        assets: [
          { kind: "css", url: "/site.css", load: "link" },
          { kind: "css", url: "/b.css#one", load: "link" },
          { kind: "css", url: "/b.css#two", load: "link" },
        ],
      }),
    ];
    const prefetch = createPrefetch(host(), { signal: listening.signal });
    await prefetch.prefetch(at("/b/"));
    expect(sheets()).toEqual(["stylesheet /site.css#v1 ", "preload /b.css#one "]);
  });

  it("prefetches the stylesheets of a page asked for by the viewport alone", async () => {
    settings = { prefetch: "viewport" };
    document.body.innerHTML = '<a id="v" href="/v/">v</a>';
    replies = [
      shell({ ...SHELL, assets: [{ kind: "css", url: "/v.css", load: "link" }] }),
    ];
    let show: (visible: boolean) => void = () => undefined;
    make({
      observe: (_el, onView) => {
        show = onView;
        return () => undefined;
      },
    });
    show(true);
    await wait(0);
    expect(sheets()).toEqual(["prefetch /v.css "]);
  });

  it("preloads nothing for a page without assets", async () => {
    const prefetch = make();
    await prefetch.prefetch(at("/b/"));
    expect(sheets()).toEqual([]);
  });
});

describe("the press", () => {
  const FULL = { "X-Next-Prefetch": "full" };
  const SHALLOW = { "X-Next-Prefetch": "1" };
  const PLAIN = '<a id="l" href="/b/">B</a>';

  afterEach(() => {
    document.head.innerHTML = "";
  });

  function press(el: Element, init: PointerEventInit = {}): void {
    el.dispatchEvent(
      new PointerEvent("pointerdown", { bubbles: true, pointerType: "mouse", ...init }),
    );
  }

  function link(markup = '<a id="l" href="/b/"><span id="s">B</span></a>'): Element {
    document.body.innerHTML = `${markup}<p id="p">p</p>`;
    return document.getElementById("l")!;
  }

  function stalled(): void {
    replies.push(
      (signal) =>
        new Promise<Response>((_done, fail) =>
          signal.addEventListener("abort", () => fail(signal.reason as Error)),
        ),
    );
  }

  function point(id: string): Mock<(x: number, y: number) => Element | null> {
    const found = vi.fn<(x: number, y: number) => Element | null>(() =>
      document.getElementById(id),
    );
    Object.defineProperty(document, "elementFromPoint", {
      value: found,
      configurable: true,
    });
    return found;
  }

  const extras = (): unknown[] => asked.map((call) => call.extra);
  const aborted = (): boolean[] => asked.map((call) => call.signal.aborted);
  const taken = (prefetch: Prefetch, path: string): Prefetched =>
    prefetch.take(at(path))!;

  it("sends one full request at a mouse press and no shell prefetch for the link", async () => {
    const el = link();
    make();
    fire(el, "pointerover");
    press(el);
    press(el);
    el.dispatchEvent(new Event("touchstart", { bubbles: true }));
    el.dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
    await wait(40);
    expect(asked).toEqual([
      { href: at("/b/"), signal: expect.any(AbortSignal), extra: FULL },
    ]);
  });

  it.each([
    ["the default mode", {}, PLAIN, "mouse", FULL],
    ["the default mode", {}, PLAIN, "touch", SHALLOW],
    ["the default mode", {}, PLAIN, "pen", SHALLOW],
    ["the mouse mode", { press: "mouse" }, PLAIN, "mouse", FULL],
    ["the mouse mode", { press: "mouse" }, PLAIN, "touch", SHALLOW],
    ["the all mode", { press: "all" }, PLAIN, "touch", FULL],
    ["the all mode", { press: "all" }, PLAIN, "pen", FULL],
    ["the off mode", { press: "off" }, PLAIN, "mouse", SHALLOW],
    [
      "a link that turns it off",
      { press: "all" },
      '<a id="l" href="/b/" data-next-press="off">B</a>',
      "mouse",
      SHALLOW,
    ],
    [
      "a link that turns it on",
      { press: "off" },
      '<a id="l" href="/b/" data-next-press="mouse">B</a>',
      "mouse",
      FULL,
    ],
    [
      "an ancestor that turns it on for every pointer",
      { press: "off" },
      '<nav data-next-press="all"><a id="l" href="/b/">B</a></nav>',
      "touch",
      FULL,
    ],
    [
      "an ancestor that turns it off",
      {},
      '<nav data-next-press="off"><a id="l" href="/b/">B</a></nav>',
      "mouse",
      SHALLOW,
    ],
    [
      "a link that overrides its ancestor",
      {},
      '<nav data-next-press="off"><a id="l" href="/b/" data-next-press="all">B</a></nav>',
      "touch",
      FULL,
    ],
  ])(
    "under %s answers a %s press with %o",
    async (_name, mode, markup, type, extra) => {
      settings = { prefetch: "intent", ...(mode as Pick<Settings, "press">) };
      const el = link(markup);
      make();
      press(el, { pointerType: type });
      await wait(0);
      expect(extras()).toEqual([extra]);
    },
  );

  it.each([
    ["a modifier key", (el: Element) => press(el, { ctrlKey: true })],
    ["a button other than the main one", (el: Element) => press(el, { button: 1 })],
    [
      "a touchstart",
      (el: Element) => el.dispatchEvent(new Event("touchstart", { bubbles: true })),
    ],
    [
      "a path the router fetches as a plain document",
      (el: Element) => {
        plains = ["/b/"];
        press(el);
      },
    ],
  ])("keeps a shell prefetch for %s", async (_name, act) => {
    settings = { prefetch: "intent", press: "all" };
    const el = link();
    make();
    act(el);
    await wait(0);
    expect(extras()).toEqual([SHALLOW]);
  });

  it.each([
    ["a data saver", { saveData: true }, false, "intent"],
    ["a hidden page", {}, true, "intent"],
    ["prefetching off", {}, false, "off"],
  ])("sends nothing at a press on %s", async (_name, connection, hidden, mode) => {
    Object.defineProperty(navigator, "connection", {
      value: connection,
      configurable: true,
    });
    vi.spyOn(document, "hidden", "get").mockReturnValue(hidden);
    settings = { prefetch: mode as NonNullable<Settings["prefetch"]>, press: "all" };
    const el = link();
    make();
    press(el);
    await wait(0);
    expect(asked).toEqual([]);
  });

  it.each([
    ["a fresh complete answer is cached", () => shell({ ...SHELL, complete: true })],
    ["the page refused prefetches", () => new Response(null, { status: 204 })],
    ["prefetches are paused", () => new Response(null, { status: 429 })],
  ])("sends nothing at a press while %s", async (_name, reply) => {
    replies = [reply()];
    const el = link();
    const prefetch = make();
    await prefetch.prefetch(at("/b/"));
    press(el);
    await wait(0);
    expect(extras()).toEqual([SHALLOW]);
  });

  it("takes a waiting shell prefetch of the link off the queue at the press", async () => {
    const answers = [held(), held(), held()];
    const el = link();
    const prefetch = make();
    const done = ["/a/", "/c/", "/d/"].map((path) => prefetch.prefetch(at(path)));
    const waiting = prefetch.prefetch(at("/b/"));
    press(el);
    await waiting;
    for (const answer of answers) answer();
    await Promise.all(done);
    await wait(0);
    expect(hrefs()).toEqual(["/a/", "/c/", "/d/", "/b/"]);
    expect(extras().at(-1)).toEqual(FULL);
  });

  it("leaves a shell prefetch of the link in flight and hands a visit both", async () => {
    const answer = held();
    const reply = shell();
    replies.push(reply);
    const el = link();
    const prefetch = make();
    const flying = prefetch.prefetch(at("/b/"));
    press(el);
    expect(extras()).toEqual([SHALLOW, FULL]);
    const found = prefetch.take(at("/b/"))!;
    fire(document, "pointercancel");
    const response = shell();
    answer(response);
    expect(await found.pending!.answer).toEqual({ raw: SHELL, response });
    expect(await found.flight?.answer).toBe(reply);
    expect(aborted()).toEqual([false, false]);
    await flying;
  });

  it.each([
    ["a cancelled pointer", () => fire(document, "pointercancel")],
    ["a drag", () => fire(document, "dragstart")],
    ["a context menu", () => fire(document, "contextmenu")],
    [
      "a navigation that starts",
      () => document.dispatchEvent(new CustomEvent("router:start")),
    ],
    [
      "a release outside the link",
      () => {
        point("p");
        fire(document.getElementById("p")!, "pointerup");
      },
    ],
  ])("aborts the pressed request on %s", (_name, end) => {
    stalled();
    const el = link();
    const prefetch = make();
    press(el);
    end();
    expect(aborted()).toEqual([true]);
    expect(prefetch.take(at("/b/"))).toBeUndefined();
  });

  it("keeps the pressed request when the pointer comes up on the link", () => {
    stalled();
    const el = link();
    const prefetch = make();
    const found = point("s");
    fire(el, "pointerup");
    expect(found).not.toHaveBeenCalled();
    press(el);
    fire(document.getElementById("s")!, "pointerup", { clientX: 3, clientY: 4 });
    expect(found).toHaveBeenCalledWith(3, 4);
    expect(aborted()).toEqual([false]);
    expect(taken(prefetch, "/b/").flight?.answer).toBeInstanceOf(Promise);
  });

  it("aborts the pressed request once the press outlasts its window", () => {
    vi.useFakeTimers();
    stalled();
    const el = link();
    make();
    press(el);
    vi.advanceTimersByTime(999);
    expect(aborted()).toEqual([false]);
    vi.advanceTimersByTime(1);
    expect(aborted()).toEqual([true]);
  });

  it("keeps a flight a visit claimed past the window", () => {
    vi.useFakeTimers();
    stalled();
    const el = link();
    const prefetch = make();
    press(el);
    expect(taken(prefetch, "/b/").flight?.answer).toBeInstanceOf(Promise);
    vi.advanceTimersByTime(1000);
    fire(document, "pointercancel");
    expect(aborted()).toEqual([false]);
  });

  it("aborts the press on one link once another is pressed", () => {
    stalled();
    stalled();
    document.body.innerHTML = '<a id="a" href="/a/">A</a><a id="b" href="/b/">B</a>';
    make();
    press(document.getElementById("a")!);
    press(document.getElementById("b")!);
    expect(hrefs()).toEqual(["/a/", "/b/"]);
    expect(aborted()).toEqual([true, false]);
  });

  it("keeps the envelope a released press already received for the next visit", async () => {
    const raw = {
      ...SHELL,
      complete: true,
      assets: [{ kind: "css", url: "/b.css", load: "link" }],
    };
    const response = shell(raw);
    replies = [response];
    const el = link();
    const prefetch = make();
    press(el);
    await wait(0);
    fire(document, "pointercancel");
    await wait(0);
    expect(aborted()).toEqual([false]);
    expect(prefetch.take(at("/b/"))).toEqual({ raw, response });
    expect(document.head.querySelector("link")?.rel).toBe("preload");
  });

  it.each([
    [
      "a stream",
      () =>
        new Response("event: end\ndata: 1\n\n", {
          headers: { "content-type": "text/event-stream" },
        }),
    ],
    [
      "a redirected answer",
      () => {
        const response = shell();
        Object.defineProperty(response, "redirected", { value: true });
        return response;
      },
    ],
    ["an answer without layouts", () => shell({ version: "v1", ops: [] })],
    [
      "a body that does not parse",
      () => new Response("{", { headers: { "content-type": CONTENT_TYPE } }),
    ],
    ["a refusal", () => shell(SHELL, { status: 404 })],
  ])("aborts %s a released press received and keeps nothing", async (_name, reply) => {
    replies = [reply()];
    const el = link();
    const prefetch = make();
    press(el);
    await wait(0);
    fire(document, "pointercancel");
    await wait(0);
    expect(aborted()).toEqual([true]);
    expect(prefetch.take(at("/b/"))).toBeUndefined();
  });

  it("keeps the envelope a press received once the press outlasts its window", async () => {
    vi.useFakeTimers();
    const response = shell();
    replies = [response];
    const el = link();
    const prefetch = make();
    press(el);
    await vi.advanceTimersByTimeAsync(999);
    expect(aborted()).toEqual([false]);
    await vi.advanceTimersByTimeAsync(1);
    expect(aborted()).toEqual([false]);
    expect(prefetch.take(at("/b/"))).toEqual({ raw: SHELL, response });
  });

  it("hands a visit the refusal a press received rather than asking a third time", async () => {
    const refusal = shell(SHELL, { status: 404 });
    replies = [refusal];
    const el = link();
    const prefetch = make();
    press(el);
    expect(await taken(prefetch, "/b/").flight?.answer).toBe(refusal);
    expect(hrefs()).toEqual(["/b/"]);
  });

  it("presses past a complete answer kept for an asset version the page no longer runs", async () => {
    replies = [shell({ ...SHELL, complete: true })];
    const el = link();
    const prefetch = make();
    await prefetch.prefetch(at("/b/"));
    vi.spyOn(kernel, "version").mockReturnValue("v2");
    press(el);
    expect(extras()).toEqual([SHALLOW, FULL]);
  });

  it("aborts a pressed request on a drop and keeps nothing it received", async () => {
    const el = link();
    const prefetch = make();
    press(el);
    await wait(0);
    prefetch.drop();
    await wait(0);
    expect(aborted()).toEqual([true]);
    expect(prefetch.take(at("/b/"))).toBeUndefined();
  });

  it("marks a page that refuses the press and hands a visit an empty flight", async () => {
    replies = [new Response(null, { status: 204 })];
    const el = link();
    const prefetch = make();
    press(el);
    const found = taken(prefetch, "/b/");
    expect(found.raw).toBeUndefined();
    expect(await found.flight?.answer).toBeUndefined();
    await prefetch.prefetch(at("/b/"));
    expect(hrefs()).toEqual(["/b/"]);
  });

  it.each([
    [
      "a busy answer with Retry-After",
      { status: 429, headers: { "Retry-After": "5" } },
      5_500,
    ],
    ["a busy answer", { status: 429 }, 30_000],
    ["a server error", { status: 503 }, 30_000],
  ])(
    "pauses prefetches and drops the waiting ones on %s to a press",
    async (_name, init, pause) => {
      vi.useFakeTimers({ toFake: ["Date", "performance"], now: 1_000_000 });
      vi.spyOn(Math, "random").mockReturnValue(0);
      const answers = [held(), held(), held()];
      replies.push(new Response(null, init));
      const el = link();
      const prefetch = make();
      const done = ["/a/", "/c/", "/d/"].map((path) => prefetch.prefetch(at(path)));
      const waiting = prefetch.prefetch(at("/e/"));
      press(el);
      expect(await taken(prefetch, "/b/").flight?.answer).toBeUndefined();
      await waiting;
      for (const answer of answers) answer();
      await Promise.all(done);
      vi.advanceTimersByTime(pause - 1);
      await prefetch.prefetch(at("/f/"));
      vi.advanceTimersByTime(2);
      await prefetch.prefetch(at("/f/"));
      expect(hrefs()).toEqual(["/a/", "/c/", "/d/", "/b/", "/f/"]);
    },
  );

  it("hands a visit an empty flight when the network fails the press", async () => {
    replies = [() => Promise.reject(new TypeError("offline"))];
    const el = link();
    const prefetch = make();
    press(el);
    expect(await taken(prefetch, "/b/").flight?.answer).toBeUndefined();
    await prefetch.prefetch(at("/b/"));
    expect(hrefs()).toEqual(["/b/", "/b/"]);
  });

  it("hands a visit the pressed flight beside a kept shell and stops it on demand", async () => {
    const response = shell();
    replies = [response];
    stalled();
    const el = link();
    const prefetch = make();
    await prefetch.prefetch(at("/b/"));
    press(el);
    const found = taken(prefetch, "/b/");
    expect(found).toMatchObject({
      raw: SHELL,
      response,
      flight: { answer: expect.any(Promise) },
    });
    found.flight!.stop();
    expect(aborted()).toEqual([false, true]);
    expect(await found.flight?.answer).toBeUndefined();
  });

  it("hands a visit the pressed flight alone when nothing is kept", async () => {
    const reply = shell();
    replies = [reply];
    const el = link();
    const prefetch = make();
    press(el);
    const found = taken(prefetch, "/b/#part");
    expect(found.raw).toBeUndefined();
    expect(found.response).toBeUndefined();
    expect(await found.flight?.answer).toBe(reply);
    expect(prefetch.take(at("/b/"))).toBeUndefined();
  });

  it("leaves a pressed flight in place for a visit to another URL", () => {
    stalled();
    const el = link();
    const prefetch = make();
    press(el);
    expect(prefetch.take(at("/c/"))).toBeUndefined();
    expect(aborted()).toEqual([false]);
    expect(taken(prefetch, "/b/").flight?.answer).toBeInstanceOf(Promise);
  });

  it("asks nothing for the URL the router is loading", async () => {
    going = at("/b/");
    const prefetch = make();
    await prefetch.prefetch(at("/b/#part"));
    await prefetch.prefetch(at("/c/"));
    expect(hrefs()).toEqual(["/c/"]);
  });
});

describe("a mutation in flight", () => {
  const LINK = '<a id="l" href="/b/">B</a>';
  const full = (): Response => shell({ ...SHELL, complete: true });

  function press(): void {
    document
      .getElementById("l")!
      .dispatchEvent(
        new PointerEvent("pointerdown", { bubbles: true, pointerType: "mouse" }),
      );
  }

  it("asks for no page while it lasts, a public prefetch settling at once", async () => {
    document.body.innerHTML = LINK;
    const prefetch = make();
    epoch = NaN;
    press();
    fire(document.getElementById("l")!, "pointerover");
    await prefetch.prefetch(at("/c/"));
    await wait(40);
    expect(asked).toEqual([]);
    epoch = 1;
    await prefetch.prefetch(at("/c/"));
    expect(hrefs()).toEqual(["/c/"]);
  });

  it("drops the hover that waits out its delay as it starts", async () => {
    document.body.innerHTML = LINK;
    const prefetch = make();
    fire(document.getElementById("l")!, "pointerover");
    epoch = 1;
    prefetch.drop();
    await wait(40);
    expect(asked).toEqual([]);
    fire(document.getElementById("l")!, "pointerover", { clientX: 1 });
    await wait(40);
    expect(hrefs()).toEqual(["/b/"]);
  });

  it.each([
    ["during", NaN],
    ["before", 0],
  ])("keeps no answer asked %s it", async (_name, started) => {
    const prefetch = make();
    let answer: (response: Response) => void = () => undefined;
    replies = [() => new Promise((done) => (answer = done))];
    const flying = prefetch.prefetch(at("/a/"));
    epoch = started;
    answer(shell());
    if (started === 0) epoch = 1;
    await flying;
    expect(prefetch.take(at("/a/"))).toBeUndefined();
  });

  it("keeps no answer of a released press it started after", async () => {
    document.body.innerHTML = LINK;
    replies = [full()];
    const prefetch = make();
    press();
    await wait(0);
    fire(document, "pointercancel");
    epoch = 1;
    await wait(0);
    expect(asked[0]!.signal.aborted).toBe(true);
    expect(prefetch.take(at("/b/"))).toBeUndefined();
  });
});

describe("the redirect of a prefetched page", () => {
  it("is followed by a press alone, whose answer the click may take", async () => {
    document.body.innerHTML =
      '<a id="l" href="/b/">B</a><a id="m" href="/m/" data-next-layer="z">M</a>';
    const prefetch = make();
    await prefetch.prefetch(at("/a/"));
    fire(document.getElementById("m")!, "pointerover");
    await wait(40);
    document
      .getElementById("l")!
      .dispatchEvent(
        new PointerEvent("pointerdown", { bubbles: true, pointerType: "mouse" }),
      );
    expect(redirects).toEqual(["manual", "manual", undefined]);
  });
});

describe("the page on screen", () => {
  it("is never prefetched through a link to itself or to a place on it", async () => {
    document.body.innerHTML =
      '<a id="l" href="">x</a><a id="m" href="#top">y</a><a id="n" href="#">z</a>';
    const prefetch = make();
    for (const id of ["l", "m", "n"]) {
      fire(document.getElementById(id)!, "pointerover", { clientX: id.charCodeAt(0) });
      await wait(40);
    }
    await prefetch.prefetch(location.href);
    expect(asked).toEqual([]);
  });
});

describe("layer links", () => {
  const LAYER =
    '<a id="l" href="/m/" data-next-layer="sheet"><span id="s">M</span></a>';

  interface Sent {
    url: string;
    headers: Headers;
    signal: AbortSignal;
  }

  let sent: Sent[];
  let answers: Reply[];
  let moves = 0;

  const stalled: Reply = (signal) =>
    new Promise<Response>((_done, fail) =>
      signal.addEventListener("abort", () => fail(signal.reason as Error)),
    );

  beforeEach(() => {
    sent = [];
    answers = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((input, init = {}) => {
      const signal = init.signal!;
      const headers = new Headers(init.headers);
      // A navigation prefetch answers as the suite at large does.
      if (!headers.has("x-next-zone")) return Promise.resolve(shell());
      sent.push({ url: input as string, headers, signal });
      const reply = answers.shift() ?? zone();
      return reply instanceof Response ? Promise.resolve(reply) : reply(signal);
    });
  });

  function zone(
    init: { status?: number; headers?: Record<string, string> } = {},
  ): Response {
    return new Response('{"ops":[]}', {
      ...init,
      headers: {
        "content-type": CONTENT_TYPE,
        "X-Next-Version": "v1",
        ...init.headers,
      },
    });
  }

  function opener(markup = LAYER): Element {
    document.body.innerHTML = markup;
    return document.getElementById("l")!;
  }

  function press(el: Element, pointerType = "mouse"): void {
    el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, pointerType }));
  }

  function hover(el: Element): Promise<void> {
    moves += 1;
    fire(el, "pointerover", { clientX: moves });
    return wait(40);
  }

  const send = (href = "/m/", name = "sheet") =>
    kernel.served("take")?.(resolved(href), name);

  // The fetch seam the wire hands a send, the one a request of the layer's own rides.
  const own: FetchAdapter = (input, init) => fetch(input, init);

  // The init of the layer's zone GET, the wire's own deadline signal on it.
  const asks = (signal = new AbortController().signal): RequestInit => ({
    signal,
    headers: { "X-Next-Zone": "sheet" },
  });

  const request = (): [string, RequestInit, FetchAdapter] => [at("/m/"), asks(), own];

  it.each([
    ["ssh/", "/a/1/ssh/"],
    ["../b/", "/a/b/"],
    ["?q=1", "/a/1/?q=1"],
  ])(
    "hands the answer for a relative layer link %j to the layer it opens",
    async (href, path) => {
      history.replaceState(null, "", "/a/1/");
      try {
        surface._configure({ dialog: { open: () => () => undefined } });
        make();
        const el = opener(
          `<a id="l" href="${href}" data-next-layer="sheet"><span id="s">M</span></a>`,
        );
        await hover(el);
        expect(sent.map(({ url }) => url)).toEqual([at(path)]);
        const click = new MouseEvent("click", { bubbles: true, cancelable: true });
        el.dispatchEvent(click);
        await wait(0);
        expect(click.defaultPrevented).toBe(true);
        expect(location.pathname + location.search).toBe(path);
        expect(sent).toHaveLength(1);
      } finally {
        history.replaceState(null, "", "/");
      }
    },
  );

  it("prefetches a hovered layer link as a full zone request for the page it opens over", async () => {
    make();
    await hover(opener());
    expect(asked).toEqual([]);
    expect(sent).toHaveLength(1);
    expect(sent[0]!.url).toBe(at("/m/"));
    expect(Object.fromEntries(sent[0]!.headers)).toMatchObject({
      accept: expect.stringContaining(CONTENT_TYPE),
      "x-next-request": "1",
      "x-next-zone": "sheet",
      "x-next-origin": location.pathname + location.search,
      "x-next-prefetch": "full",
    });
    expect(sent[0]!.headers.get("accept")).not.toContain("text/event-stream");
  });

  it("names a layer prefetch a prefetch request in its before-request event", async () => {
    const exchange = vi.spyOn(kernel, "exchange");
    make();
    await hover(opener());
    expect(exchange).toHaveBeenCalledWith(
      at("/m/"),
      expect.objectContaining({ kind: "prefetch", zone: "sheet", speculative: true }),
    );
  });

  it("hands the kept answer to the layer once, and never to a navigation", async () => {
    const reply = zone();
    answers = [reply];
    const prefetch = make();
    await hover(opener());
    expect(prefetch.take(at("/m/"))).toBeUndefined();
    const taken = send();
    expect(taken).toBeDefined();
    expect(await taken!(...request())).toBe(reply);
    expect(send()).toBeUndefined();
  });

  it("keeps a layer answer and a navigation answer of one URL apart", async () => {
    const prefetch = make();
    await prefetch.prefetch(at("/m/"));
    expect(send()).toBeUndefined();
    await hover(opener());
    expect(send("/m/", "other")).toBeUndefined();
    expect(send()).toBeDefined();
    expect(prefetch.take(at("/m/"))).toBeDefined();
  });

  it("forgets a layer answer prefetched over another page", async () => {
    make();
    await hover(opener());
    history.replaceState(null, "", "/elsewhere/");
    try {
      expect(send()).toBeUndefined();
    } finally {
      history.replaceState(null, "", "/");
    }
  });

  it.each([
    ["a failed answer", () => zone({ status: 500 })],
    ["a refused prefetch", () => new Response(null, { status: 204 })],
    [
      "an answer of another type",
      () => new Response("<p>x</p>", { headers: { "content-type": "text/html" } }),
    ],
    [
      "a redirected answer",
      () => {
        const response = zone();
        Object.defineProperty(response, "redirected", { value: true });
        return response;
      },
    ],
  ])("keeps no layer answer for %s", async (_name, reply) => {
    answers = [reply()];
    make();
    await hover(opener());
    expect(send()).toBeUndefined();
  });

  it("asks a refused layer link no more", async () => {
    answers = [new Response(null, { status: 204 })];
    make();
    const el = opener();
    await hover(el);
    fire(el, "pointerout");
    await hover(el);
    expect(sent).toHaveLength(1);
  });

  it("drops a kept layer answer of an asset version the page no longer runs", async () => {
    make();
    await hover(opener());
    vi.spyOn(kernel, "version").mockReturnValue("v2");
    expect(send()).toBeUndefined();
  });

  it("leaves a layer link with its prefetch turned off alone", async () => {
    make();
    await hover(
      opener(
        '<a id="l" href="/m/" data-next-layer="sheet" data-next-prefetch="off">M</a>',
      ),
    );
    expect(sent).toEqual([]);
    expect(asked).toEqual([]);
  });

  it("owns a layer link by its URL alone, a plain link by the element", async () => {
    const owned = vi.fn<HistoryHost["owned"]>().mockReturnValue(true);
    createPrefetch({ ...host(), owned }, { signal: listening.signal });
    await hover(opener());
    expect(owned).toHaveBeenCalledWith(new URL(at("/m/")), undefined);
  });

  it("sends the press of a layer link at once and hands its flight to the layer", async () => {
    let answer: (response: Response) => void = () => undefined;
    answers = [() => new Promise<Response>((done) => (answer = done))];
    make();
    press(opener());
    expect(sent).toHaveLength(1);
    expect(sent[0]!.headers.get("x-next-prefetch")).toBe("full");
    const taken = send();
    const reply = zone();
    const landing = taken!(...request());
    answer(reply);
    expect(await landing).toBe(reply);
  });

  it("adopts a layer prefetch in flight that answers before its own request", async () => {
    let answer: (response: Response) => void = () => undefined;
    answers = [() => new Promise<Response>((done) => (answer = done)), stalled];
    make();
    fire(opener(), "pointerover");
    await wait(40);
    const taken = send();
    const reply = zone();
    const landing = taken!(...request());
    expect(sent).toHaveLength(2);
    answer(reply);
    expect(await landing).toBe(reply);
    expect(sent.map(({ signal }) => signal.aborted)).toEqual([false, true]);
  });

  it("stops a layer prefetch in flight once its own request answers first", async () => {
    const reply = zone();
    answers = [stalled, reply];
    make();
    fire(opener(), "pointerover");
    await wait(40);
    expect(await send()!(...request())).toBe(reply);
    expect(sent.map(({ signal }) => signal.aborted)).toEqual([true, false]);
  });

  it("takes its own answer once a layer prefetch in flight comes back unusable", async () => {
    let answer: (response: Response) => void = () => undefined;
    let mine: (response: Response) => void = () => undefined;
    answers = [
      () => new Promise<Response>((done) => (answer = done)),
      () => new Promise<Response>((done) => (mine = done)),
    ];
    make();
    fire(opener(), "pointerover");
    await wait(40);
    const landing = send()!(...request());
    answer(zone({ status: 500 }));
    await wait(0);
    const reply = zone();
    mine(reply);
    expect(await landing).toBe(reply);
  });

  it("fails as its own request does once a layer prefetch in flight fails too", async () => {
    const offline = new TypeError("offline");
    let fail: (error: Error) => void = () => undefined;
    answers = [
      () => new Promise<Response>((_done, reject) => (fail = reject)),
      () => Promise.reject(offline),
    ];
    make();
    fire(opener(), "pointerover");
    await wait(40);
    const landing = send()!(...request());
    fail(offline);
    await expect(landing).rejects.toBe(offline);
  });

  it("fetches itself once a pressed layer flight comes back empty", async () => {
    answers = [new Response(null, { status: 204 }), zone()];
    make();
    press(opener());
    const reply = await send()!(...request());
    expect(sent).toHaveLength(2);
    expect(sent[1]!.url).toBe(at("/m/"));
    expect(reply.status).toBe(200);
  });

  it("stops a pressed layer flight once the layer drops its request", () => {
    answers = [
      (signal) =>
        new Promise<Response>((_done, fail) =>
          signal.addEventListener("abort", () => fail(signal.reason as Error)),
        ),
    ];
    make();
    press(opener());
    const controller = new AbortController();
    void send()!(at("/m/"), asks(controller.signal), own).catch(() => undefined);
    return wait(0).then(() => {
      controller.abort();
      expect(sent[0]!.signal.aborted).toBe(true);
    });
  });

  it("stops a pressed flight a kept answer makes needless", async () => {
    const reply = zone();
    answers = [reply, stalled];
    make();
    const el = opener();
    await hover(el);
    const version = vi.spyOn(kernel, "version");
    version.mockReturnValue("v2");
    press(el);
    expect(sent).toHaveLength(2);
    version.mockReturnValue("v1");
    expect(await send()!(...request())).toBe(reply);
    expect(sent[1]!.signal.aborted).toBe(true);
  });

  it("lets a press take over the hover prefetch of a layer in flight", async () => {
    let answer: (response: Response) => void = () => undefined;
    answers = [() => new Promise<Response>((done) => (answer = done))];
    make();
    const el = opener();
    await hover(el);
    press(el);
    expect(sent).toHaveLength(1);
    answers.push(stalled);
    const landing = send()!(...request());
    const reply = zone();
    answer(reply);
    expect(await landing).toBe(reply);
    expect(sent.map(({ signal }) => signal.aborted)).toEqual([false, true]);
  });

  it("sends nothing for a layer link content carries under a resting pointer", async () => {
    document.body.innerHTML = `<p id="p">p</p>${LAYER}`;
    make();
    fire(document.getElementById("p")!, "pointerover", { clientX: 5, clientY: 5 });
    fire(document.getElementById("s")!, "pointerover", { clientX: 5, clientY: 5 });
    await wait(40);
    expect(sent).toEqual([]);
  });

  it.each([
    ["a drop", (prefetch: Prefetch): unknown => prefetch.drop()],
    [
      "a page restored from the cache",
      (): unknown =>
        window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true })),
    ],
    [
      "a newer answer of another URL past the cache size",
      (prefetch: Prefetch): unknown => {
        settings = { ...settings, prefetch_entries: 1 };
        return prefetch.prefetch(at("/a/"));
      },
    ],
  ])("cancels the unread body of a kept layer answer on %s", async (_name, act) => {
    const reply = zone();
    const cancel = vi.spyOn(reply.body!, "cancel");
    answers = [reply];
    const prefetch = make();
    await hover(opener());
    await act(prefetch);
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(send()).toBeUndefined();
  });

  it("cancels the unread body of a layer answer kept for another asset version", async () => {
    const reply = zone();
    const cancel = vi.spyOn(reply.body!, "cancel").mockRejectedValue(new Error("gone"));
    answers = [reply];
    make();
    await hover(opener());
    vi.spyOn(kernel, "version").mockReturnValue("v2");
    expect(send()).toBeUndefined();
    await wait(0);
    expect(cancel).toHaveBeenCalledTimes(1);
  });

  it("cancels the unread body of a layer answer it keeps not", async () => {
    const reply = zone({ status: 500 });
    const cancel = vi.spyOn(reply.body!, "cancel");
    answers = [reply];
    make();
    await hover(opener());
    expect(cancel).toHaveBeenCalledTimes(1);
  });

  it("throws away the prefetch a layer dropped its request while waiting for", async () => {
    let answer: (response: Response) => void = () => undefined;
    answers = [() => new Promise<Response>((done) => (answer = done))];
    make();
    await hover(opener());
    answers.push(stalled);
    const controller = new AbortController();
    const landing = send()!(at("/m/"), asks(controller.signal), own);
    controller.abort();
    answer(zone());
    await expect(landing).rejects.toBe(controller.signal.reason);
    expect(sent.map(({ signal }) => signal.aborted)).toEqual([true, true]);
  });

  it("cancels the layer prefetch a layer dropped its request before it ran", async () => {
    const reply = zone();
    const cancel = vi.spyOn(reply.body!, "cancel");
    answers = [reply];
    make();
    await hover(opener());
    const controller = new AbortController();
    controller.abort();
    await expect(send()!(at("/m/"), asks(controller.signal), own)).rejects.toBe(
      controller.signal.reason,
    );
    expect(cancel).toHaveBeenCalledTimes(1);
  });

  it("stops a pressed layer flight the layer dropped before it took it", async () => {
    answers = [stalled];
    make();
    press(opener());
    const controller = new AbortController();
    const landing = send()!(at("/m/"), asks(controller.signal), own);
    controller.abort();
    await expect(landing).rejects.toBe(controller.signal.reason);
    expect(sent[0]!.signal.aborted).toBe(true);
    expect(sent).toHaveLength(1);
  });
});
