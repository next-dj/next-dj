import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { currentUrl } from "./protocol";
import { createSse } from "./sse";
import type { SseDeps } from "./sse";
import {
  fireOf,
  manualVisibility,
  playedTransport,
  sse as event,
  streamSeams,
} from "./test-doubles";
import { createWebSocketTransport } from "./ws";
import type { WebSocketAdapter } from "./ws";

interface Harness {
  deps: Pick<SseDeps, "transports" | "websocket" | "fetch">;
  connect(): Promise<void>;
  drop(): Promise<void>;
  send(frame: Record<string, unknown>): void;
  hello(topics: Record<string, unknown>): void;
  subs(): unknown[];
}

async function flush(): Promise<void> {
  for (let i = 0; i < 10; i += 1) await Promise.resolve();
}

function sseHarness(): Harness {
  const { adapter, opened } = playedTransport();
  const last = () => opened.at(-1)!;
  return {
    deps: { transports: [adapter] },
    async connect() {
      await vi.advanceTimersByTimeAsync(0);
      last().open();
    },
    drop: () => Promise.resolve(last().sink.ended({ verdict: "silence" })),
    send: (frame) => last().message(JSON.stringify(frame)),
    hello: (topics) =>
      last().control("next-hello", JSON.stringify({ protocol: 2, topics })),
    subs: () => [],
  };
}

function wsHarness(): Harness {
  const sockets: {
    sent: string[];
    open(): void;
    message(body: unknown): void;
    close(code: number): void;
  }[] = [];
  const socket: WebSocketAdapter = {
    open(_url, onOpen, onMessage, onClose) {
      const item = {
        sent: [] as string[],
        open: () => onOpen((body) => item.sent.push(body)),
        message: onMessage,
        close: onClose,
      };
      sockets.push(item);
      return { close: () => undefined };
    },
  };
  const websocketFetch = () =>
    Promise.resolve(
      Response.json({
        protocol: 2,
        transport: "ws",
        ticket: "ticket",
        url: "/_next/ws/",
      }),
    );
  const last = () => sockets[sockets.length - 1]!;
  return {
    deps: {
      websocket: (options) =>
        createWebSocketTransport({ ...options, socket, fetch: websocketFetch }),
    },
    async connect() {
      await vi.advanceTimersByTimeAsync(1000);
      await flush();
      last().open();
    },
    async drop() {
      last().close(1006);
      await flush();
    },
    send: (frame) => last().message(JSON.stringify({ type: "patches", data: frame })),
    hello: (topics) =>
      last().message(
        JSON.stringify({ type: "hello", protocol: 2, heartbeat: 0, topics }),
      ),
    subs: () => sockets.map((item) => JSON.parse(item.sent[0]!) as unknown),
  };
}

function frame(seq: number, epoch = "e"): Record<string, unknown> {
  return {
    version: "v1",
    ops: [{ op: "refresh", zone: "results" }],
    assets: [],
    form: null,
    topic: "room",
    epoch,
    seq,
  };
}

const position = (seq: number, epoch = "e") => ({ room: { epoch, seq } });

let applied: unknown[];
let refreshed: string[];
let gaps: Record<string, unknown>[];

function start(harness: Harness, visibility = manualVisibility()) {
  return createSse({
    apply: (raw) => applied.push((raw as { seq: unknown }).seq),
    refresh: (names) => void refreshed.push(names),
    fire: fireOf((event, detail) => {
      if (event === "next:stream-gap") gaps.push(detail);
    }),
    document,
    visibility,
    pageUrl: () => currentUrl(document),
    ...streamSeams,
    ...harness.deps,
  });
}

async function live(harness: Harness, visibility = manualVisibility()) {
  const sse = start(harness, visibility);
  sse.scan(document);
  await harness.connect();
  harness.hello(position(0));
  for (const seq of [1, 2, 3]) harness.send(frame(seq));
  await harness.drop();
  await harness.connect();
  return sse;
}

beforeEach(() => {
  vi.useFakeTimers();
  document.body.innerHTML =
    '<div data-next-stream="/stream/"></div><div data-next-zone="results"></div>';
  applied = [];
  refreshed = [];
  gaps = [];
});

afterEach(() => {
  vi.useRealTimers();
});

