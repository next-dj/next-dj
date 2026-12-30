import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LinkLoader } from "./assets";
import { createDiagnostics } from "./diagnostics";
import { createPartial } from "./partial";
import type { PartialDeps, Runtime } from "./partial";
import { createReader } from "./reader";
import {
  HELLO,
  HTML,
  chunkModules,
  closePage,
  feedPage,
  fill,
  filterHtml,
  flush,
  heldFetch,
  livePage,
  manualFrames,
  manualPollClock,
  manualVisibility,
  memorySession,
  sse,
  unloaded,
  zoneHtml,
  zoneOp,
} from "./test-doubles";
import type { HeldRequest, LivePage } from "./test-doubles";
import { createZones } from "./zones";
import type { ZonesFactory } from "./zones";

const ENVELOPE_TYPE = "application/vnd.next.patches+json";
const STREAM = '<div data-next-stream="/stream/"></div>';

const zone = (name: string, body = "old", attrs = ""): string =>
  `<div data-next-zone="${name}" ${attrs}>${body}</div>`;

const envelope = (ops: unknown[], extra: Record<string, unknown> = {}) => ({
  version: "v1",
  ops,
  assets: [],
  form: null,
  ...extra,
});

const refresh = (...names: string[]) =>
  names.map((name) => ({ op: "refresh", zone: name }));

const frame = (seq: number, ops: unknown[]): string =>
  JSON.stringify(envelope(ops, { topic: "room", epoch: "e", seq }));

const hello = (seq: number): string =>
  JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq } } });

function answered(
  body: string,
  url: string,
  status = 200,
  type = ENVELOPE_TYPE,
): Response {
  const response = new Response(body, { status, headers: { "content-type": type } });
  Object.defineProperty(response, "url", { value: url });
  return response;
}

// Answers a zone GET as the server does, fresh HTML for each name the page declares and
// a 400 for a request that names none of them. A zone may hold more than its text.
function serve(
  url: string,
  names: string[],
  declared: Record<string, string[]>,
  bodies: Record<string, string>,
  attrs: Record<string, string>,
): Response {
  const page = new URL(url);
  const known = names.filter((name) => declared[page.pathname]?.includes(name));
  if (known.length === 0) return answered("unknown zone", url, 400, "text/plain");
  const html = (name: string) =>
    zone(name, bodies[name] ?? `${name}${page.search} fresh`, attrs[name]);
  return answered(
    JSON.stringify(
      envelope(
        known.map((name) => ({
          op: "morph",
          target: { zone: name },
          html: html(name),
        })),
      ),
    ),
    url,
  );
}

