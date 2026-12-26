import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createSse as buildSse } from "./sse";
import { createStream } from "./stream";
import type { Cursor, Transport, TransportSink } from "./stream";
import type {
  EventSourceAdapter,
  SourceControl,
  Sse,
  SseDeps,
  StreamMeta,
  VisibilityAdapter,
} from "./sse";
import {
  PlainWire,
  chunkModules,
  fireOf,
  flush,
  manualVisibility,
  patchesAt,
} from "./test-doubles";
import { createCsrf } from "./csrf";
import type { ApplyOptions, Envelope } from "./apply";
import { createPartial } from "./partial";
import type { Runtime } from "./partial";
import { CONTENT_TYPE, HEADER_REQUEST_ID, currentUrl } from "./protocol";
import type { Dispatch } from "./protocol";

const made: Sse[] = [];

// A stream observes the shared document until its reset, so each case drops its own.
function createSse({
  dispatch,
  ...deps
}: Omit<SseDeps, "fire" | "pageUrl"> &
  Partial<Pick<SseDeps, "pageUrl">> & { dispatch: Dispatch }): Sse {
  const sse = buildSse({
    pageUrl: () => currentUrl(document),
    ...deps,
    fire: fireOf(dispatch, deps.document),
  });
  made.push(sse);
  return sse;
}

afterEach(() => {
  for (const sse of made.splice(0)) sse._reset();
});

interface MockSource {
  url: string;
  message(data: string): void;
  error(fatal: boolean): void;
  open(): void;
  control(name: string, data: string): void;
  closed: boolean;
}

// A mock EventSource adapter the test drives directly, since jsdom lacks one.
function mockSource(): { adapter: EventSourceAdapter; opened: MockSource[] } {
  const opened: MockSource[] = [];
  const adapter: EventSourceAdapter = {
    open(url, onMessage, onError, onControl, onOpen): SourceControl {
      const handle: MockSource = {
        url,
        message: onMessage,
        error: onError,
        open: () => onOpen?.(),
        control: (name, data) => onControl?.(name, data),
        closed: false,
      };
      opened.push(handle);
      return {
        close() {
          handle.closed = true;
        },
      };
    },
  };
  return { adapter, opened };
}

function envelope(ops: unknown[], requestId?: string): string {
  const body: Record<string, unknown> = {
    version: "v1",
    ops,
    assets: [],
    form: null,
  };
  if (requestId !== undefined) body.request_id = requestId;
  return JSON.stringify(body);
}

function topicEnvelope(
  ops: unknown[],
  topic: string,
  seq: number,
  serverTime = 1000,
  epoch = "e",
): string {
  return JSON.stringify({
    version: "v1",
    ops,
    assets: [],
    form: null,
    topic,
    epoch,
    seq,
    server_time: serverTime,
  });
}

it("falls back to the platform seams and resets twice harmlessly", () => {
  const sse = createSse({
    apply: () => undefined,
    refresh: () => Promise.resolve(),
    dispatch: () => undefined,
  });
  expect(sse.size()).toBe(0);
  sse._reset();
  sse._reset();
  expect(sse.size()).toBe(0);
});

