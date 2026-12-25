import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LinkLoader } from "./assets";
import { createDiagnostics } from "./diagnostics";
import { createPartial } from "./partial";
import type { PartialDeps, Runtime } from "./partial";
import {
  chunkModules,
  flush,
  manualPollClock,
  manualVisibility,
  memorySession,
  unloaded,
} from "./test-doubles";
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

  it("sends again over a GET still in flight, which a poll tick does not", async () => {
    document.body.innerHTML = '<div data-next-zone="a" data-next-poll="5000"></div>';
    runtime.partial.ready();
    let answer!: () => void;
    gate = new Promise((resolve) => (answer = resolve));
    for (let turn = 0; turn < 2; turn += 1) {
      apply(refresh("a"));
      await flush();
    }
    expect(calls).toEqual(["/feed/ a", "/feed/ a"]);
    // The poll timer is older than the deadline of the GET, so it fires over it.
    clock.tick();
    await flush();
    expect(calls).toHaveLength(2);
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