describe("zone refresh", () => {
  let runtime: Runtime;
  let calls: string[];
  let events: { event: string; detail: Record<string, unknown> }[];
  let navigate: ReturnType<typeof vi.fn<(href: string) => void>>;
  let opened: {
    message: (data: string) => void;
    control: (name: string, data: string) => void;
  }[];
  let visibility: ReturnType<typeof manualVisibility>;
  let clock: ReturnType<typeof manualPollClock>;
  let css: (() => void) | undefined;
  let declared: Record<string, string[]>;
  let bodies: Record<string, string>;
  let attrs: Record<string, string>;
  // Holds the answers back while it is pending.
  let gate: Promise<void> | undefined;

  function build(over: Partial<PartialDeps> = {}): void {
    runtime = createPartial({
      ...chunkModules,
      dispatch: (event, detail) => void events.push({ event, detail }),
      mergeContext: () => undefined,
      ...over,
    });
    const loadLink: LinkLoader = (_url, _nonce, done) => {
      css = () => done(true);
    };
    runtime.partial._configure({
      document,
      clock,
      visibility,
      navigate,
      loadLink,
      session: memorySession(),
      dialog: { open: () => () => undefined },
      source: {
        open(_url, message, _error, control) {
          opened.push({ message, control: control! });
          return { close: () => undefined };
        },
      },
      fetch: async (url, init) => {
        const names = new Headers(init.headers).get("X-Next-Zone")!;
        const { pathname, search } = new URL(url);
        calls.push(`${pathname}${search} ${names}`);
        await gate;
        return serve(url, names.split(","), declared, bodies, attrs);
      },
    });
  }

  beforeEach(() => {
    window.history.replaceState(null, "", "/feed/");
    document.body.innerHTML = "";
    calls = [];
    events = [];
    opened = [];
    css = gate = undefined;
    bodies = {};
    attrs = {};
    navigate = vi.fn();
    visibility = manualVisibility();
    clock = manualPollClock();
    declared = {
      "/feed/": ["a", "b", "c", "late"],
      "/photo/": ["photo", "a", "notes"],
    };
    build();
  });

  afterEach(() => {
    runtime.partial._reset();
    window.history.replaceState(null, "", "/");
  });

  const apply = (ops: unknown[], extra?: Record<string, unknown>) =>
    runtime.partial.apply(envelope(ops, extra));
  const open = () => runtime.partial.layers.open(null, "/photo/", "photo");
  const texts = (name: string) =>
    [...document.querySelectorAll(`[data-next-zone="${name}"]`)].map(
      (el) => el.textContent,
    );

  it("neither requests a zone the page lacks nor loads the page again", async () => {
    document.body.innerHTML = STREAM + zone("a");
    runtime.partial.ready();
    for (const seq of [1, 2, 3]) opened[0]!.message(frame(seq, refresh("ghost")));
    await flush();
    expect(calls).toEqual([]);
    expect(navigate).not.toHaveBeenCalled();
    expect(events.some(({ event }) => event === "partial:error")).toBe(false);
  });

  it.each<[string, unknown[], string[]]>([
    ["one GET for the zones of one page", refresh("a", "b", "c"), ["/feed/ a,b,c"]],
    ["one GET for a zone named twice", refresh("a", "a"), ["/feed/ a"]],
    ["only the names the page has", refresh("ghost", "a"), ["/feed/ a"]],
    [
      "the address the same envelope moved the page to",
      [...refresh("a"), { op: "url", href: "/feed/?q=x", action: "replace" }],
      ["/feed/?q=x a"],
    ],
    [
      "a zone a later op of the envelope inserts",
      [...refresh("late"), { op: "append", target: { zone: "a" }, html: zone("late") }],
      ["/feed/ late"],
    ],
  ])("sends %s", async (_label, ops, expected) => {
    document.body.innerHTML = zone("a") + zone("b") + zone("c");
    apply(ops);
    expect(calls).toEqual([]);
    await flush();
    expect(calls).toEqual(expected);
  });

  it("asks for a zone and one nested in it with one GET", async () => {
    document.body.innerHTML = zone("a", zone("b"));
    apply(refresh("a", "b"));
    await flush();
    expect(calls).toEqual(["/feed/ a,b"]);
  });

  it("sends neither a refresh nor a poll tick over a GET still in flight", async () => {
    document.body.innerHTML = '<div data-next-zone="a" data-next-poll="5000"></div>';
    runtime.partial.ready();
    let answer!: () => void;
    gate = new Promise((resolve) => (answer = resolve));
    for (let turn = 0; turn < 2; turn += 1) {
      apply(refresh("a"));
      await flush();
    }
    // The poll timer is older than the deadline of the GET, so it fires over it.
    clock.tick();
    await flush();
    expect(calls).toEqual(["/feed/ a"]);
    answer();
  });

  it("refreshes same-named zones of a layer and the page, each from its own page", async () => {
    document.body.innerHTML = zone("a");
    declared["/photo/"] = ["a"];
    await runtime.partial.layers.open(null, "/photo/", "a");
    calls.length = 0;
    apply(refresh("a"));
    await flush();
    expect(calls.sort()).toEqual(["/feed/ a", "/photo/ a"]);
    expect(texts("a")).toEqual(["a fresh", "a fresh"]);
  });

  it.each<[string, (string | undefined)[], string[]]>([
    [
      "on another query of its path",
      ["/feed/?item=1"],
      ["/feed/ a", "/feed/?item=1 a"],
    ],
    ["on the very address of the page", ["/feed/"], ["/feed/ a", "/feed/ a"]],
    ["with no address of its own", [undefined], ["/feed/ a", "/feed/ a"]],
    [
      "under a second one of the same path",
      ["/feed/?item=1", "/feed/?item=2"],
      ["/feed/ a", "/feed/?item=1 a", "/feed/?item=2 a"],
    ],
  ])("refreshes a zone of the page and of a layer %s", async (_label, hrefs, gets) => {
    document.body.innerHTML = zone("a");
    for (const href of hrefs) await runtime.partial.layers.open(null, href, "a");
    for (const el of document.querySelectorAll('[data-next-zone="a"]'))
      el.textContent = "old";
    calls.length = 0;
    apply(refresh("a"));
    await flush();
    expect(calls.sort()).toEqual(gets);
    expect(texts("a")).toEqual(
      gets.map((get) => `a${new URL(get.split(" ")[0]!, location.href).search} fresh`),
    );
  });

  it("fills a zone of the page beside a layer that holds only one of the names", async () => {
    document.body.innerHTML = zone("a") + zone("b");
    await runtime.partial.layers.open(null, "/feed/?item=1", "a");
    calls.length = 0;
    events.length = 0;
    apply(refresh("a", "b"));
    await flush();
    expect(calls.sort()).toEqual(["/feed/ a,b", "/feed/?item=1 a"]);
    expect(texts("a")).toEqual(["a fresh", "a?item=1 fresh"]);
    expect(texts("b")).toEqual(["b fresh"]);
    const settled = events.filter(({ event }) => event === "partial:settled");
    expect(settled.map(({ detail }) => detail.status)).toEqual(["ok", "ok"]);
  });

  it("polls a zone of the page and of a layer on one path side by side", async () => {
    attrs.a = 'data-next-poll="5000"';
    document.body.innerHTML = zone("a", "old", attrs.a);
    runtime.partial.ready();
    await runtime.partial.layers.open(null, "/feed/?item=1", "a");
    calls.length = 0;
    for (let tick = 0; tick < 3; tick += 1) {
      clock.tick();
      await flush();
    }
    const [page, layer] = ["/feed/ a", "/feed/?item=1 a"];
    expect(calls).toEqual([page, layer, page, layer, page, layer]);
    expect(texts("a")).toEqual(["a fresh", "a?item=1 fresh"]);
  });

  it("a refresh beside a layer.close reads the page the close left", async () => {
    document.body.innerHTML = zone("a");
    await open();
    calls.length = 0;
    apply([...refresh("a", "photo"), { op: "layer.close", result: 1 }]);
    await flush();
    expect(calls).toEqual(["/feed/ a"]);
  });

  it("sends one GET for the zones an accepted layer and its envelope both name", async () => {
    document.body.innerHTML =
      zone("a") + zone("b") + '<button data-next-accepted="a, b">open</button>';
    await runtime.partial.layers.open(
      document.querySelector("button"),
      "/photo/",
      "photo",
    );
    calls.length = 0;
    apply([{ op: "layer.close", result: 1 }, ...refresh("a")]);
    await flush();
    expect(calls).toEqual(["/feed/ a,b"]);
  });

  describe("of a zone still on its way", () => {
    const fill = {
      op: "inner",
      target: { boundary: "slot" },
      html: zone("late", "rendered"),
    };

    // What is under way as the refresh comes, and what brings the zone after it.
    it.each<[string, () => void, () => void]>([
      ["a boundary a stream fills", () => undefined, () => void apply([fill])],
      [
        "markup a chunk reveals through the mount pass",
        () => undefined,
        () => {
          const slot = document.getElementById("slot")!;
          slot.innerHTML = fill.html;
          runtime.partial.mount([slot]);
        },
      ],
      [
        "an envelope that waits for its stylesheet",
        () =>
          void apply([fill], {
            assets: [{ kind: "css", url: "/late.css", load: "link" }],
          }),
        () => css!(),
      ],
    ])("waits for %s and sends one GET", async (_label, start, arrive) => {
      document.body.innerHTML = zone("a") + '<div id="slot"></div>';
      start();
      apply(refresh("late"));
      await flush();
      expect(calls).toEqual([]);
      arrive();
      await flush();
      expect(calls).toEqual(["/feed/ late"]);
      expect(texts("late")).toEqual(["late fresh"]);
      apply([{ op: "inner", target: { zone: "a" }, html: "next" }]);
      await flush();
      expect(calls).toHaveLength(1);
    });

    it("waits for a zone inside the body of a loading layer", async () => {
      document.body.innerHTML = zone("a");
      bodies.photo = zone("notes");
      const loading = open();
      apply(refresh("notes"));
      await flush();
      await loading;
      await flush();
      expect(calls).toEqual(["/photo/ photo", "/photo/ notes"]);
      expect(texts("notes")).toEqual(["notes fresh"]);
    });

    it("reads the page that brings the zone, not the one the refresh came on", async () => {
      document.body.innerHTML = zone("a");
      declared["/next/"] = ["late"];
      apply(refresh("late"));
      await flush();
      apply([
        { op: "url", href: "/next/", action: "push" },
        { op: "append", target: { zone: "a" }, html: zone("late") },
      ]);
      await flush();
      expect(calls).toEqual(["/next/ late"]);
    });
  });

  function withoutChunk() {
    const zones = unloaded<ZonesFactory>("zones");
    document.head.innerHTML = "";
    runtime.partial._reset();
    build({ zones });
    return zones;
  }

  it("keeps a refresh that outran its chunk until the chunk lands", async () => {
    const zones = withoutChunk();
    document.body.innerHTML = zone("a") + zone("b");
    apply(refresh("a"));
    apply(refresh("b"));
    await flush();
    expect(calls).toEqual([]);
    expect(zones.tags()).toBe(1);
    zones.land(createZones);
    await flush();
    expect(calls).toEqual(["/feed/ a,b"]);
  });

  it("asks for nothing once an answer asked for later outran the chunk", async () => {
    const zones = withoutChunk();
    document.body.innerHTML = zone("a");
    apply(refresh("a"));
    await runtime.partial.fetch({ url: "/feed/?q=x", zone: "a" });
    zones.land(createZones);
    await flush();
    expect(calls).toEqual(["/feed/?q=x a"]);
  });

  it("fetches its chunk beside the stream, before any refresh", () => {
    const zones = withoutChunk();
    document.body.innerHTML = zone("a");
    runtime.partial.ready();
    expect(zones.tags()).toBe(0);
    document.body.innerHTML = STREAM;
    runtime.partial.stream.scan(document);
    expect(zones.tags()).toBe(1);
  });

  describe("after a stream gap", () => {
    it.each<[string, (seq: number) => void]>([
      ["a frame", (seq) => opened[0]!.message(frame(seq, refresh("a")))],
      ["a hello", (seq) => opened[0]!.control("next-hello", hello(seq))],
    ])(
      "that %s reveals reads every page the document shows, once",
      async (_l, reveal) => {
        document.body.innerHTML = STREAM + zone("a");
        runtime.partial.ready();
        await open();
        opened[0]!.message(frame(1, refresh("photo")));
        await flush();
        document.body.insertAdjacentHTML("beforeend", zone("late"));
        calls.length = 0;
        reveal(5);
        await flush();
        expect(calls.sort()).toEqual(["/feed/ a,late", "/photo/ photo"]);
        expect(texts("photo")).toEqual(["photo fresh"]);
      },
    );

    it("reads the address the page holds now when a hidden tab returns", async () => {
      document.body.innerHTML = STREAM + zone("a");
      runtime.partial.ready();
      const now = vi.spyOn(Date, "now").mockReturnValue(0);
      visibility.setHidden(true);
      window.history.replaceState(null, "", "/feed/?q=x");
      now.mockReturnValue(5000);
      visibility.setHidden(false);
      await flush();
      expect(calls).toEqual(["/feed/?q=x a"]);
      expect(texts("a")).toEqual(["a?q=x fresh"]);
    });
  });

  it("a poll tick leaves a waiting name alone", async () => {
    document.body.innerHTML = '<div data-next-zone="a" data-next-poll="5000"></div>';
    runtime.partial.ready();
    apply(refresh("late"));
    await flush();
    clock.tick();
    await flush();
    expect(calls).toEqual(["/feed/ a"]);
    apply([{ op: "append", target: { zone: "a" }, html: zone("late") }]);
    await flush();
    expect(calls).toEqual(["/feed/ a", "/feed/ late"]);
  });

  it("tells a dev page once that a name waits for its zone", async () => {
    const debug = vi.spyOn(console, "debug").mockImplementation(() => undefined);
    document.body.innerHTML = zone("a");
    runtime.dev(createDiagnostics());
    for (let turn = 0; turn < 2; turn += 1) {
      apply(refresh("gohst"));
      await flush();
    }
    const waits = debug.mock.calls.filter(([line]) => String(line).includes("waits"));
    expect(waits).toEqual([
      ['[next] refresh of "gohst" waits, no such zone on this page'],
    ]);
  });
});