describe("createSse", () => {
  let applied: unknown[];
  // The names each call marked stale, joined by commas.
  let refreshed: string[];
  let dispatched: { event: string; detail: Record<string, unknown> }[];

  beforeEach(() => {
    document.body.innerHTML = "";
    applied = [];
    refreshed = [];
    dispatched = [];
  });

  function makeSse(
    source: EventSourceAdapter,
    visibility: VisibilityAdapter,
    over: {
      now?: () => number;
      pageUrl?: (el: Element) => string;
      release?: (current: boolean) => void;
    } = {},
  ) {
    return createSse({
      apply: (raw) => applied.push(raw),
      refresh: (names) => {
        refreshed.push(names);
        return Promise.resolve();
      },
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      document,
      source,
      visibility,
      ...(over.now !== undefined ? { now: over.now } : {}),
      ...(over.pageUrl !== undefined ? { pageUrl: over.pageUrl } : {}),
      ...(over.release !== undefined ? { release: over.release } : {}),
    });
  }

  it("supports the websocket factory without optional platform seams", () => {
    let passed: unknown;
    const stream = createSse({
      apply: () => undefined,
      refresh: () => Promise.resolve(),
      dispatch: () => undefined,
      useWebSocket: true,
      websocket: (deps) => {
        passed = deps;
        return {
          up: vi.fn(),
          http: vi.fn(),
          renew: vi.fn(),
          tag: vi.fn(),
          name: "ws",
          open: (_url, sink) => {
            sink.opened();
            return { close: () => undefined };
          },
        };
      },
    });
    expect(passed).toEqual({ fallback: expect.any(Object), origin: undefined });
    stream._reset();
  });

  it("scan opens one stream per data-next-stream container and applies events", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    expect(opened).toHaveLength(1);
    expect(opened[0]!.url).toBe("/stream/");
    opened[0]!.message(envelope([{ op: "refresh", zone: "poll" }]));
    expect(applied).toHaveLength(1);
  });

  it("scans data-next-stream and reports transport state", () => {
    document.body.innerHTML =
      '<div data-next-zone=""></div><div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.open();
    opened[0]!.open();
    expect(opened[0]!.url).toBe("/stream/");
    expect(
      dispatched.filter((event) => event.event === "next:stream-state").slice(-2),
    ).toEqual([
      {
        event: "next:stream-state",
        detail: { url: "/stream/", transport: "sse", state: "connecting" },
      },
      {
        event: "next:stream-state",
        detail: { url: "/stream/", transport: "sse", state: "open" },
      },
    ]);
  });

  it("opens no stream for a container removed before its scan ran", () => {
    const root = document.createElement("div");
    root.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    makeSse(adapter, manualVisibility()).scan(root);
    expect(opened).toEqual([]);
  });

  it.each<[string, (owner: Element, sse: Sse) => void, string[]]>([
    [
      "is morphed to another stream",
      (owner, sse) => {
        owner.setAttribute("data-next-stream", "/next/");
        sse.scan(document);
      },
      ["/next/"],
    ],
    [
      "leaves without its stream attribute",
      (owner) => {
        owner.removeAttribute("data-next-stream");
        owner.remove();
      },
      [],
    ],
  ])("closes the stream of a container that %s", async (_label, change, left) => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    change(document.body.firstElementChild!, sse);
    await Promise.resolve();
    expect(opened[0]!.closed).toBe(true);
    expect(opened.filter(({ closed }) => !closed).map(({ url }) => url)).toEqual(left);
    expect(sse.size()).toBe(left.length);
  });

  it("applies each event on behalf of the page the stream subscribed from", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><i data-next-zone="own"></i>' +
      '<dialog data-next-dialog="layer:1"><i data-next-zone="over"></i></dialog>';
    const { adapter, opened } = mockSource();
    const applications: ApplyOptions[] = [];
    let page = "/inbox/";
    const sse = createSse({
      apply: (_raw, options) => applications.push(options),
      refresh: () => Promise.resolve(),
      dispatch: () => undefined,
      document,
      source: adapter,
      visibility: manualVisibility(),
      pageUrl: () => page,
    });
    sse.scan(document);
    opened[0]!.message(envelope([{ op: "meta", title: "Inbox (3)" }]));
    // A filter rewrote the query of the page after the stream opened.
    page = "/inbox/?q=x";
    opened[0]!.message(topicEnvelope([], "room", 1));
    expect(applications.map(({ owner }) => owner)).toEqual(["/inbox/", "/inbox/?q=x"]);
    for (const { page: on, pages } of applications) {
      expect(on).toBe(document.body);
      expect(pages!.get("own")).toBe(document.body);
      expect(pages!.get("over")).toBeUndefined();
    }
    sse._reset();
  });

  it("scan opens a stream only once per url", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    sse.scan(document);
    expect(opened).toHaveLength(1);
    expect(sse.size()).toBe(1);
  });

  it("drops an event whose request_id is the client's own echo", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    sse.remember("r1");
    opened[0]!.message(envelope([{ op: "refresh", zone: "poll" }], "r1"));
    expect(applied).toHaveLength(0);
    opened[0]!.message(envelope([{ op: "refresh", zone: "poll" }], "r2"));
    expect(applied).toHaveLength(1);
  });

  it("tracks sequence before echo suppression and ignores duplicate frames", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({
        protocol: 2,
        server_time: 1000,
        topics: { room: { epoch: "e", seq: 0 } },
      }),
    );
    sse.remember("own");
    opened[0]!.message(
      topicEnvelope([], "room", 1, 1100).replace(
        '"server_time":1100',
        '"server_time":1100,"request_id":"own"',
      ),
    );
    opened[0]!.message(topicEnvelope([], "room", 1, 1200));
    expect(applied).toEqual([]);
    expect(dispatched.some((event) => event.event === "next:stream-gap")).toBe(false);
  });

  it("does not resync when the next contiguous topic sequence arrives", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="poll"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 0 } } }),
    );
    opened[0]!.message(topicEnvelope([{ op: "refresh", zone: "poll" }], "room", 1));
    expect(refreshed).toEqual([]);
    expect(dispatched.some((event) => event.event === "next:stream-gap")).toBe(false);
  });

  it("resyncs the page zones when the initial hello already has history", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="poll"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 7 } } }),
    );
    expect(refreshed).toEqual(["poll"]);
    expect(dispatched.filter((event) => event.event === "next:stream-gap")).toEqual([
      { event: "next:stream-gap", detail: { topic: "room", from: 0, to: 7 } },
    ]);
  });

  it("limits initial revalidation to zones owned by the stream page", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="main"></div>' +
      '<dialog data-next-dialog="layer:1"><div data-next-zone="layer"></div></dialog>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility(), { pageUrl: () => "/" });
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 1 } } }),
    );
    expect(refreshed).toEqual(["main"]);
  });

  it("refreshes every zone of a page with many of them", () => {
    const zones = Array.from(
      { length: 100 },
      (_, index) => `<div data-next-zone="zone-${index}"></div>`,
    ).join("");
    document.body.innerHTML = `<div data-next-stream="/stream/"></div>${zones}`;
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 1 } } }),
    );
    expect(refreshed).toHaveLength(1);
    expect(refreshed[0]!.split(",")).toHaveLength(100);
  });

  it("batches initial hello gaps for several topics into one page GET", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="poll"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({
        protocol: 2,
        topics: { "room:1": { epoch: "e", seq: 3 }, "room:2": { epoch: "e", seq: 7 } },
      }),
    );
    expect(refreshed).toEqual(["poll"]);
    expect(dispatched.filter((event) => event.event === "next:stream-gap")).toEqual([
      { event: "next:stream-gap", detail: { topic: "room:1", from: 0, to: 3 } },
      { event: "next:stream-gap", detail: { topic: "room:2", from: 0, to: 7 } },
    ]);
  });

  it("advances the cursor past an echo before suppressing it", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="poll"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 0 } } }),
    );
    sse.remember("own");
    opened[0]!.message(
      topicEnvelope([{ op: "refresh", zone: "poll" }], "room", 1).replace(
        '"server_time":1000',
        '"server_time":1000,"request_id":"own"',
      ),
    );
    opened[0]!.message(topicEnvelope([], "room", 3));
    expect(refreshed).toEqual(["poll"]);
    expect(applied).toHaveLength(1);
    expect((applied[0] as Record<string, unknown>).seq).toBe(3);
  });

  it("resyncs the zones for each sequence gap and drops duplicate frames", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="a"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({
        protocol: 2,
        server_time: 1000,
        topics: { room: { epoch: "e", seq: 4 } },
      }),
    );
    opened[0]!.message(topicEnvelope([{ op: "refresh", zone: "a" }], "room", 5));
    opened[0]!.message(topicEnvelope([{ op: "refresh", zone: "a" }], "room", 8));
    opened[0]!.message(topicEnvelope([{ op: "refresh", zone: "a" }], "room", 8));
    opened[0]!.message(topicEnvelope([], "room", 10));
    expect(refreshed).toEqual(["a", "a", "a"]);
    expect(applied).toHaveLength(3);
    expect(dispatched.filter((event) => event.event === "next:stream-gap")).toEqual([
      { event: "next:stream-gap", detail: { topic: "room", from: 0, to: 4 } },
      { event: "next:stream-gap", detail: { topic: "room", from: 5, to: 8 } },
      { event: "next:stream-gap", detail: { topic: "room", from: 8, to: 10 } },
    ]);
  });

  it("resyncs after a reconnect hello advances the last known sequence", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="a"></div>';
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    const sse = makeSse(adapter, visibility);
    sse.scan(document);
    opened[0]!.message(topicEnvelope([{ op: "refresh", zone: "a" }], "room", 4));
    visibility.setHidden(true);
    visibility.setHidden(false);
    opened[1]!.control(
      "next-hello",
      JSON.stringify({
        protocol: 2,
        server_time: 1200,
        topics: { room: { epoch: "e", seq: 9 } },
      }),
    );
    expect(refreshed).toEqual(["a"]);
    expect(
      dispatched.some(
        (event) => event.event === "next:stream-gap" && event.detail.to === 9,
      ),
    ).toBe(true);
  });

  it("resets the sequence cursor and resyncs when a reconnect hello has a new epoch", async () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="results"></div>';
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    const sse = makeSse(adapter, visibility);
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 12 } } }),
    );
    await Promise.resolve();
    visibility.setHidden(true);
    visibility.setHidden(false);
    opened[1]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "f", seq: 2 } } }),
    );
    opened[1]!.message(
      topicEnvelope([{ op: "refresh", zone: "results" }], "room", 3, 1000, "f"),
    );
    expect(refreshed).toEqual(["results", "results"]);
    expect(applied).toHaveLength(1);
    expect(dispatched.filter((event) => event.event === "next:stream-gap")).toEqual([
      { event: "next:stream-gap", detail: { topic: "room", from: 0, to: 12 } },
      { event: "next:stream-gap", detail: { topic: "room", from: 12, to: 2 } },
    ]);
  });

  it("acknowledges skipped messages and resyncs only when a skip exposes a gap", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="results"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 0 } } }),
    );
    opened[0]!.control(
      "next-skip",
      JSON.stringify({ topic: "room", epoch: "e", seq: 1 }),
    );
    opened[0]!.control(
      "next-skip",
      JSON.stringify({ topic: "room", epoch: "e", seq: 1 }),
    );
    opened[0]!.message(topicEnvelope([{ op: "refresh", zone: "results" }], "room", 2));
    opened[0]!.control(
      "next-skip",
      JSON.stringify({ topic: "room", epoch: "e", seq: 4 }),
    );
    opened[0]!.control(
      "next-skip",
      JSON.stringify({ topic: "room", epoch: "e", seq: 4 }),
    );
    expect(applied).toHaveLength(1);
    expect(refreshed).toEqual(["results"]);
    expect(dispatched.filter((event) => event.event === "next:stream-gap")).toEqual([
      { event: "next:stream-gap", detail: { topic: "room", from: 2, to: 4 } },
    ]);
  });

  it("reports malformed and unsupported stream control payloads", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control("next-hello", "{");
    opened[0]!.control("next-hello", "null");
    opened[0]!.control("next-hello", JSON.stringify({ protocol: 2, topics: [] }));
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { negative: -1, decimal: 1.5, valid: 0 } }),
    );
    opened[0]!.control("next-skip", "{");
    opened[0]!.control("next-skip", "null");
    opened[0]!.control("next-skip", JSON.stringify({ topic: 1, seq: 1 }));
    opened[0]!.control("next-skip", JSON.stringify({ topic: "valid", seq: "1" }));
    opened[0]!.control("unknown", "{}");
    opened[0]!.message(
      JSON.stringify({
        version: "v1",
        topic: "valid",
        seq: 1,
        ops: null,
        assets: [],
        form: null,
      }),
    );
    expect(dispatched.filter((event) => event.event === "partial:error")).toHaveLength(
      2,
    );
    expect(applied).toHaveLength(1);
  });

  it.each([[{ protocol: 3 }], [{}]])(
    "closes a stream whose hello speaks another protocol %o and reloads once",
    (hello) => {
      document.body.innerHTML =
        '<div data-next-stream="/stream/"></div><div data-next-zone="poll"></div>';
      const { adapter, opened } = mockSource();
      const releases: boolean[] = [];
      const sse = makeSse(adapter, manualVisibility(), {
        release: (current) => void releases.push(current),
      });
      sse.scan(document);
      opened[0]!.control(
        "next-hello",
        JSON.stringify({ ...hello, topics: { room: { epoch: "e", seq: 4 } } }),
      );
      expect(releases).toEqual([false]);
      expect(opened[0]!.closed).toBe(true);
      expect(sse.size()).toBe(0);
      expect(refreshed).toEqual([]);
      expect(dispatched.at(-1)).toEqual({
        event: "next:stream-state",
        detail: {
          url: "/stream/",
          transport: "sse",
          state: "closed",
          code: "protocol",
        },
      });
    },
  );

  it("closes a foreign stream even when nothing listens for the release", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control("next-hello", JSON.stringify({ protocol: 1, topics: {} }));
    expect(sse.size()).toBe(0);
  });

  it("reports a sequence jump on a page without a zone and refreshes nothing", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 1 } } }),
    );
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 1 } } }),
    );
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 4 } } }),
    );
    expect(refreshed).toEqual([]);
    expect(dispatched.filter((event) => event.event === "next:stream-gap")).toEqual([
      { event: "next:stream-gap", detail: { topic: "room", from: 0, to: 1 } },
      { event: "next:stream-gap", detail: { topic: "room", from: 1, to: 4 } },
    ]);
  });

  it("a gap refreshes the zones the document holds now, whichever page owns them", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/" data-page="/"></div>' +
      '<div data-next-zone="main" data-page="/"></div>' +
      '<div data-next-zone="layer" data-page="/layer/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility(), {
      pageUrl: (el) => el.getAttribute("data-page") ?? "/",
    });
    sse.scan(document);
    opened[0]!.message(topicEnvelope([{ op: "refresh", zone: "gone" }], "room", 1));
    document.body.insertAdjacentHTML("beforeend", '<div data-next-zone="late"></div>');
    opened[0]!.message(topicEnvelope([], "room", 3));
    expect(refreshed).toEqual(["main,layer,late"]);
  });

  it("keeps a stream owner when its container moves within the document", async () => {
    document.body.innerHTML =
      '<section id="first"><div data-next-stream="/stream/"></div></section><section id="second"></section>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    const container = document.querySelector('[data-next-stream="/stream/"]')!;
    document.querySelector("#second")!.append(container);
    await Promise.resolve();
    expect(sse.size()).toBe(1);
    expect(opened[0]!.closed).toBe(false);
  });

  it.each([
    ["nothing when the hello finds no gap", 1, []],
    ["the zones once when the hello finds a gap", 4, ["alpha"]],
  ])("a topic stream shown again refreshes %s", (_label, seq, expected) => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="alpha"></div>';
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    let clock = 0;
    const sse = makeSse(adapter, visibility, { now: () => clock });
    sse.scan(document);
    opened[0]!.message(topicEnvelope([], "room", 1));
    visibility.setHidden(true);
    clock = 5000;
    visibility.setHidden(false);
    expect(refreshed).toEqual([]);
    opened[1]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq } } }),
    );
    expect(refreshed).toEqual(expected);
  });

  // An idle topic and one whose replay TTL passed both read as never published.
  it.each([
    ["the zones once after a long pause", [5000], ["alpha"]],
    ["the zones once when it hides again before the hello", [5000, 100], ["alpha"]],
    ["nothing after a flicker", [500], []],
  ])("an idle topic shown again refreshes %s", (_label, spans, expected) => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="alpha"></div>';
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    let clock = 0;
    const sse = makeSse(adapter, visibility, { now: () => clock });
    const idle = (): void =>
      opened
        .at(-1)!
        .control(
          "next-hello",
          JSON.stringify({ protocol: 2, topics: { room: { epoch: "", seq: 0 } } }),
        );
    sse.scan(document);
    idle();
    for (const span of spans) {
      visibility.setHidden(true);
      clock += span;
      visibility.setHidden(false);
    }
    expect(refreshed).toEqual([]);
    idle();
    idle();
    expect(refreshed).toEqual(expected);
    expect(dispatched.some(({ event }) => event === "next:stream-gap")).toBe(false);
  });

  it("re-GETs for a lost reply whose echo was dropped before the tab hid", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="alpha"></div>';
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    const sse = makeSse(adapter, visibility);
    sse.scan(document);
    sse.remember("own");
    opened[0]!.message(envelope([{ op: "refresh", zone: "alpha" }], "own"));
    visibility.setHidden(true);
    visibility.setHidden(false);
    expect(refreshed).toEqual([]);
    sse.forget("own");
    expect(refreshed).toEqual(["alpha"]);
  });

  it("works with a document that has no browser window", () => {
    const detachedDocument = document.implementation.createHTMLDocument();
    const sse = createSse({
      apply: () => undefined,
      refresh: () => Promise.resolve(),
      dispatch: () => undefined,
      document: detachedDocument,
      source: mockSource().adapter,
      visibility: manualVisibility(),
    });
    sse._reset();
    expect(sse.size()).toBe(0);
  });

  it("closes one stream when a same-page sibling stays open", async () => {
    document.body.innerHTML =
      '<div data-next-stream="/one/"></div><div data-next-stream="/two/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    document.querySelector('[data-next-stream="/one/"]')!.remove();
    await Promise.resolve();
    expect(sse.size()).toBe(1);
    expect(opened[0]!.closed).toBe(true);
    expect(opened[1]!.closed).toBe(false);
  });

  it("samples server time and gives topic listeners isolated metadata", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const received: unknown[] = [];
    const sse = makeSse(adapter, manualVisibility(), { now: () => 1000 });
    sse.scan(document);
    const off = sse.on("room", "room:update", (detail, meta) =>
      received.push({ detail, meta, current: sse.meta() }),
    );
    opened[0]!.control(
      "next-hello",
      JSON.stringify({
        protocol: 2,
        server_time: 1250,
        topics: { room: { epoch: "e", seq: 0 } },
      }),
    );
    opened[0]!.message(
      topicEnvelope(
        [{ op: "event", name: "room:update", detail: { count: 3 } }],
        "room",
        1,
        1300,
      ),
    );
    expect(sse.offset()).toBe(275);
    expect(sse.now()).toBe(1275);
    expect(received).toEqual([
      {
        detail: { count: 3 },
        meta: { topic: "room", epoch: "e", seq: 1, serverTime: 1300 },
        current: { topic: "room", epoch: "e", seq: 1, serverTime: 1300 },
      },
    ]);
    expect(sse.meta()).toBeUndefined();
    off();
  });

  it("keeps applying when a topic listener throws and normalizes non-object detail", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const error = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const received: unknown[] = [];
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    sse.on("room", "boom", () => {
      throw new Error("listener failure");
    });
    sse.on("room", "safe", (detail) => received.push(detail));
    opened[0]!.message(
      topicEnvelope(
        [
          { op: "event", name: "boom", detail: null },
          { op: "event", name: "safe", detail: "not an object" },
          { op: "event", name: "unmatched", detail: {} },
        ],
        "room",
        1,
      ),
    );
    expect(error).toHaveBeenCalledWith("[next] listener threw", expect.any(Error));
    expect(received).toEqual([{}]);
    expect(applied).toHaveLength(1);
  });

  it("keeps only five server clock samples and uses a server-time fallback", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility(), { now: () => 1000 });
    sse.scan(document);
    const received: StreamMeta[] = [];
    sse.on("room", "clock", (_detail, meta) => received.push(meta));
    for (let time = 100; time <= 700; time += 100) {
      opened[0]!.control(
        "next-hello",
        JSON.stringify({ protocol: 2, server_time: 1000 + time, topics: {} }),
      );
    }
    opened[0]!.message(
      JSON.stringify({
        version: "v1",
        topic: "room",
        seq: 1,
        ops: [{ op: "event", name: "clock", detail: {} }],
        assets: [],
        form: null,
      }),
    );
    expect(sse.offset()).toBe(500);
    expect(sse.now()).toBe(1500);
    expect(received[0]?.serverTime).toBe(1500);
  });

  it("keeps only the last 25 request ids in the echo ring", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    for (let i = 0; i < 26; i += 1) sse.remember(`r${i}`);
    opened[0]!.message(envelope([], "r0"));
    expect(applied).toHaveLength(1);
    opened[0]!.message(envelope([], "r25"));
    expect(applied).toHaveLength(1);
  });

  it("still suppresses the oldest id while the ring sits exactly at the limit", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    for (let i = 0; i < 25; i += 1) sse.remember(`r${i}`);
    for (let i = 0; i < 25; i += 1) opened[0]!.message(envelope([], `r${i}`));
    expect(applied).toHaveLength(0);
  });

  it("evicts only the oldest id when one more overflows the ring", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    for (let i = 0; i < 25; i += 1) sse.remember(`r${i}`);
    sse.remember("r25");
    opened[0]!.message(envelope([], "r0"));
    expect(applied).toHaveLength(1);
    for (let i = 1; i < 26; i += 1) opened[0]!.message(envelope([], `r${i}`));
    expect(applied).toHaveLength(1);
  });

  it("a repeated id moves to the young end of the ring", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    for (let i = 0; i < 25; i += 1) sse.remember(`r${i}`);
    // Re-feeding the oldest id renews it, so the next overflow evicts r1 not r0.
    sse.remember("r0");
    sse.remember("r25");
    opened[0]!.message(envelope([], "r0"));
    expect(applied).toHaveLength(0);
    opened[0]!.message(envelope([], "r1"));
    expect(applied).toHaveLength(1);
  });

  it("drops the echo of a mutation whose id the wire fed into the ring", async () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    const envelopeBody = '{"version":"v1","ops":[],"assets":[],"form":null}';
    const sent: Headers[] = [];
    const wire = new PlainWire({
      fetch: async (_url, init) => {
        sent.push(new Headers(init.headers));
        return new Response(envelopeBody, {
          status: 200,
          headers: { "content-type": CONTENT_TYPE },
        });
      },
      dispatch: () => undefined,
      onEnvelope: async (raw) => ({ envelope: raw as Envelope, ok: true }),
      csrf: createCsrf({ mint: chunkModules.csrf }),
      echo: sse,
    });
    await wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    const echoed = sent[0]!.get(HEADER_REQUEST_ID) ?? "";
    opened[0]!.message(envelope([{ op: "refresh", zone: "poll" }], echoed));
    expect(applied).toHaveLength(0);
    opened[0]!.message(envelope([{ op: "refresh", zone: "poll" }], "other"));
    expect(applied).toHaveLength(1);
  });

  function tunneled(answer: (echo: () => void) => Promise<Response | string>) {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="poll"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    const wire = new PlainWire({
      fetch: () => Promise.reject(new Error("no HTTP fallback")),
      dispatch: () => undefined,
      onEnvelope: async (raw) => ({ envelope: raw as Envelope, ok: true }),
      csrf: createCsrf({ mint: chunkModules.csrf }),
      echo: sse,
      tunnel: (_target, init) => {
        const id = new Headers(init.headers).get(HEADER_REQUEST_ID) ?? "";
        return answer(() =>
          opened[0]!.message(envelope([{ op: "refresh", zone: "poll" }], id)),
        ).then((reply) =>
          typeof reply === "string"
            ? reply
            : { response: reply, url: "", redirected: false },
        );
      },
    });
    return wire.fetch({
      url: "/_next/form/u1/",
      method: "POST",
      uid: "u1",
      transport: "any",
    });
  }

  it("re-GETs once when a refusal follows an echo the ring dropped", async () => {
    await tunneled(async (echo) => {
      echo();
      return "too_big";
    });
    expect(applied).toHaveLength(0);
    expect(refreshed).toEqual(["poll"]);
  });

  it("lets an echo after a refusal apply itself without a re-GET", async () => {
    let echoed = (): void => undefined;
    await tunneled(async (echo) => {
      echoed = echo;
      return "internal";
    });
    echoed();
    expect(applied).toHaveLength(1);
    expect(refreshed).toEqual([]);
  });

  it("neither re-GETs nor applies the echo of a delivered tunneled mutation", async () => {
    await tunneled(async (echo) => {
      echo();
      return new Response('{"version":"v1","ops":[],"assets":[],"form":null}', {
        status: 200,
        headers: { "content-type": CONTENT_TYPE },
      });
    });
    expect(applied).toHaveLength(0);
    expect(refreshed).toEqual([]);
  });

  it("fires partial:error on a malformed event and keeps the stream alive", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.message("{not json");
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.kind).toBe("parse");
    opened[0]!.message(envelope([{ op: "refresh", zone: "poll" }]));
    expect(applied).toHaveLength(1);
  });

  it("evicts the connection and fires partial:error on a fatal error", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.error(true);
    expect(opened[0]!.closed).toBe(true);
    expect(sse.size()).toBe(0);
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.kind).toBe("network");
  });

  it("leaves a transient error to the native reconnect without a toast", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.open();
    opened[0]!.error(false);
    expect(opened[0]!.closed).toBe(false);
    expect(sse.size()).toBe(1);
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
    expect(
      dispatched
        .filter((d) => d.event === "next:stream-state")
        .map((d) => d.detail.state),
    ).toEqual(["connecting", "open", "connecting"]);
  });

  it("registers a container scanned while paused and opens it on resume", () => {
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    let clock = 0;
    const sse = makeSse(adapter, visibility, { now: () => clock });
    visibility.setHidden(true);
    // A background-tab mount registers a connection but opens no socket while paused.
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    sse.scan(document);
    expect(opened).toHaveLength(0);
    expect(sse.size()).toBe(1);
    clock = 5000;
    visibility.setHidden(false);
    expect(opened).toHaveLength(1);
    expect(opened[0]!.url).toBe("/stream/");
    expect(sse.size()).toBe(1);
  });

  it("drops a container registered while paused once it leaves, opening nothing", async () => {
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    const sse = makeSse(adapter, visibility);
    visibility.setHidden(true);
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    sse.scan(document);
    expect(sse.size()).toBe(1);
    document.body.innerHTML = "";
    await vi.waitFor(() => expect(sse.size()).toBe(0));
    visibility.setHidden(false);
    expect(opened).toHaveLength(0);
  });

  it("does not reopen a fatally evicted url on resume", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    const sse = makeSse(adapter, visibility);
    sse.scan(document);
    opened[0]!.error(true);
    expect(sse.size()).toBe(0);
    visibility.setHidden(true);
    visibility.setHidden(false);
    expect(opened).toHaveLength(1);
    expect(sse.size()).toBe(0);
  });

  it.each([
    ["refreshes the zones once after a long pause", 5000, ["poll,list"]],
    ["refreshes nothing after a flicker", 500, []],
  ])("a stream without topics closes while hidden and %s", (_label, ms, expected) => {
    document.body.innerHTML =
      '<div data-next-stream="/one/"></div><div data-next-stream="/two/"></div>' +
      '<div data-next-zone="poll"></div><div data-next-zone="list"></div>';
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    let clock = 0;
    const sse = makeSse(adapter, visibility, { now: () => clock });
    sse.scan(document);
    opened[0]!.message(envelope([{ op: "refresh", zone: "gone" }]));
    visibility.setHidden(true);
    expect(opened.map((source) => source.closed)).toEqual([true, true]);
    clock = ms;
    visibility.setHidden(false);
    expect(opened.map((source) => source.closed)).toEqual([true, true, false, false]);
    expect(sse.size()).toBe(2);
    expect(refreshed).toEqual(expected);
  });

  it("opens a stream when the scan root itself carries data-next-stream", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const el = document.querySelector("div")!;
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    // A replace patch scans the new wrapper element itself, not a descendant.
    sse.scan(el);
    expect(opened).toHaveLength(1);
    expect(opened[0]!.url).toBe("/stream/");
  });

  it("ignores callbacks from a source closed before resume", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    const sse = makeSse(adapter, visibility);
    sse.scan(document);
    visibility.setHidden(true);
    visibility.setHidden(false);
    opened[0]!.message(envelope([{ op: "event", name: "stale" }]));
    opened[0]!.open();
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 2 } } }),
    );
    opened[0]!.control("next-skip", JSON.stringify({ topic: "room", seq: 3 }));
    opened[0]!.error(true);
    expect(applied).toHaveLength(0);
    expect(sse.size()).toBe(1);
    expect(opened[1]!.closed).toBe(false);
  });

  it("applies an event body that is not a record as it came", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.message("[1,2,3]");
    expect(applied).toEqual([[1, 2, 3]]);
  });

  it("ignores a data-next-stream container with an empty url", () => {
    document.body.innerHTML = '<div data-next-stream=""></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    expect(opened).toHaveLength(0);
    expect(sse.size()).toBe(0);
  });

  it("_reset closes every connection and detaches visibility", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const detach = vi.fn();
    const sse = createSse({
      apply: (raw) => applied.push(raw),
      refresh: () => Promise.resolve(),
      dispatch: () => undefined,
      document,
      source: adapter,
      visibility: { hidden: () => false, onChange: () => detach },
    });
    sse.scan(document);
    sse._reset();
    expect(opened[0]!.closed).toBe(true);
    expect(sse.size()).toBe(0);
    expect(detach).toHaveBeenCalledOnce();
  });

  it("_reset empties the echo ring so a remembered id no longer suppresses", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    sse.remember("r1");
    opened[0]!.message(envelope([], "r1"));
    expect(applied).toHaveLength(0);
    sse._reset();
    sse.scan(document);
    opened[1]!.message(envelope([], "r1"));
    expect(applied).toHaveLength(1);
  });

  it("resyncs a real gap that arrives as the client's own echo", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="poll"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 5 } } }),
    );
    refreshed.length = 0;
    sse.remember("own");
    opened[0]!.message(
      topicEnvelope([], "room", 7).replace(
        '"server_time":1000',
        '"server_time":1000,"request_id":"own"',
      ),
    );
    expect(applied).toEqual([]);
    expect(refreshed).toEqual(["poll"]);
    expect(
      dispatched.filter((event) => event.event === "next:stream-gap"),
    ).toContainEqual({
      event: "next:stream-gap",
      detail: { topic: "room", from: 5, to: 7 },
    });
    opened[0]!.message(topicEnvelope([], "room", 8));
    expect(applied).toHaveLength(1);
  });

  it("resets the cursor when a live frame carries a new epoch", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="poll"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 40 } } }),
    );
    refreshed.length = 0;
    opened[0]!.message(topicEnvelope([], "room", 1, 1000, "f"));
    opened[0]!.message(topicEnvelope([], "room", 1, 1000, "f"));
    opened[0]!.message(topicEnvelope([], "room", 2, 1000, "f"));
    expect(applied).toHaveLength(2);
    expect(refreshed).toEqual(["poll"]);
    expect(dispatched.filter((event) => event.event === "next:stream-gap")).toEqual([
      { event: "next:stream-gap", detail: { topic: "room", from: 0, to: 40 } },
      { event: "next:stream-gap", detail: { topic: "room", from: 40, to: 1 } },
    ]);
  });

  function emptyHello() {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="poll"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "", seq: 0 } } }),
    );
    return { sse, source: opened[0]! };
  }

  const gaps = () => dispatched.filter((event) => event.event === "next:stream-gap");

  it("treats the first frame of a topic empty at hello as contiguous", () => {
    const { source } = emptyHello();
    source.message(topicEnvelope([], "room", 1, 1000, "fresh"));
    source.message(topicEnvelope([], "room", 2, 1000, "fresh"));
    expect(applied).toHaveLength(2);
    expect(refreshed).toEqual([]);
    expect(gaps()).toEqual([]);
  });

  it("resyncs a topic empty at hello whose first frame skips ahead", () => {
    const { source } = emptyHello();
    source.message(topicEnvelope([], "room", 5, 1000, "fresh"));
    expect(applied).toHaveLength(1);
    expect(refreshed).toEqual(["poll"]);
    expect(gaps()).toEqual([
      { event: "next:stream-gap", detail: { topic: "room", from: 0, to: 5 } },
    ]);
  });

  it("suppresses the own echo that first publishes a topic without a GET", () => {
    const { sse, source } = emptyHello();
    sse.remember("own");
    source.message(
      topicEnvelope([], "room", 1, 1000, "fresh").replace(
        '"server_time":1000',
        '"server_time":1000,"request_id":"own"',
      ),
    );
    expect(applied).toEqual([]);
    expect(refreshed).toEqual([]);
    expect(gaps()).toEqual([]);
  });

  it("resyncs a change between two published epochs", () => {
    const { source } = emptyHello();
    source.message(topicEnvelope([], "room", 1, 1000, "E"));
    source.message(topicEnvelope([], "room", 2, 1000, "G"));
    expect(applied).toHaveLength(2);
    expect(refreshed).toEqual(["poll"]);
    expect(gaps()).toEqual([
      { event: "next:stream-gap", detail: { topic: "room", from: 1, to: 2 } },
    ]);
  });

  it("adopts a restarted topic again once its resync has settled", async () => {
    const { source } = emptyHello();
    source.message(topicEnvelope([], "room", 2, 1000, "E"));
    await Promise.resolve();
    source.message(topicEnvelope([], "room", 1, 1000, "G"));
    expect(refreshed).toEqual(["poll"]);
    expect(gaps()).toHaveLength(1);
  });

  it("resyncs a skip under a new epoch and reads a missing epoch as empty", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="poll"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 0 } } }),
    );
    opened[0]!.control(
      "next-skip",
      JSON.stringify({ topic: "room", epoch: "f", seq: 2 }),
    );
    opened[0]!.control("next-skip", JSON.stringify({ topic: "room", seq: 1 }));
    opened[0]!.control("next-skip", JSON.stringify({ topic: "room", seq: 2 }));
    expect(dispatched.filter((event) => event.event === "next:stream-gap")).toEqual([
      { event: "next:stream-gap", detail: { topic: "room", from: 0, to: 2 } },
      { event: "next:stream-gap", detail: { topic: "room", from: 2, to: 1 } },
    ]);
  });

  it("decodes only well-formed hello positions", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control(
      "next-hello",
      JSON.stringify({
        protocol: 2,
        topics: {
          bare: 3,
          nested: null,
          text: { epoch: "e", seq: "3" },
          negative: { epoch: "e", seq: -1 },
          plain: { seq: 2 },
          odd: { epoch: 7, seq: 4 },
        },
      }),
    );
    opened[0]!.message(topicEnvelope([], "plain", 3, 1000, ""));
    opened[0]!.message(topicEnvelope([], "odd", 5, 1000, ""));
    expect(dispatched.filter((event) => event.event === "next:stream-gap")).toEqual([
      { event: "next:stream-gap", detail: { topic: "plain", from: 0, to: 2 } },
      { event: "next:stream-gap", detail: { topic: "odd", from: 0, to: 4 } },
    ]);
    expect(applied).toHaveLength(2);
  });

  it("maps transport reconnects and clock pings onto the shared stream", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    let sink: TransportSink | undefined;
    let cursor: ReadonlyMap<string, Readonly<Cursor>> | undefined;
    const sse = createSse({
      apply: () => undefined,
      refresh: () => Promise.resolve(),
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      document,
      visibility: manualVisibility(),
      now: () => 1000,
      useWebSocket: true,
      websocket: () => ({
        up: vi.fn(),
        http: vi.fn(),
        renew: vi.fn(),
        tag: vi.fn(),
        name: "ws",
        open: (_url, opened, last) => {
          sink = opened;
          cursor = last;
          return { close: () => undefined };
        },
      }),
    });
    sse.scan(document);
    expect(cursor?.size).toBe(0);
    sink!.opened();
    sink!.closed("transient");
    sink!.opened();
    sink!.clock(1400);
    sink!.clock("late");
    expect(sse.offset()).toBe(400);
    expect(
      dispatched
        .filter((d) => d.event === "next:stream-state")
        .map((d) => d.detail.state),
    ).toEqual(["connecting", "open", "connecting", "open"]);
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
    sse._reset();
  });

  it("applies a parsed websocket envelope as is and parses text through the hook", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    let sink: TransportSink | undefined;
    const parsed: string[] = [];
    const sse = createSse({
      apply: (raw) => applied.push(raw),
      parse: (body) => {
        parsed.push(body);
        return { version: "v1", ops: [], topic: "room", epoch: "e", seq: 2 };
      },
      refresh: () => Promise.resolve(),
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      document,
      visibility: manualVisibility(),
      useWebSocket: true,
      websocket: () => ({
        up: vi.fn(),
        http: vi.fn(),
        renew: vi.fn(),
        tag: vi.fn(),
        name: "ws",
        open: (_url, opened) => {
          sink = opened;
          return { close: () => undefined };
        },
      }),
    });
    sse.scan(document);
    const object = { version: "v1", ops: [], topic: "room", epoch: "e", seq: 1 };
    sink!.patches(object);
    expect(parsed).toEqual([]);
    expect(applied).toEqual([object]);
    sink!.patches("seq=2 custom");
    expect(parsed).toEqual(["seq=2 custom"]);
    expect(applied).toHaveLength(2);
    sse._reset();
  });

  it("closes for good on a terminal end event and reports its code", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    const sse = makeSse(adapter, visibility, { now: () => 0 });
    sse.scan(document);
    opened[0]!.open();
    opened[0]!.control("next-end", JSON.stringify({ code: "auth" }));
    expect(opened[0]!.closed).toBe(true);
    expect(sse.size()).toBe(0);
    expect(dispatched.filter((d) => d.event === "next:stream-state").at(-1)).toEqual({
      event: "next:stream-state",
      detail: { url: "/stream/", transport: "sse", state: "closed", code: "auth" },
    });
    expect(dispatched.filter((d) => d.event === "partial:error")).toEqual([
      { event: "partial:error", detail: { kind: "network", error: "auth" } },
    ]);
    visibility.setHidden(true);
    visibility.setHidden(false);
    expect(opened).toHaveLength(1);
  });

  it("still closes on an end event whose payload is malformed", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const { adapter, opened } = mockSource();
    const sse = makeSse(adapter, manualVisibility());
    sse.scan(document);
    opened[0]!.control("next-end", "{");
    expect(opened[0]!.closed).toBe(true);
    expect(sse.size()).toBe(0);
    expect(
      dispatched.filter((d) => d.event === "partial:error").map((d) => d.detail.kind),
    ).toEqual(["parse", "network"]);
    expect(dispatched.filter((d) => d.event === "partial:error")[1]!.detail.error).toBe(
      null,
    );
  });

  it("opens a stream scanned in a background tab once on its first show", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="z"></div>';
    const { adapter, opened } = mockSource();
    const visibility = manualVisibility();
    visibility.setHidden(true);
    let clock = 0;
    const sse = makeSse(adapter, visibility, { now: () => clock });
    sse.scan(document);
    expect(opened).toHaveLength(0);
    clock = 5000;
    visibility.setHidden(false);
    visibility.setHidden(false);
    expect(opened).toHaveLength(1);
    expect(refreshed).toEqual(["z"]);
    visibility.setHidden(true);
    visibility.setHidden(true);
    expect(opened[0]!.closed).toBe(true);
    visibility.setHidden(false);
    expect(opened).toHaveLength(2);
    sse._reset();
  });

  it("reports the transport a websocket stream fell back to", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    let sink: TransportSink | undefined;
    const control = { transport: "ws", close: () => undefined };
    const sse = createSse({
      apply: (raw) => applied.push(raw),
      refresh: () => Promise.resolve(),
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      document,
      visibility: manualVisibility(),
      useWebSocket: true,
      websocket: () => ({
        up: vi.fn(),
        http: vi.fn(),
        renew: vi.fn(),
        tag: vi.fn(),
        name: "ws",
        open: (_url, opened) => {
          sink = opened;
          return control;
        },
      }),
    });
    sse.scan(document);
    control.transport = "sse";
    sink!.opened();
    expect(
      dispatched
        .filter((d) => d.event === "next:stream-state")
        .map((d) => [d.detail.transport, d.detail.state]),
    ).toEqual([
      ["ws", "connecting"],
      ["sse", "open"],
    ]);
    sse._reset();
  });
});