describe.each([
  ["sse", sseHarness],
  ["ws", wsHarness],
])("message replay over %s", (_name, make) => {
  it("applies replayed frames and advances the cursor past them", async () => {
    const harness = make();
    const sse = await live(harness);
    harness.send(frame(4));
    harness.send(frame(5));
    harness.send(frame(6));
    expect(applied).toEqual([1, 2, 3, 4, 5, 6]);
    expect(refreshed).toEqual([]);
    expect(gaps).toEqual([]);
    sse._reset();
  });

  it("resyncs nothing when the hello after replay matches the cursor", async () => {
    const harness = make();
    const sse = await live(harness);
    harness.send(frame(4));
    harness.send(frame(5));
    harness.hello(position(5));
    expect(applied).toEqual([1, 2, 3, 4, 5]);
    expect(refreshed).toEqual([]);
    expect(gaps).toEqual([]);
    sse._reset();
  });

  it("drops live frames that duplicate replayed ones", async () => {
    const harness = make();
    const sse = await live(harness);
    harness.send(frame(4));
    harness.send(frame(4));
    harness.send(frame(5));
    harness.hello(position(5));
    harness.send(frame(4));
    harness.send(frame(5));
    harness.send(frame(6));
    expect(applied).toEqual([1, 2, 3, 4, 5, 6]);
    expect(refreshed).toEqual([]);
    expect(gaps).toEqual([]);
    sse._reset();
  });

  it("resyncs when the hello is ahead of a partial replay", async () => {
    const harness = make();
    const sse = await live(harness);
    harness.send(frame(4));
    harness.hello(position(6));
    harness.send(frame(6));
    harness.send(frame(7));
    expect(applied).toEqual([1, 2, 3, 4, 7]);
    expect(refreshed).toEqual(["results"]);
    expect(gaps).toEqual([{ topic: "room", from: 4, to: 6 }]);
    sse._reset();
  });

  it("resyncs when a replay starts past the cursor", async () => {
    const harness = make();
    const sse = await live(harness);
    harness.send(frame(5));
    harness.hello(position(5));
    expect(applied).toEqual([1, 2, 3, 5]);
    expect(refreshed).toEqual(["results"]);
    expect(gaps).toEqual([{ topic: "room", from: 3, to: 5 }]);
    sse._reset();
  });
});

describe.each([
  ["sse", sseHarness],
  ["ws", wsHarness],
])("epoch restart over %s", (_name, make) => {
  async function opened(harness: Harness) {
    const sse = start(harness);
    sse.scan(document);
    await harness.connect();
    harness.hello(position(0));
    for (const seq of [1, 2, 3]) harness.send(frame(seq));
    return sse;
  }

  it("adopts a new epoch at seq 1 on a live stream without a resync", async () => {
    const harness = make();
    const sse = await opened(harness);
    harness.send(frame(1, "f"));
    harness.send(frame(2, "f"));
    harness.send(frame(2, "f"));
    expect(applied).toEqual([1, 2, 3, 1, 2]);
    expect(refreshed).toEqual([]);
    expect(gaps).toEqual([]);
    sse._reset();
  });

  it("drops an own echo that opens the new epoch", async () => {
    const harness = make();
    const sse = await opened(harness);
    sse.remember("own");
    harness.send({ ...frame(1, "f"), request_id: "own" });
    harness.send(frame(2, "f"));
    expect(applied).toEqual([1, 2, 3, 2]);
    expect(refreshed).toEqual([]);
    sse._reset();
  });

  it("resyncs a new epoch that starts past seq 1", async () => {
    const harness = make();
    const sse = await opened(harness);
    harness.send(frame(3, "f"));
    expect(applied).toEqual([1, 2, 3, 3]);
    expect(refreshed).toEqual(["results"]);
    expect(gaps).toEqual([{ topic: "room", from: 3, to: 3 }]);
    sse._reset();
  });

  it("adopts a new epoch at seq 1 while a gap is pending", async () => {
    const harness = make();
    const sse = await opened(harness);
    harness.send(frame(5));
    harness.send(frame(1, "f"));
    expect(refreshed).toEqual(["results"]);
    expect(gaps).toEqual([{ topic: "room", from: 3, to: 5 }]);
    sse._reset();
  });

  it("resyncs a new epoch at seq 1 that arrives before the reconnect hello", async () => {
    const harness = make();
    const sse = await live(harness);
    harness.send(frame(1, "f"));
    expect(refreshed).toEqual(["results"]);
    expect(gaps).toEqual([{ topic: "room", from: 3, to: 1 }]);
    sse._reset();
  });

  it("resyncs a reconnect hello under a new epoch", async () => {
    const harness = make();
    const sse = await live(harness);
    harness.hello(position(1, "f"));
    harness.send(frame(2, "f"));
    expect(applied).toEqual([1, 2, 3, 2]);
    expect(refreshed).toEqual(["results"]);
    expect(gaps).toEqual([{ topic: "room", from: 3, to: 1 }]);
    sse._reset();
  });
});