describe("the zones a refresh owes", () => {
  const AGES = 600_000;
  let page: LivePage;

  beforeEach(() => {
    page = feedPage();
  });

  afterEach(() => closePage(page));

  // Fail the GET on its way and wait for the one that follows, `times` in a row.
  const failing = async (times: number, between = async () => {}): Promise<void> => {
    for (; times; times -= 1) {
      const { length } = page.sent;
      await page.last().reply(500, "boom", HTML);
      await between();
      while (page.sent.length === length) await page.clock.advance(1_000);
    }
  };

  it("show every answer of a run of refreshes at one GET per round trip", async () => {
    page.show(zoneHtml("feed", "0"));
    for (let i = 0; i < 4; i += 1) await page.refresh("feed");
    expect(page.gets()).toEqual(["GET /feed/ feed"]);
    await page.answer(page.sent[0]!, zoneOp("feed", "1"));
    expect(page.text("feed")).toBe("1");
    expect(page.sent).toHaveLength(2);
    await page.refresh("feed");
    await page.answer(page.sent[1]!, zoneOp("feed", "2"));
    expect(page.text("feed")).toBe("2");
    await page.answer(page.sent[2]!, zoneOp("feed", "3"));
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(3);
    expect(page.aborted()).toEqual([false, false, false]);
  });

  it("reach a zone their GET passes by for a part an action wrote in it", async () => {
    const wall = (outer: string, inner: string): string =>
      outer + zoneHtml("inner", inner);
    page.show(zoneHtml("wall", wall("w0", "<p>i0</p>")));
    await page.refresh("wall");
    const row = "<b>row</b>";
    await page.act({ op: "append", target: { zone: "inner" }, html: row });
    await page.answer(page.sent[0]!, zoneOp("wall", wall("w1", "<p>i1</p>")));
    expect(page.text("wall")).toBe("w1i0row");
    expect(page.gets().slice(2)).toEqual(["GET /feed/ inner"]);
    await page.answer(page.last(), zoneOp("inner", `<p>i1</p>${row}`));
    expect(page.text("wall")).toBe("w1i1row");
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(3);
  });

  it.each<[string, (body: string) => string]>([
    ["right inside theirs", (body) => body],
    ["two levels in", (body) => zoneHtml("mid", body)],
  ])("reach a zone %s that an older reply wrote", async (_name, wrap) => {
    const outer = (html: string): string => wrap(zoneHtml("inner", html));
    page.show(zoneHtml("outer", outer("0")));
    page.send(null);
    await page.refresh("outer");
    await page.answer(page.sent[0]!, zoneOp("inner", "saved"));
    await page.answer(page.sent[1]!, zoneOp("outer", outer("1")));
    expect(page.gets().slice(2)).toEqual(["GET /feed/ inner"]);
  });

  it("outlive an answer around that is asked for ahead of the last of them", async () => {
    const outer = (html: string): string => zoneHtml("inner", html);
    page.show(zoneHtml("outer", outer("0")));
    page.send(null);
    await page.refresh("outer");
    await page.answer(page.sent[0]!, zoneOp("inner", "saved"));
    void page.partial.fetch({ url: "/feed/?q=1", zone: "inner", turn: "zone" });
    await flush();
    await page.refresh("inner");
    await page.answer(page.sent[1]!, zoneOp("outer", outer("1")));
    await page.answer(page.sent[2]!, zoneOp("inner", "found"));
    expect(page.gets().slice(3)).toEqual(["GET /feed/ inner"]);
  });

  it("are paid inside a zone whose GET the server refuses", async () => {
    page.show(zoneHtml("outer", zoneHtml("inner", "0")));
    void page.partial.fetch({ url: "/feed/?q=1", zone: "inner", turn: "zone" });
    await flush();
    await page.refresh("inner");
    await page.refresh("outer");
    await page.sent[1]!.reply(404, "no", HTML);
    await page.sent[0]!.reply(500, "boom", HTML);
    await page.clock.advance(AGES);
    expect(page.gets()).toEqual(["GET /feed/?q=1 inner", "GET /feed/ outer"]);
  });

  it("name a zone once however many elements show it", async () => {
    page.show(zoneHtml("feed", "0") + zoneHtml("feed", "0"));
    await page.refresh("feed");
    expect(page.gets()).toEqual(["GET /feed/ feed"]);
  });

  it("share a GET among the zones no other one of it holds back", async () => {
    const box = (body: string): string => `<x-box>${body}</x-box>`;
    const mid = zoneHtml("mid", zoneHtml("in", ""));
    page.show(zoneHtml("wall", box(mid) + box(zoneHtml("a", "")) + zoneHtml("b", "")));
    await page.refresh("wall,mid,in,a,b");
    expect(page.gets()).toEqual(["GET /feed/ wall,b", "GET /feed/ mid,in,a"]);
  });

  // The server answers a zone inside another one it was asked for with that one alone.
  it.each<[string, string, string[]]>([
    ["a kept node", "<p data-next-keep>", ["GET /feed/ wall", "GET /feed/ inner"]],
    ["a custom element", "<x-box>", ["GET /feed/ wall", "GET /feed/ inner"]],
    ["any other", "<p>", ["GET /feed/ wall,inner"]],
  ])("write a zone in %s of another one", async (_name, tag, gets) => {
    const poll = 'data-next-poll="5000"';
    const host = document.createElement("template");
    host.innerHTML = tag;
    host.content.firstElementChild!.innerHTML = `<i data-next-zone="inner" ${poll}></i>`;
    page.show(zoneHtml("wall", host.innerHTML, poll));
    await page.refresh("wall,inner");
    expect(page.gets().sort()).toEqual([...gets].sort());
    for (const held of [...page.sent]) await held.answer();
    await page.clock.advance(5_000);
    expect(page.gets().slice(gets.length).sort()).toEqual([...gets].sort());
  });

  const LATER = { ...HTML, "Retry-After": "1" };
  it.each<[string, number, (held: HeldRequest) => unknown]>([
    ["a 500", 500, (held) => held.reply(500, "boom", HTML)],
    ["the network", 500, (held) => held.fail(new TypeError("offline"))],
    ["a body no parser reads", 500, (held) => held.reply(200, "{")],
    ["a 429", 1_500, (held) => held.reply(429, "", LATER)],
    ["a 503", 1_500, (held) => held.reply(503, "", LATER)],
    [
      "an abort of nobody",
      500,
      (held) => held.fail(new DOMException("", "AbortError")),
    ],
  ])("go out again after a pause once %s lost their GET", async (_name, pause, end) => {
    vi.spyOn(Math, "random").mockReturnValue(0);
    page.show(zoneHtml("feed", "old"));
    await page.refresh("feed");
    await end(page.sent[0]!);
    await page.clock.advance(pause - 1);
    expect(page.sent).toHaveLength(1);
    await page.clock.advance(1);
    expect(page.sent).toHaveLength(2);
    await page.answer(page.sent[1]!, zoneOp("feed", "new"));
    expect(page.text("feed")).toBe("new");
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(2);
    expect(page.loads).toEqual([]);
  });

  it.each(["partial:error", "partial:settled"])(
    "go out again no sooner for a listener of %s that asks at once",
    async (event) => {
      const again = (): void => page.partial.refresh("feed");
      page.show(zoneHtml("feed", "old"));
      await page.refresh("feed");
      document.addEventListener(event, again);
      await page.sent[0]!.reply(500, "boom", HTML);
      await page.clock.advance(499);
      document.removeEventListener(event, again);
      expect(page.sent).toHaveLength(1);
      await page.clock.advance(501);
      expect(page.sent).toHaveLength(2);
    },
  );

  it("go out again after a GET that never answered", async () => {
    page.show(zoneHtml("feed", "old"));
    await page.refresh("feed");
    await page.clock.advance(30_000);
    expect(page.sent).toHaveLength(1);
    await page.clock.advance(1_000);
    expect(page.gets()).toEqual(["GET /feed/ feed", "GET /feed/ feed"]);
    expect(page.details("partial:error").map(({ kind }) => kind)).toEqual(["timeout"]);
  });

  it("wait longer after each failure and for nothing on a hidden tab", async () => {
    page.show(zoneHtml("feed", "old"));
    await page.refresh("feed");
    let asked = 0;
    const end = page.clock.now() + 3_600_000;
    while (page.clock.now() < end) {
      if (page.sent.length > asked) {
        asked = page.sent.length;
        await page.last().reply(500, "boom", HTML);
      }
      await page.clock.advance(10_000);
    }
    expect(asked).toBeGreaterThan(12);
    expect(asked).toBeLessThan(40);
    const { length } = page.sent;
    page.visibility.setHidden(true);
    await page.clock.advance(3_600_000);
    expect(page.sent).toHaveLength(length);
    page.visibility.setHidden(false);
    await flush();
    expect(page.sent).toHaveLength(length + 1);
  });

  it("wait out the pause of a failure whatever refreshes come meanwhile", async () => {
    page.show(zoneHtml("feed", "old"));
    await page.refresh("feed");
    await failing(5, () => page.refresh("feed"));
    await page.last().reply(500, "boom", HTML);
    await page.refresh("feed");
    await page.clock.advance(10_000);
    expect(page.sent).toHaveLength(6);
  });

  it("wait out no pause of a tick that failed before them", async () => {
    page.show(zoneHtml("feed", "0", 'data-next-poll="5000"'));
    await page.clock.advance(5_000);
    await page.sent[0]!.reply(500, "boom", HTML);
    await page.refresh("feed");
    expect(page.gets()).toEqual(["GET /feed/ feed", "GET /feed/ feed"]);
  });

  it("start the pause anew once an answer landed", async () => {
    page.show(zoneHtml("feed", "old"));
    await page.refresh("feed");
    await failing(7);
    await page.answer(page.last(), zoneOp("feed", "new"));
    await page.refresh("feed");
    await page.last().reply(500, "boom", HTML);
    await page.clock.advance(1_000);
    expect(page.sent).toHaveLength(10);
  });

  it("wait out one pause for every zone of a failed GET and go together", async () => {
    page.show(zoneHtml("a", "0") + zoneHtml("b", "0") + zoneHtml("c", "0"));
    await page.refresh("a,b,c");
    await page.sent[0]!.reply(500, "boom", HTML);
    await page.clock.advance(499);
    expect(page.sent).toHaveLength(1);
    await page.clock.advance(501);
    expect(page.gets()).toEqual(["GET /feed/ a,b,c", "GET /feed/ a,b,c"]);
    await failing(3);
    expect(page.gets().slice(2)).toEqual(Array(3).fill("GET /feed/ a,b,c"));
  });

  it("read the page no more once each of them is paid", async () => {
    page.show(zoneHtml("feed", "0") + '<p id="t">0</p>');
    await page.refresh("feed");
    await page.answer(page.sent[0]!, zoneOp("feed", "1"));
    await page.clock.advance(AGES);
    const read = vi.spyOn(document, "querySelectorAll");
    const op = { op: "morph", target: { css: "#t" }, html: '<p id="t">1</p>' };
    page.partial.apply({ version: "", ops: [op] });
    await page.clock.advance(1);
    expect(read).not.toHaveBeenCalledWith("[data-next-zone]");
  });

  it("keep the latest names of zones the page lacks and no endless list", async () => {
    page.show(zoneHtml("feed", "0"));
    for (let order = 0; order < 100; order += 1) await page.refresh(`order-${order}`);
    await page.refresh("order-0");
    await page.refresh("order-100");
    const html = zoneHtml("order-0", "") + zoneHtml("order-1", "");
    const op = { op: "append", target: { zone: "feed" }, html };
    page.partial.apply({ version: "", ops: [op] });
    await flush();
    expect(page.gets()).toEqual(["GET /feed/ order-0"]);
  });

  it("carry no pause of a failure over the answer another request brought", async () => {
    page.show(zoneHtml("feed", "old") + filterHtml("feed"));
    await page.refresh("feed");
    for (let i = 0; i < 8; i += 1) {
      await page.last().reply(500, "boom", HTML);
      await page.clock.advance(300_000);
    }
    await page.last().reply(500, "boom", HTML);
    await page.filter();
    await page.answer(page.last(), zoneOp("feed", "pears"));
    const before = page.sent.length;
    await page.refresh("feed");
    expect(page.sent).toHaveLength(before + 1);
  });

  it("are asked for with one GET once a hidden tab shows", async () => {
    page.show(zoneHtml("a", "0") + zoneHtml("b", "0"));
    page.visibility.setHidden(true);
    await page.refresh("a");
    await page.refresh("b");
    await page.clock.advance(60_000);
    expect(page.sent).toHaveLength(0);
    page.visibility.setHidden(false);
    await flush();
    expect(page.gets()).toEqual(["GET /feed/ a,b"]);
  });

  it("send nothing from a tab that hid while its server sheds", async () => {
    page.show(zoneHtml("feed", "0") + zoneHtml("list", "x"));
    void page.partial.fetch({ url: "/feed/", zone: "list" });
    await flush();
    await page.sent[0]!.reply(503, "", { ...HTML, "Retry-After": "10" });
    await page.refresh("feed");
    page.visibility.setHidden(true);
    await page.clock.advance(20_000);
    expect(page.sent).toHaveLength(1);
    page.visibility.setHidden(false);
    await flush();
    expect(page.gets().slice(1)).toEqual(["GET /feed/ feed"]);
  });

  it.each([400, 403, 404])("are asked for no more after a %i", async (status) => {
    page.show(zoneHtml("feed", "old", 'data-next-poll="5000"'));
    await page.refresh("feed");
    await page.sent[0]!.reply(status, "no", HTML);
    await page.clock.advance(4_000);
    expect(page.sent).toHaveLength(1);
    await page.clock.advance(1_500);
    expect(page.sent).toHaveLength(2);
    await page.sent[1]!.reply(status, "no", HTML);
    expect(page.loads).toEqual([]);
    expect(page.details("partial:error").map((error) => error.status)).toEqual([
      status,
      status,
    ]);
    expect(document.querySelector("div")!.getAttribute("data-next-error")).toBe(
      "error",
    );
  });

  it("are asked for no more by an answer that leaves them out", async () => {
    page.show(zoneHtml("feed", "0"));
    await page.refresh("feed");
    await page.answer(page.sent[0]!);
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(1);
  });

  it.each<[string, (held: HeldRequest) => unknown]>([
    ["a 409", (held) => held.reply(409, "", HTML)],
    ["a page in place of an envelope", (held) => held.reply(200, "login", HTML)],
    ["a visit", (held) => held.answer({ op: "visit", href: "/login/" })],
  ])("are paid by the page %s loads, however late it comes", async (_name, end) => {
    page.show(zoneHtml("a", "0") + zoneHtml("b", "0"));
    page.send(null);
    await flush();
    await page.refresh("a");
    await page.refresh("b");
    await end(page.sent[1]!);
    await end(page.sent[2]!);
    await page.clock.advance(20_000);
    expect(page.sent).toHaveLength(3);
    expect(page.loads).toEqual([]);
    await page.sent[0]!.reply(204);
    await page.clock.advance(1);
    expect(page.loads).toHaveLength(1);
    await page.refresh("a");
    await end(page.last());
    await page.clock.advance(5_000);
    expect(page.sent).toHaveLength(4);
  });

  it("wait for a filter of the visitor, then follow it to its address", async () => {
    page.show(zoneHtml("feed", "all") + filterHtml("feed"));
    await page.filter();
    for (let i = 0; i < 3; i += 1) await page.refresh("feed");
    expect(page.sent).toHaveLength(1);
    await page.answer(page.sent[0]!, zoneOp("feed", "pears"));
    expect(page.text("feed")).toBe("pears");
    expect(page.gets().slice(1)).toEqual(["GET /feed/?q=pear feed"]);
  });

  it("stay owed while the filter that took their GET fails", async () => {
    page.show(zoneHtml("feed", "old") + filterHtml("feed"));
    await page.refresh("feed");
    await page.filter();
    expect(page.aborted()).toEqual([true, false]);
    await page.sent[1]!.reply(500, "boom", HTML);
    await page.clock.advance(1);
    expect(page.gets().slice(2)).toEqual(["GET /feed/?q=pear feed"]);
  });

  it("are paid by a filter that lands", async () => {
    page.show(zoneHtml("feed", "old") + filterHtml("feed"));
    await page.refresh("feed");
    await page.filter();
    await page.answer(page.sent[1]!, zoneOp("feed", "pears"));
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(2);
  });

  it("stay owed past a filter the server refuses, which asked another address", async () => {
    page.show(zoneHtml("feed", "old"));
    await page.refresh("feed");
    const url = "/feed/?q=bad";
    void page.partial.fetch({ url, zone: "feed", turn: "zone", navigate: false });
    await flush();
    await page.sent[1]!.reply(400, "no", HTML);
    await page.clock.advance(1);
    expect(page.gets().slice(2)).toEqual(["GET /feed/ feed"]);
    await page.answer(page.last(), zoneOp("feed", "new"));
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(3);
  });

  it("stay owed past a reply that names their zone and leaves it out", async () => {
    page.show(zoneHtml("feed", "0"));
    await page.refresh("feed");
    page.send("feed");
    await flush();
    await page.answer(page.sent[1]!, { op: "event", name: "saved", detail: {} });
    await page.sent[0]!.reply(500, "boom", HTML);
    await page.clock.advance(1_000);
    expect(page.gets().slice(2)).toEqual(["GET /feed/ feed"]);
  });

  it("end the older poll of a zone inside the one they write", async () => {
    const inner = (body: string): string =>
      `x${zoneHtml("inner", body, 'data-next-poll="5000"')}`;
    page.show(zoneHtml("outer", inner("0")));
    await page.clock.advance(5_000);
    await page.refresh("outer");
    expect(page.gets()).toEqual(["GET /feed/ inner", "GET /feed/ outer"]);
    await page.answer(page.sent[1]!, zoneOp("outer", inner("new")));
    expect(page.aborted()).toEqual([true, false]);
    expect(page.text("inner")).toBe("new");
  });

  it("follow a filter inside them that was asked for before the refresh", async () => {
    page.show(zoneHtml("outer", `x${zoneHtml("inner", "0")}`));
    void page.partial.fetch({ url: "/feed/?q=1", zone: "inner", turn: "zone" });
    await flush();
    await page.refresh("outer");
    await page.answer(page.sent[1]!, zoneOp("outer", `x${zoneHtml("inner", "1")}`));
    await page.answer(page.sent[0]!, zoneOp("inner", "older"));
    expect(page.gets().slice(2)).toEqual(["GET /feed/ inner"]);
  });

  it("ask again for a zone their GET lost, though the one around it was kept", async () => {
    page.show(zoneHtml("outer", `x${zoneHtml("inner", "0")}`));
    page.send("inner");
    await flush();
    await page.refresh("outer,inner");
    page.visibility.setHidden(true);
    await page.answer(page.sent[0]!, zoneOp("inner", "older"));
    await page.answer(page.sent[1]!, zoneOp("outer", `x${zoneHtml("inner", "1")}`));
    page.visibility.setHidden(false);
    await flush();
    expect(page.gets().slice(2)).toEqual(["GET /feed/ inner"]);
  });

  it.each([
    ["a custom element", (body: string) => `<x-tabs>${body}</x-tabs>`],
    ["a kept node", (body: string) => `<div id="k" data-next-keep>${body}</div>`],
  ])("go on for a zone in %s, which no render around it reaches", async (_n, host) => {
    const outer = (n: number): string => `${n}${host(zoneHtml("inner", `i${n}`))}`;
    page.show(zoneHtml("outer", outer(0)));
    await page.refresh("inner");
    void page.partial.fetch({ url: "/feed/", zone: "outer", background: true });
    await flush();
    await page.answer(page.sent[1]!, zoneOp("outer", outer(1)));
    expect(page.aborted()).toEqual([false, false]);
    expect(page.text("outer")).toBe("1i0");
    await page.answer(page.sent[0]!, zoneOp("inner", "i1"));
    expect(page.text("inner")).toBe("i1");
    await page.refresh("outer");
    await page.answer(page.sent[2]!, zoneOp("outer", outer(2)));
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(3);
  });

  it("ask for no zone in a kept node of the one refreshed", async () => {
    const wall = (rows: string): string =>
      `<p>${rows}</p><div id="k" data-next-keep>${zoneHtml("kept", "all")}</div>`;
    page.show(zoneHtml("wall", wall("0")));
    void page.partial.fetch({ url: "/feed/?q=1", zone: "kept", turn: "zone" });
    await flush();
    await page.answer(page.sent[0]!, zoneOp("kept", "found"));
    for (const rows of ["1", "2"]) {
      await page.refresh("wall");
      await page.answer(page.last(), zoneOp("wall", wall(rows)));
    }
    await page.clock.advance(AGES);
    expect(page.gets().slice(1)).toEqual(["GET /feed/ wall", "GET /feed/ wall"]);
    expect(page.text("kept")).toBe("found");
  });

  it("wait out an overload past whatever lands meanwhile", async () => {
    vi.spyOn(Math, "random").mockReturnValue(0);
    page.show(zoneHtml("a", "a") + zoneHtml("b", "b"));
    await page.refresh("b");
    await page.answer(page.sent[0]!, zoneOp("b", "b1"));
    void page.partial.fetch({ url: "/feed/", zone: "a" });
    await flush();
    await page.last().reply(503, "", { ...HTML, "Retry-After": "5" });
    // A tick waits in its queue, and a refresh of the same zone waits for the tick.
    void page.partial.fetch({ url: "/feed/", zone: "b", background: true });
    await page.refresh("b");
    void page.partial.fetch({ url: "/feed/?q=1", zone: "a" });
    await flush();
    await page.answer(page.last(), zoneOp("a", "a1"));
    expect(page.sent).toHaveLength(3);
    await page.clock.advance(5_500);
    expect(page.gets().slice(3)).toEqual(["GET /feed/ b"]);
    // It left past the refresh, so its answer pays it.
    await page.answer(page.last(), zoneOp("b", "b2"));
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(4);
  });

  it("are paid by the content a layer was opened with", async () => {
    page.show(zoneHtml("note", "old"));
    await page.refresh("note");
    await page.answer(page.sent[0]!, zoneOp("note", "new"));
    const ops = [{ op: "layer.open", zone: "note" }, zoneOp("note", "pushed")];
    page.partial.apply({ version: "", ops });
    await flush();
    await page.clock.advance(AGES);
    expect(document.querySelector("dialog")!.textContent).toBe("pushed");
    expect(page.sent).toHaveLength(1);
  });

  it("go without the one another request holds, which follows alone", async () => {
    page.show(zoneHtml("a", "0") + zoneHtml("b", "0") + zoneHtml("c", "0"));
    void page.partial.fetch({ url: "/feed/?q=1", zone: "a", turn: "zone" });
    await flush();
    await page.refresh("a,b,c");
    expect(page.gets()).toEqual(["GET /feed/?q=1 a", "GET /feed/ b,c"]);
    await page.answer(page.sent[1]!, zoneOp("b", "1"), zoneOp("c", "1"));
    expect(page.sent).toHaveLength(2);
    await page.answer(page.sent[0]!, zoneOp("a", "q"));
    expect(page.gets().slice(2)).toEqual(["GET /feed/ a"]);
  });

  it("hold back no other zone while one is slow", async () => {
    page.show(zoneHtml("a", "0") + zoneHtml("b", "0"));
    await page.refresh("a");
    await page.refresh("b");
    expect(page.gets()).toEqual(["GET /feed/ a", "GET /feed/ b"]);
  });

  it("are paid by the answer of the zone around them", async () => {
    page.show(zoneHtml("outer", `x${zoneHtml("inner", "0")}`));
    await page.refresh("outer,inner");
    await page.refresh("outer");
    await page.answer(
      page.sent[0]!,
      zoneOp("outer", `x${zoneHtml("inner", "1")}`),
      zoneOp("inner", "1"),
    );
    await page.answer(page.sent[1]!, zoneOp("outer", `x${zoneHtml("inner", "2")}`));
    await page.clock.advance(AGES);
    expect(page.gets()).toEqual(["GET /feed/ outer,inner", "GET /feed/ outer"]);
  });

  it("stay owed in a kept node, which the answer around it passes over", async () => {
    const kept = `<div id="k" data-next-keep>${zoneHtml("inner", "0")}</div>`;
    page.show(zoneHtml("outer", kept));
    await page.refresh("inner");
    await page.sent[0]!.reply(500, "boom", HTML);
    void page.partial.fetch({ url: "/feed/", zone: "outer" });
    await flush();
    await page.answer(page.sent[1]!, zoneOp("outer", kept));
    await page.clock.advance(1_000);
    expect(page.gets().slice(2)).toEqual(["GET /feed/ inner"]);
  });

  it("follow a zone that left only as far as an older render of it", async () => {
    page.show(zoneHtml("feed", "0") + zoneHtml("list", "x"));
    await page.refresh("feed", 1000);
    await page.answer(page.sent[0]!, zoneOp("feed", "1"));
    void page.partial.fetch({ url: "/feed/?all", zone: "list", turn: "zone" });
    await flush();
    await page.refresh("feed", 1000);
    document.querySelector('[data-next-zone="feed"]')!.remove();
    await page.clock.advance(5_000);
    expect(page.sent).toHaveLength(2);
    await page.answer(page.sent[1]!, zoneOp("list", zoneHtml("feed", "older")));
    expect(page.gets().slice(2)).toEqual(["GET /feed/ feed"]);
    void page.partial.fetch({ url: "/feed/?all", zone: "list", turn: "zone" });
    await flush();
    await page.answer(page.sent[2]!, zoneOp("feed", "new"));
    document.querySelector('[data-next-zone="feed"]')!.remove();
    await page.answer(page.sent[3]!, zoneOp("list", zoneHtml("feed", "newer")));
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(4);
  });

  it("are asked for by each of two layers of one address", async () => {
    page.show(zoneHtml("feed", "page"));
    void page.partial.layers.open(null, "/feed/", "feed");
    await flush();
    await page.answer(page.sent[0]!, zoneOp("feed", "layer"));
    await page.refresh("feed");
    expect(page.gets().slice(1)).toEqual(["GET /feed/ feed", "GET /feed/ feed"]);
    await page.sent[1]!.reply(500, "boom", HTML);
    await page.answer(page.sent[2]!, zoneOp("feed", "fresh"));
    await page.clock.advance(400);
    expect(page.sent).toHaveLength(3);
    await page.clock.advance(1_000);
    expect(page.gets().slice(3)).toEqual(["GET /feed/ feed"]);
  });

  it("wait for the body of a layer on its way, then ask over it", async () => {
    page.show("");
    void page.partial.layers.open(null, "/photo/", "photo");
    await flush();
    await page.refresh("photo");
    expect(page.sent).toHaveLength(1);
    await page.answer(page.sent[0]!, zoneOp("photo", "older"));
    expect(page.gets().slice(1)).toEqual(["GET /photo/ photo"]);
  });

  it("are asked for again once a layer takes a body prefetched before them", async () => {
    page.show("");
    const prefetched = page.kernel.exchange("/photo/", {
      signal: new AbortController().signal,
      kind: "prefetch",
    });
    await flush();
    await page.sent[0]!.answer(zoneOp("photo", "older"));
    const body = await prefetched;
    page.kernel.serve("take", () => () => Promise.resolve(body));
    await page.refresh("photo");
    void page.partial.layers.open(null, "/photo/", "photo");
    await flush();
    await page.clock.advance(1);
    expect(page.text("photo")).toBe("older");
    expect(page.gets().slice(1)).toEqual(["GET /photo/ photo"]);
  });

  it.each(["morph", "replace"])(
    "never follow markup a push brings by %s",
    async (op) => {
      page.show(zoneHtml("feed", "0"));
      const push = async (body: string): Promise<void> => {
        page.partial.apply({ version: "", ops: [{ ...zoneOp("feed", body), op }] });
        await page.clock.advance(1);
      };
      await page.refresh("feed");
      await page.answer(page.sent[0]!, zoneOp("feed", "1"));
      for (let i = 0; i < 5; i += 1) await push(`${i}`);
      await page.refresh("feed");
      await page.sent[1]!.reply(404, "no", HTML);
      for (let i = 5; i < 10; i += 1) await push(`${i}`);
      expect(page.sent).toHaveLength(2);
      expect(page.text("feed")).toBe("9");
    },
  );

  describe("beside a stream", () => {
    const patch = (data: unknown): string => sse("patch", data);
    const component = (id: string): string =>
      `<div id="${id}" data-next-boundary="${id}" data-next-state="loading">Loading</div>`;
    let push: (text: string) => Promise<void>;
    let streamed: AbortSignal[];

    // Stream the answer of the first request by this method, every other one held.
    let streams: string;
    beforeEach(() => {
      streams = "GET";
      const encoder = new TextEncoder();
      const body = new ReadableStream<Uint8Array>({
        start(control) {
          push = async (text) => {
            control.enqueue(encoder.encode(text));
            await flush();
            painter.paint();
            await page.clock.advance(1);
          };
        },
      });
      const painter = manualFrames();
      streamed = [];
      page.partial._reset();
      page = livePage(
        {
          fetch: (url, init) => {
            if (streamed.length || init.method !== streams)
              return heldFetch(page.sent)(url, init);
            streamed.push(init.signal!);
            const headers = { "content-type": "text/event-stream" };
            return Promise.resolve(new Response(body, { headers }));
          },
        },
        { context: () => ({ $stream: true }) },
      );
      createReader(page.kernel);
    });

    afterEach(() => vi.unstubAllGlobals());

    it("go past one that shows its page, and a tick waits for its end", async () => {
      page.show(zoneHtml("feed", "0", 'data-next-poll="5000"'));
      await page.refresh("feed");
      const [first, second] = [component("s-1"), component("s-2")];
      const attrs = 'data-next-poll="5000"';
      await push(
        HELLO +
          patch({
            e: { version: "", ops: [zoneOp("feed", `1${first}${second}`, attrs)] },
          }),
      );
      await page.clock.advance(6_000);
      expect(page.sent).toHaveLength(0);
      await page.refresh("feed");
      expect(page.gets()).toEqual(["GET /feed/ feed"]);
      await push(patch(fill("s-1", "done")));
      expect(page.text("feed")).toBe("1doneLoading");
      expect(streamed[0]!.aborted).toBe(false);
      await page.answer(page.sent[0]!, zoneOp("feed", "2", attrs));
      expect(page.text("feed")).toBe("2");
      expect(streamed[0]!.aborted).toBe(true);
    });

    const opened = async (body: string): Promise<void> => {
      await page.refresh("feed");
      await push(HELLO + patch({ e: { version: "", ops: [zoneOp("feed", body)] } }));
    };

    it("leave one that shows its page to a batch, and end it for a filter", async () => {
      page.show(zoneHtml("feed", "0"));
      await opened(component("s-1"));
      const headers = { "X-Next-Merge": "append" };
      void page.partial.fetch({ url: "/feed/?page=2", zone: "feed", headers });
      await flush();
      const row = { op: "append", target: { zone: "feed" }, html: "<p>row</p>" };
      await page.answer(page.sent[0]!, row);
      await push(patch(fill("s-1", "done")));
      expect(page.text("feed")).toBe("donerow");
      expect(streamed[0]!.aborted).toBe(false);
      void page.partial.fetch({ url: "/feed/?q=a", zone: "feed", turn: "zone" });
      await flush();
      expect(streamed[0]!.aborted).toBe(true);
    });

    it("end one of a filter that shows its page as they land", async () => {
      page.show(zoneHtml("feed", "0"));
      void page.partial.fetch({ url: "/feed/?q=a", zone: "feed", turn: "zone" });
      const ops = [zoneOp("feed", component("s-1"))];
      await push(HELLO + patch({ e: { version: "", ops } }));
      await page.refresh("feed");
      expect(streamed[0]!.aborted).toBe(false);
      await page.answer(page.sent[0]!, zoneOp("feed", "new"));
      expect(streamed[0]!.aborted).toBe(true);
      expect(document.querySelector("[aria-busy]")).toBeNull();
      expect(page.text("feed")).toBe("new");
    });

    it("leave one filling its page as an action changes a part of the zone", async () => {
      page.show(zoneHtml("feed", "0"));
      await opened(`<p id="r1">1</p>${component("s-1")}`);
      await page.act({ op: "morph", target: { css: "#r1" }, html: '<p id="r1">!</p>' });
      await push(patch(fill("s-1", "done")));
      expect(page.text("feed")).toBe("!done");
      expect(page.sent).toHaveLength(1);
    });

    it("are owed past the end of one older than a reply lowered them to", async () => {
      page.show(zoneHtml("feed", '<b id="n">0</b>'));
      page.send(null);
      await opened('<b id="n">new</b>');
      await page.answer(page.sent[0]!, {
        op: "inner",
        target: { css: "#n" },
        html: "old",
      });
      await push(sse("end", {}));
      await page.clock.advance(1);
      expect(page.gets().slice(1)).toEqual(["GET /feed/ feed"]);
    });

    it("are owed past the end of a filter that streams into a hidden tab", async () => {
      page.show(zoneHtml("feed", "0"));
      page.visibility.setHidden(true);
      page.send();
      await page.refresh("feed");
      void page.partial.fetch({ url: "/feed/?q=a", zone: "feed", turn: "zone" });
      await flush();
      await push(HELLO + patch({ e: { version: "", ops: [zoneOp("feed", "new")] } }));
      await page.answer(page.sent[0]!, zoneOp("feed", "old"));
      await push(sse("end", {}));
      page.visibility.setHidden(false);
      await page.clock.advance(1);
      expect(page.gets().slice(1)).toEqual(["GET /feed/ feed"]);
    });

    it("end one as an action writes the whole zone", async () => {
      page.show(zoneHtml("feed", "0"));
      await opened(component("s-1"));
      await page.act(zoneOp("feed", "mine"));
      expect(streamed[0]!.aborted).toBe(true);
      await page.clock.advance(AGES);
      expect(page.sent).toHaveLength(1);
    });

    it("are polled beside the reply of an action that streams", async () => {
      streams = "POST";
      const attrs = 'data-next-poll="5000"';
      page.show(zoneHtml("feed", "0", attrs));
      page.send();
      await flush();
      const ops = [zoneOp("feed", component("s-1"), attrs)];
      await push(HELLO + patch({ e: { version: "", ops } }));
      expect(page.text("feed")).toBe("Loading");
      await page.clock.advance(5_000);
      expect(page.gets()).toEqual(["GET /feed/ feed"]);
    });

    it("leave a filter to what the reply of a later action streams", async () => {
      streams = "POST";
      page.show(zoneHtml("feed", "0") + zoneHtml("cart", "0"));
      void page.partial.fetch({ url: "/feed/?q=a", zone: "cart", turn: "zone" });
      page.send();
      await flush();
      const ops = [zoneOp("feed", component("s-1"))];
      await push(HELLO + patch({ e: { version: "", ops } }));
      await push(patch(fill("s-1", zoneHtml("cart", "mine"))));
      expect(page.text("feed")).toBe("mine");
      expect(page.aborted()).toEqual([false]);
    });

    it.each<[string, unknown]>([
      ["the zone", zoneOp("feed", "mine")],
      ["a part of it", { op: "inner", target: { css: "#r1" }, html: "mine" }],
    ])("leave a filter that streams to an older reply to %s", async (_name, op) => {
      page.show(zoneHtml("feed", "0"));
      page.send(null);
      const filter = { url: "/search/?q=a", zone: "feed", turn: "zone" } as const;
      void page.partial.fetch(filter);
      await flush();
      const ops = [zoneOp("feed", `<p id="r1">1</p>${component("s-1")}`)];
      await push(HELLO + patch({ e: { version: "", ops } }));
      await page.answer(page.sent[0]!, op);
      await page.clock.advance(1);
      expect(streamed[0]!.aborted).toBe(false);
      expect(page.sent).toHaveLength(1);
    });

    it("go past the body of a layer that streams, which its close still ends", async () => {
      page.show("");
      void page.partial.layers.open(null, "/photo/", "photo");
      await flush();
      await page.refresh("photo");
      const ops = [zoneOp("photo", component("s-1"))];
      await push(HELLO + patch({ e: { version: "", ops } }));
      await page.refresh("photo");
      expect(page.gets()).toEqual(["GET /photo/ photo"]);
      expect(streamed[0]!.aborted).toBe(false);
      page.partial.layers.close({ dismiss: true });
      expect(page.aborted()).toEqual([true]);
      expect(streamed[0]!.aborted).toBe(true);
    });

    it("end with the stream beside them once a filter takes the zone", async () => {
      page.show(zoneHtml("feed", "0"));
      await opened(component("s-1"));
      await page.refresh("feed");
      void page.partial.fetch({ url: "/feed/?q=a", zone: "feed", turn: "zone" });
      await flush();
      expect(page.aborted()).toEqual([true, false]);
      expect(streamed[0]!.aborted).toBe(true);
    });

    it("leave a tick the zone a filter took from a stream of two", async () => {
      const attrs = 'data-next-poll="5000"';
      page.show(zoneHtml("feed", "0", attrs) + zoneHtml("side", "0"));
      await page.refresh("feed,side");
      const ops = [zoneOp("feed", "1", attrs), zoneOp("side", component("s-1"))];
      await push(HELLO + patch({ e: { version: "", ops } }));
      void page.partial.fetch({ url: "/feed/?q=a", zone: "feed", turn: "zone" });
      await flush();
      await page.answer(page.sent[0]!, zoneOp("feed", "2", attrs));
      await page.clock.advance(5_000);
      expect(page.gets().slice(1)).toEqual(["GET /feed/ feed"]);
      expect(streamed[0]!.aborted).toBe(false);
      await push(patch(fill("s-1", "done")));
      expect(page.text("side")).toBe("done");
    });

    it("leave a filter the rest of its fills beside a zone an action wrote", async () => {
      page.show(zoneHtml("feed", `0${zoneHtml("inner", "0")}`));
      void page.partial.fetch({ url: "/feed/?q=a", zone: "feed", turn: "zone" });
      const body = `1${zoneHtml("inner", component("s-1"))}${component("s-2")}`;
      const ops = [zoneOp("feed", body)];
      await push(HELLO + patch({ e: { version: "", ops } }));
      await page.act(zoneOp("inner", "saved"));
      await push(patch(fill("s-1", "older")));
      await push(patch(fill("s-2", "rest")));
      expect(page.text("feed")).toBe("1savedrest");
    });

    it("lets a refresh land over the fills an action streams after it", async () => {
      streams = "POST";
      page.show(zoneHtml("feed", "0"));
      page.send(null);
      const ops = [zoneOp("feed", component("s-1"))];
      await push(HELLO + patch({ e: { version: "", ops } }));
      await page.refresh("feed");
      await page.answer(page.sent[0]!, zoneOp("feed", "newest"));
      await push(patch(fill("s-1", "older")));
      expect(page.text("feed")).toBe("newest");
      expect(document.querySelector("[data-next-busy]")).toBeNull();
    });

    it("wait for the first envelope of one", async () => {
      page.show(zoneHtml("feed", "0"));
      await page.refresh("feed");
      await page.refresh("feed");
      expect(page.sent).toHaveLength(0);
      await push(HELLO + patch({ e: { version: "", ops: [zoneOp("feed", "1")] } }));
      expect(page.gets()).toEqual(["GET /feed/ feed"]);
    });

    it("are paid by the component that brings them", async () => {
      page.show(zoneHtml("feed", "0"));
      await page.refresh("late");
      await opened(component("s-1"));
      await push(patch(fill("s-1", zoneHtml("late", "fresh"))));
      expect(page.text("late")).toBe("fresh");
      expect(page.sent).toHaveLength(0);
      await page.refresh("late");
      expect(page.gets()).toEqual(["GET /feed/ late"]);
    });
  });

  describe("inside a window", () => {
    it("share a GET, the first message sending at once and the last not lost", async () => {
      page.show(zoneHtml("feed", "0"));
      const leaves: number[] = [];
      const serve = async (body: string): Promise<void> => {
        if (page.sent.length === leaves.length) return;
        leaves.push(page.clock.now());
        await page.last().answer(zoneOp("feed", body));
      };
      for (let i = 0; i < 40; i += 1) {
        await page.refresh("feed", 1000);
        await serve(`${i}`);
        await page.clock.advance(100);
        await serve(`${i}`);
      }
      await page.clock.advance(AGES);
      expect(leaves).toEqual([0, 1000, 2000, 3000, 4000]);
    });

    it("go at once with a refresh that names none", async () => {
      page.show(zoneHtml("feed", "0"));
      await page.refresh("feed", 1000);
      await page.answer(page.sent[0]!, zoneOp("feed", "1"));
      await page.refresh("feed", 1000);
      expect(page.sent).toHaveLength(1);
      await page.refresh("feed");
      await page.refresh("feed", 1000);
      expect(page.sent).toHaveLength(2);
      await page.answer(page.sent[1]!, zoneOp("feed", "2"));
      await page.clock.advance(1_000);
      expect(page.sent).toHaveLength(3);
      await page.answer(page.sent[2]!, zoneOp("feed", "3"));
      await page.clock.advance(AGES);
      expect(page.sent).toHaveLength(3);
    });

    it("wait on one timer, and not past a plain refresh ahead of them", async () => {
      page.show(zoneHtml("feed", "0"));
      await page.refresh("feed", 5000);
      await page.refresh("feed");
      await page.refresh("feed", 5000);
      await page.answer(page.sent[0]!, zoneOp("feed", "1"));
      expect(page.sent).toHaveLength(2);
      await page.answer(page.sent[1]!, zoneOp("feed", "2"));
      await page.refresh("feed", 5000);
      const timers = page.clock.pending();
      for (let i = 0; i < 3; i += 1) await page.refresh("feed", 5000);
      expect(page.clock.pending()).toBe(timers);
      expect(page.sent).toHaveLength(2);
    });

    it("go out zone by zone as each window ends", async () => {
      page.show(zoneHtml("a", "0") + zoneHtml("b", "0"));
      await page.refresh("a,b");
      await page.answer(page.sent[0]!, zoneOp("a", "1"), zoneOp("b", "1"));
      await page.refresh("a", 1000);
      await page.refresh("b", 5000);
      await page.clock.advance(1_000);
      expect(page.gets().slice(1)).toEqual(["GET /feed/ a"]);
      await page.answer(page.sent[1]!, zoneOp("a", "2"));
      await page.clock.advance(4_000);
      expect(page.gets().slice(2)).toEqual(["GET /feed/ b"]);
    });

    it.each([0, -1000, NaN, null, "1000", [1000], true])(
      "that a payload spells %j have none",
      async (within) => {
        page.show(zoneHtml("feed", "0"));
        await page.refresh("feed", within);
        await page.answer(page.sent[0]!, zoneOp("feed", "1"));
        await page.refresh("feed", within);
        expect(page.sent).toHaveLength(2);
      },
    );

    it.each([Infinity, 1e300])("wait a day at most for %d", async (within) => {
      page.show(zoneHtml("feed", "0"));
      await page.refresh("feed", within);
      await page.answer(page.sent[0]!, zoneOp("feed", "1"));
      await page.refresh("feed", within);
      await page.clock.advance(86_399_000);
      expect(page.sent).toHaveLength(1);
      await page.clock.advance(1_000);
      expect(page.sent).toHaveLength(2);
    });
  });
});