describe("a stream while a layer is over the page", () => {
  const STREAM = '<p data-next-stream="/s/"></p>';
  const zone = (name: string, body = "old"): string =>
    `<div data-next-zone="${name}">${body}</div>`;
  const form = (body = "old"): string => `<form data-next-action="u">${body}</form>`;

  let runtime: Runtime;
  let source: Pick<MockSource, "message" | "control">;
  let sheet: string;
  let asked: string[];
  let navigated: Record<string, unknown>[];
  let back: () => void;

  beforeEach(() => {
    window.history.replaceState(null, "", "/feed/");
    document.title = "Feed";
    asked = [];
    navigated = [];
    runtime = createPartial({
      ...chunkModules,
      dispatch: (event, detail) => {
        if (event === "next:navigated") navigated.push(detail);
      },
      mergeContext: () => undefined,
    });
    runtime.partial._configure({
      document,
      navigate: () => undefined,
      reload: () => undefined,
      dialog: { open: () => () => undefined },
      popstate: { listen: (handler) => ((back = handler), () => undefined) },
      source: {
        open: (_url, message, _error, control) => {
          source = { message, control: control! };
          return { close: () => undefined };
        },
      },
      fetch: (url, init) => {
        const names = new Headers(init.headers).get("X-Next-Zone")!;
        asked.push(names);
        const ops = names.split(",").map((name) => ({
          op: "morph",
          target: { zone: name },
          html: zone(name, name === "sheet" ? sheet : "fresh"),
        }));
        return Promise.resolve(patchesAt(url, ops));
      },
    });
  });

  afterEach(() => {
    runtime.partial._reset();
    window.history.replaceState(null, "", "/");
    document.body.innerHTML = "";
  });

  async function show(page: string, layer: string, href?: string): Promise<void> {
    document.body.innerHTML = `<main>${page}</main>`;
    runtime.partial.ready();
    sheet = layer;
    await runtime.partial.layers.open(null, href, "sheet");
    if (href === undefined)
      runtime.partial.apply(
        JSON.parse(envelope([{ op: "inner", target: { zone: "sheet" }, html: layer }])),
      );
    asked.length = 0;
  }

  const push = (...ops: unknown[]): void => source.message(envelope(ops));
  const text = (selector: string): string | undefined =>
    document.querySelector(selector)?.textContent;

  it.each([
    ["the page alone subscribed to it", STREAM, "", ["new", "old"]],
    ["the layer alone subscribed to it", "", STREAM, ["old", "new"]],
    ["the layer subscribed to it last", STREAM, STREAM, ["old", "new"]],
  ])("changes a zone both hold where %s", async (_name, page, layer, expected) => {
    await show(page + zone("a"), layer + zone("a"), "/item/1/");
    push({ op: "inner", target: { zone: "a" }, html: "new" });
    const at = '[data-next-zone="a"]';
    expect([text(`main ${at}`), text(`dialog ${at}`)]).toEqual(expected);
  });

  it("fills the bare layer a frame opens and keeps that zone of the page", () => {
    document.body.innerHTML = `<main>${STREAM + zone("a")}</main>`;
    runtime.partial.ready();
    push(
      { op: "layer.open", zone: "a" },
      { op: "inner", target: { zone: "a" }, html: "new" },
    );
    expect([text("main div"), text("dialog")]).toEqual(["old", "new"]);
  });

  it("changes a zone both hold where the page subscribed to it last", async () => {
    await show(zone("a"), STREAM + zone("a"), "/item/1/");
    const main = document.querySelector("main")!;
    main.insertAdjacentHTML("beforeend", STREAM);
    runtime.partial.mount([main]);
    push({ op: "inner", target: { zone: "a" }, html: "new" });
    const at = '[data-next-zone="a"]';
    expect([text(`main ${at}`), text(`dialog ${at}`)]).toEqual(["new", "old"]);
  });

  it("changes a zone only the page without a subscription holds", async () => {
    await show(STREAM, zone("a"), "/item/1/");
    push({ op: "inner", target: { zone: "a" }, html: "new" });
    expect(text('dialog [data-next-zone="a"]')).toBe("new");
  });

  it.each([
    ["the form of its page and not its twin in the layer", form(), ["new", "old"]],
    ["no form that only the layer holds", "", [undefined, "old"]],
  ])("changes %s", async (_name, page, expected) => {
    await show(STREAM + page, form(), "/item/1/");
    push({ op: "inner", target: { form: "u" }, html: "new" });
    expect([text("main form"), text("dialog form")]).toEqual(expected);
  });

  it("asks after its first hello for the zones of a layer without an address alone", async () => {
    await show(zone("list"), STREAM + zone("cart"));
    source.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 3 } } }),
    );
    await flush();
    expect(asked).toEqual(["sheet,cart"]);
  });

  it("applies a frame whose listener takes the last container away", () => {
    document.body.innerHTML = `<main>${STREAM}</main>${zone("a")}`;
    runtime.partial.ready();
    const main = document.querySelector("main")!;
    runtime.partial.stream.on("room", "gone", () => {
      main.innerHTML = '<p data-next-stream="/t/"></p>';
      runtime.partial.mount([main]);
    });
    const ops = [
      { op: "event", name: "gone" },
      { op: "inner", target: { zone: "a" }, html: "new" },
    ];
    source.message(
      JSON.stringify({ version: "", topic: "room", seq: 1, epoch: "e", ops }),
    );
    expect(text('[data-next-zone="a"]')).toBe("new");
  });

  it.each([
    ["moved it to", false],
    ["moved it to as it took the container away", true],
  ])("titles the page at the address a listener of the frame %s", (_name, taken) => {
    document.body.innerHTML = STREAM;
    runtime.partial.ready();
    runtime.partial.stream.on("room", "go", () => {
      if (taken) document.body.innerHTML = "";
      runtime.partial.apply(
        JSON.parse(envelope([{ op: "url", action: "replace", href: "/feed/?room=2" }])),
      );
    });
    const ops = [
      { op: "event", name: "go" },
      { op: "meta", title: "Room 2" },
    ];
    source.message(
      JSON.stringify({ version: "", topic: "room", seq: 1, epoch: "e", ops }),
    );
    expect(document.title).toBe("Room 2");
  });

  it("titles no page with a frame whose listener closed the layer it was for", async () => {
    await show("", STREAM, "/item/1/");
    runtime.partial.stream.on("room", "gone", () =>
      runtime.partial.layers.close({ dismiss: true }),
    );
    const ops = [
      { op: "event", name: "gone" },
      { op: "meta", title: "Item 1, sold" },
    ];
    source.message(
      JSON.stringify({ version: "", topic: "room", seq: 1, epoch: "e", ops }),
    );
    expect(runtime.partial.layers.size()).toBe(0);
    expect(document.title).toBe("Feed");
  });

  it("closes no layer on the very address of its own page", async () => {
    await show(STREAM, "", "/feed/");
    push({ op: "layer.close", dismiss: true });
    expect(runtime.partial.layers.size()).toBe(1);
  });

  it("closes no layer when the page subscribed before the layer did", async () => {
    await show(STREAM, STREAM, "/item/1/");
    push({ op: "layer.close", dismiss: true });
    expect(runtime.partial.layers.size()).toBe(1);
  });

  it("closes the layer it is in, not the one above", async () => {
    await show("", STREAM, "/item/1/");
    sheet = "";
    await runtime.partial.layers.open(null, "/item/2/", "sheet");
    push({ op: "layer.close", dismiss: true });
    expect(runtime.partial.layers.size()).toBe(0);
  });

  it("titles no page a Back is leaving, whose address the bar no longer shows", () => {
    document.body.innerHTML = STREAM;
    runtime.partial.ready();
    push({ op: "meta", title: "Feed (1)" });
    expect(document.title).toBe("Feed (1)");
    expect(navigated).toHaveLength(1);
    runtime.kernel.serve("pop", () => ["/older/", () => undefined]);
    window.history.replaceState(null, "", "/older/");
    back();
    push({ op: "meta", title: "Feed (2)" });
    expect(document.title).toBe("Feed (1)");
    expect(navigated).toHaveLength(1);
  });
});