function presence(count: number): Record<string, unknown> {
  return {
    version: "v1",
    ops: [
      { op: "event", name: "next:presence", detail: { count } },
      { op: "refresh", zone: "results" },
    ],
    assets: [],
    form: null,
    topic: "room",
  };
}

describe.each([
  ["sse", sseHarness],
  ["ws", wsHarness],
])("ephemeral frames over %s", (_name, make) => {
  async function watched(harness: Harness) {
    const sse = start(harness);
    const seen: unknown[] = [];
    sse.on("room", "next:presence", (detail, meta) =>
      seen.push({ detail, meta, current: sse.meta() }),
    );
    sse.scan(document);
    await harness.connect();
    return { sse, seen };
  }

  it("applies a snapshot right after hello and leaves the cursor alone", async () => {
    const harness = make();
    const { sse, seen } = await watched(harness);
    harness.hello(position(2, "e"));
    refreshed.length = 0;
    gaps.length = 0;
    harness.send(presence(1));
    harness.send(frame(3));
    expect(applied).toEqual([undefined, 3]);
    expect(seen).toEqual([
      {
        detail: { count: 1 },
        meta: {
          topic: "room",
          epoch: "",
          seq: undefined,
          serverTime: expect.any(Number),
        },
        current: {
          topic: "room",
          epoch: "",
          seq: undefined,
          serverTime: expect.any(Number),
        },
      },
    ]);
    expect(refreshed).toEqual([]);
    expect(gaps).toEqual([]);
    sse._reset();
  });

  it("neither gaps nor dedupes between sequenced frames", async () => {
    const harness = make();
    const { sse, seen } = await watched(harness);
    harness.hello(position(0));
    harness.send(frame(1));
    harness.send(presence(2));
    harness.send(presence(2));
    harness.send(frame(2));
    harness.send(presence(3));
    harness.send(frame(2));
    harness.send(frame(3));
    expect(applied).toEqual([1, undefined, undefined, 2, undefined, 3]);
    expect(seen.map((item) => (item as { detail: unknown }).detail)).toEqual([
      { count: 2 },
      { count: 2 },
      { count: 3 },
    ]);
    expect(refreshed).toEqual([]);
    expect(gaps).toEqual([]);
    sse._reset();
  });

  it("still detects a real gap after an ephemeral frame", async () => {
    const harness = make();
    const { sse } = await watched(harness);
    harness.hello(position(0));
    harness.send(frame(1));
    harness.send(presence(1));
    harness.send(frame(3));
    expect(applied).toEqual([1, undefined, 3]);
    expect(gaps).toEqual([{ topic: "room", from: 1, to: 3 }]);
    sse._reset();
  });
});

describe("websocket cursor across ephemeral frames", () => {
  it("subscribes again with the last sequenced position", async () => {
    const harness = wsHarness();
    const sse = start(harness);
    sse.scan(document);
    await harness.connect();
    harness.hello(position(0));
    harness.send(presence(1));
    harness.send(frame(1));
    harness.send(presence(2));
    await harness.drop();
    await harness.connect();
    expect(
      harness.subs().map((sub) => (sub as { last_seq: unknown }).last_seq),
    ).toEqual([{}, position(1)]);
    sse._reset();
  });
});

describe("websocket replay cursor", () => {
  it("subscribes again with the cursor that replayed frames advanced", async () => {
    const harness = wsHarness();
    const sse = await live(harness);
    harness.send(frame(4));
    harness.send(frame(5));
    harness.hello(position(5));
    await harness.drop();
    await harness.connect();
    expect(
      harness.subs().map((sub) => (sub as { last_seq: unknown }).last_seq),
    ).toEqual([{}, position(3), position(5)]);
    sse._reset();
  });

  it("subscribes with the replay-advanced cursor after a visibility resume", async () => {
    const harness = wsHarness();
    const visibility = manualVisibility();
    const sse = await live(harness, visibility);
    harness.send(frame(4));
    harness.hello(position(4));
    visibility.setHidden(true);
    visibility.setHidden(false);
    await harness.connect();
    expect(harness.subs().at(-1)).toEqual({
      type: "sub",
      ticket: "ticket",
      last_seq: position(4),
    });
    sse._reset();
  });
});

describe("sse event ids", () => {
  const hello = (seq: number): string =>
    event("next-hello", { protocol: 2, topics: position(seq) });
  const tagged = (id: string, data: unknown): string =>
    `id: ${id}\n${event("next-patches", data)}`;

  // Each text is the whole body of one answer, the last one left open.
  function served(...bodies: string[]): Harness {
    const fetch = (): Promise<Response> => {
      const text = bodies.shift();
      return Promise.resolve(
        new Response(
          new ReadableStream({
            start(controller) {
              controller.enqueue(new TextEncoder().encode(text));
              if (bodies.length > 0) controller.close();
            },
          }),
          { headers: { "content-type": "text/event-stream" } },
        ),
      );
    };
    return { ...sseHarness(), deps: { fetch } };
  }

  async function run(ids: boolean) {
    applied = [];
    refreshed = [];
    gaps = [];
    const say = (seq: number, id = `e:${seq}`): string =>
      ids ? tagged(id, frame(seq)) : event("next-patches", frame(seq));
    const sse = start(
      served(
        `retry: 1\n\n${hello(0)}${say(1)}${say(2)}${say(3)}`,
        `${say(4)}${hello(4)}${say(4)}${say(4, "e:9")}${say(6)}`,
      ),
    );
    sse.scan(document);
    await vi.advanceTimersByTimeAsync(10);
    sse._reset();
    return { applied, refreshed, gaps };
  }

  it("handles a message event with an id exactly like one without", async () => {
    const plain = await run(false);
    expect(plain.applied).toEqual([1, 2, 3, 4, 6]);
    expect(plain.gaps).toEqual([{ topic: "room", from: 4, to: 6 }]);
    expect(await run(true)).toEqual(plain);
  });

  it("applies an ephemeral event without an id off the cursor", async () => {
    const sse = start(
      served(
        hello(0) +
          event("next-patches", presence(1)) +
          tagged("e:1", frame(1)) +
          event("next-patches", presence(2)) +
          tagged("e:2", frame(2)),
      ),
    );
    const counts: unknown[] = [];
    sse.on("room", "next:presence", (detail) => counts.push(detail.count));
    sse.scan(document);
    await vi.advanceTimersByTimeAsync(0);
    expect(counts).toEqual([1, 2]);
    expect(applied).toEqual([undefined, 1, undefined, 2]);
    expect(refreshed).toEqual([]);
    expect(gaps).toEqual([]);
    sse._reset();
  });
});

describe("stream cursor bounds", () => {
  const cursors = (harness: Harness): unknown[] =>
    harness.subs().map((sub) => Object.keys((sub as { last_seq: object }).last_seq));

  it("drops the cursor of a topic a later hello no longer grants", async () => {
    const harness = wsHarness();
    const sse = start(harness);
    sse.scan(document);
    await harness.connect();
    harness.hello({ room: { epoch: "e", seq: 0 }, gone: { epoch: "e", seq: 0 } });
    harness.send({ ...frame(1), topic: "gone" });
    await harness.drop();
    await harness.connect();
    harness.hello(position(0));
    await harness.drop();
    await harness.connect();
    expect(cursors(harness)).toEqual([[], ["room", "gone"], ["room"]]);
    sse._reset();
  });

  it("keeps the cursor of the newest topics within the server limit", async () => {
    const harness = wsHarness();
    const sse = start(harness);
    sse.scan(document);
    await harness.connect();
    harness.hello(position(0));
    for (let i = 0; i < 70; i += 1) harness.send({ ...frame(1), topic: `t${i}` });
    await harness.drop();
    await harness.connect();
    const sent = cursors(harness)[1] as string[];
    expect(sent).toHaveLength(64);
    expect(sent[0]).toBe("t6");
    expect(sent.at(-1)).toBe("t69");
    sse._reset();
  });
});