describe("stream frame boundary", () => {
  it("reports a frame apply rejects and keeps applying later frames", () => {
    const events: { event: string; detail: Record<string, unknown> }[] = [];
    const applied: unknown[] = [];
    let sink: TransportSink | undefined;
    const transport: Transport = {
      name: "t",
      open: (_url, opened) => {
        sink = opened;
        return { close: () => undefined };
      },
    };
    document.body.innerHTML = '<div data-next-stream="/s/"></div>';
    const stream = createStream({
      apply: (raw) => {
        if (typeof (raw as Record<string, unknown>).version !== "string")
          throw new TypeError("missing version");
        applied.push(raw);
      },
      refresh: async () => undefined,
      fire: fireOf((event, detail) => events.push({ event, detail })),
      transport,
      visibility: manualVisibility(),
      pageUrl: () => currentUrl(document),
    });
    stream.scan(document);
    const bad = { topic: "a", seq: 1, epoch: "e", ops: [] };
    expect(() => sink!.patches(bad)).not.toThrow();
    expect(() => sink!.patches('{"topic":"a","seq":2,"epoch":"e"}')).not.toThrow();
    expect(events.filter((e) => e.event === "partial:error")).toEqual([
      {
        event: "partial:error",
        detail: {
          kind: "parse",
          body: JSON.stringify(bad),
          error: expect.any(TypeError),
        },
      },
      {
        event: "partial:error",
        detail: {
          kind: "parse",
          body: '{"topic":"a","seq":2,"epoch":"e"}',
          error: expect.any(TypeError),
        },
      },
    ]);
    sink!.patches({ version: "v1", topic: "a", seq: 3, epoch: "e", ops: [] });
    expect(applied).toHaveLength(1);
    stream._reset();
  });
});
