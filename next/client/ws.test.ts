import { afterEach, describe, expect, it, vi } from "vitest";
import { positionAt } from "./stream";
import type { Cursor, End, Position, StreamMeta, TransportSink } from "./stream";
import { streamSeams } from "./test-doubles";
import { createWebSocketTransport } from "./ws";
import type { Reply } from "./wire";
import type { WebSocketAdapter, WsTransportDeps } from "./ws";

function harness(over: Partial<WsTransportDeps> = {}) {
  const fetch =
    vi.fn<(...args: Parameters<typeof globalThis.fetch>) => Promise<Response>>();
  const sockets: {
    url: string;
    open(): void;
    message(body: unknown): void;
    say(frame: object): void;
    close(code: number): void;
    refuse(code: number, reason?: string): void;
    sent: string[];
    control: { close: ReturnType<typeof vi.fn> };
  }[] = [];
  const socket: WebSocketAdapter = {
    open(url, onOpen, onMessage, onClose) {
      const item = {
        url,
        open: () => onOpen((body) => item.sent.push(body)),
        message: onMessage,
        say: (frame: object) => onMessage(JSON.stringify(frame)),
        close: onClose,
        refuse: (code: number, reason = "auth") => {
          item.say({ type: "error", code: reason });
          onClose(code);
        },
        sent: [] as string[],
        control: { close: vi.fn() },
      };
      sockets.push(item);
      return item.control;
    },
  };
  const ended = vi.fn<(end: End) => void>();
  const sink = {
    open: vi.fn(),
    alive: vi.fn(),
    patches: vi.fn(),
    hello: vi.fn(),
    skip: vi.fn(),
    clock: vi.fn(),
    ended,
  } satisfies TransportSink;
  fetch.mockImplementation(async () => grant());
  const transport = createWebSocketTransport({
    ...streamSeams,
    fetch,
    socket,
    origin: "https://example.test",
    ...over,
  });
  return { transport, fetch, sockets, sink };
}

const at = (...topics: [string, Cursor][]): Position => positionAt(topics);

const STREAM = "https://example.test/stream/";
const open = (made: ReturnType<typeof harness>, position = at()) =>
  made.transport.open(STREAM, made.sink, position);

async function settle(): Promise<void> {
  for (let i = 0; i < 20; i += 1) await Promise.resolve();
}

function grant(url = "/_next/ws/", parts: Record<string, unknown> = {}) {
  return Response.json({
    protocol: 2,
    transport: "ws",
    ticket: "signed-ticket",
    url,
    expires_in: 60,
    ...parts,
  });
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("WebSocket stream transport", () => {
  it("negotiates over the guarded URL and forwards protocol frames", async () => {
    const made = harness();
    open(made, at(["poll:4", ["a", 9]]));
    await settle();

    expect(made.fetch).toHaveBeenCalledWith(
      STREAM,
      expect.objectContaining({
        method: "GET",
        credentials: "same-origin",
        headers: {
          "X-Next-Transport": "ws",
          Accept: "application/json",
        },
      }),
    );
    expect(made.sockets[0]!.url).toBe("wss://example.test/_next/ws/");
    made.sockets[0]!.open();
    expect(JSON.parse(made.sockets[0]!.sent[0]!)).toEqual({
      type: "sub",
      ticket: "signed-ticket",
      last_seq: { "poll:4": { epoch: "a", seq: 9 } },
    });
    const hello = {
      type: "hello",
      topics: { "poll:4": { epoch: "a", seq: 9 } },
      server_time: 1000,
    };
    made.sockets[0]!.say(hello);
    made.sockets[0]!.say({ type: "patches", data: 'seq=10 {"not": json' });
    made.sockets[0]!.say({ type: "skip", topic: "poll:4", epoch: "a", seq: 11 });
    made.sockets[0]!.say({ type: "ping", server_time: 1200 });
    made.sockets[0]!.say({ type: "ping" });
    made.sockets[0]!.say({ type: "unknown", data: {} });
    made.sockets[0]!.say({ type: "patches" });
    made.sockets[0]!.say({ type: "patches", data: { seq: 12 } });
    made.sockets[0]!.say({ type: "patches", data: [1] });
    made.sockets[0]!.message({ type: "patches" });
    expect(made.sink.hello).toHaveBeenCalledExactlyOnceWith(JSON.stringify(hello));
    expect(made.sink.patches.mock.calls).toEqual([
      ['seq=10 {"not": json'],
      [{ seq: 12 }],
    ]);
    expect(made.sink.skip).toHaveBeenCalledWith(
      '{"type":"skip","topic":"poll:4","epoch":"a","seq":11}',
    );
    expect(made.sink.clock.mock.calls).toEqual([[1200], [undefined]]);
    expect(made.sockets[0]!.sent.slice(1)).toEqual([
      '{"type":"pong"}',
      '{"type":"pong"}',
    ]);
    expect(made.sink.alive).toHaveBeenCalledTimes(9);
    expect(made.sink.ended).not.toHaveBeenCalled();
  });

  const typed = (type: string) => (): Response =>
    new Response("event: next-hello\n", { headers: { "Content-Type": type } });
  it.each<[string, () => Response, End["verdict"]]>([
    ["401", () => new Response("", { status: 401 }), "refusal"],
    ["403", () => new Response("", { status: 403 }), "refusal"],
    ["406", () => new Response("", { status: 406 }), "refusal"],
    ["500", () => new Response("", { status: 500 }), "silence"],
    ["429", () => new Response("", { status: 429 }), "silence"],
    ["an event stream", typed("text/event-stream"), "refusal"],
    ["a page", typed("text/html; charset=utf-8"), "silence"],
    ["nothing", () => new Response(null), "silence"],
    ["a ticket off the origin", () => grant("https://x.test/ws/"), "refusal"],
    ["a ticket to no URL", () => grant("http://["), "refusal"],
    ["a ticket without a text", () => grant("/", { ticket: "" }), "refusal"],
    ["another protocol", () => grant("/", { protocol: 1 }), "refusal"],
  ])("tells how %s answered in place of a ticket", async (_name, answer, verdict) => {
    const made = harness();
    made.fetch.mockImplementation(async () => answer());
    made.transport.open(STREAM, made.sink, at());
    await settle();
    // Nothing of it speaks against the socket, which was never opened.
    expect(made.sink.ended).toHaveBeenCalledExactlyOnceWith({ verdict });
    // An answer that goes on, as an event stream does, is let go of.
    expect(made.fetch.mock.calls[0]![1]!.signal!.aborted).toBe(true);
    expect(made.sockets).toHaveLength(0);
  });

  it("tells the pause an overload named", async () => {
    const heed = vi.fn(() => 2000);
    const made = harness({ wire: { ...streamSeams.wire, heed } });
    const busy = new Response("", { status: 503 });
    made.fetch.mockResolvedValue(busy);
    made.transport.open(STREAM, made.sink, at());
    await settle();
    expect(heed).toHaveBeenCalledWith(busy);
    expect(made.sink.ended).toHaveBeenCalledWith({ verdict: "silence", retry: 2000 });
  });

  it.each([
    ["the network", new TypeError("network down")],
    ["something that aborts it", new DOMException("aborted", "AbortError")],
  ])("tells silence for a negotiation %s ends", async (_name, error) => {
    const made = harness();
    made.fetch.mockRejectedValue(error);
    made.transport.open(STREAM, made.sink, at());
    await settle();
    expect(made.sink.ended).toHaveBeenCalledExactlyOnceWith({ verdict: "silence" });
  });

  it("asks an address of another origin for nothing", async () => {
    const made = harness();
    made.transport.open("https://live.test/stream/", made.sink, at());
    await settle();
    expect(made.fetch).not.toHaveBeenCalled();
    expect(made.sink.ended.mock.calls[0]![0].verdict).toBe("refusal");
  });

  it.each([
    ["the reply", () => new Promise<Response>(() => undefined)],
    [
      "the body of the ticket",
      () =>
        Promise.resolve(
          new Response(new ReadableStream(), {
            headers: { "Content-Type": "application/json" },
          }),
        ),
    ],
  ])("blames the socket for a ticket late as %s stalls", async (_name, answer) => {
    vi.useFakeTimers();
    const made = harness();
    made.fetch.mockImplementation(answer);
    open(made);
    await vi.advanceTimersByTimeAsync(4999);
    expect(made.sink.ended).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(made.sink.ended).toHaveBeenCalledExactlyOnceWith({
      verdict: "silence",
      vain: true,
    });
    expect(made.fetch.mock.calls[0]![1]!.signal!.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("gives the hello a time of its own once the ticket is read", async () => {
    vi.useFakeTimers();
    const made = harness();
    made.fetch.mockImplementation(
      () => new Promise((resolve) => void setTimeout(() => resolve(grant()), 4000)),
    );
    open(made);
    await vi.advanceTimersByTimeAsync(8999);
    expect(made.sockets).toHaveLength(1);
    expect(made.sink.ended).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(made.sink.ended).toHaveBeenCalledOnce();
  });

  it("keeps a ticket for the same position until it expires", async () => {
    vi.useFakeTimers();
    const made = harness();
    const position = at();
    const open = async (): Promise<void> => {
      made.transport.open(STREAM, made.sink, position);
      await settle();
    };
    await open();
    made.sockets[0]!.open();
    made.sockets[0]!.say({ type: "hello", topics: {} });
    made.sockets[0]!.close(1006);
    await open();
    made.sockets[1]!.open();
    made.sockets[1]!.say({ type: "error", code: "busy", retry: 5 });
    made.sockets[1]!.close(1013);
    await open();
    made.sockets[2]!.close(1012);
    await open();
    expect(made.fetch).toHaveBeenCalledOnce();
    expect(made.sockets).toHaveLength(4);
    made.transport.open(STREAM, made.sink, at());
    await settle();
    expect(made.fetch).toHaveBeenCalledTimes(2);
    vi.advanceTimersByTime(60_000);
    await open();
    expect(made.fetch).toHaveBeenCalledTimes(3);
  });

  it("blames a lost handshake on the socket only with a ticket just drawn", async () => {
    const made = harness();
    const position = at();
    const lost = async (code: number): Promise<End> => {
      made.transport.open(STREAM, made.sink, position);
      await settle();
      made.sockets.at(-1)!.close(code);
      return made.sink.ended.mock.lastCall![0];
    };
    await lost(1012);
    expect(await lost(1006)).toEqual({ verdict: "silence" });
    expect(made.fetch).toHaveBeenCalledOnce();
    expect(await lost(1006)).toEqual({ verdict: "silence", vain: true });
    expect(await lost(1006)).toEqual({ verdict: "silence", vain: true });
    expect(made.fetch).toHaveBeenCalledTimes(3);
  });

  it("draws a new ticket for a kept one the server refuses, then gives in", async () => {
    const made = harness();
    const position = at();
    made.transport.open(STREAM, made.sink, position);
    await settle();
    made.sockets[0]!.close(1012);
    made.sink.ended.mockClear();
    made.transport.open(STREAM, made.sink, position);
    await settle();
    made.sockets[1]!.open();
    made.sockets[1]!.refuse(4401);
    await settle();
    expect(made.fetch).toHaveBeenCalledTimes(2);
    expect(made.sink.ended).not.toHaveBeenCalled();
    // The close of the socket let go of says nothing of the one that took its place.
    made.sockets[1]!.close(4403);
    made.sockets[1]!.say({ type: "hello", topics: {} });
    made.sockets[1]!.open();
    expect(made.sink.hello).not.toHaveBeenCalled();
    made.sockets[2]!.refuse(4401);
    expect(made.sink.ended).toHaveBeenCalledExactlyOnceWith({
      verdict: "refusal",
      code: "auth",
    });
  });

  it.each<[string, number, Partial<End>]>([
    ["before a hello", 4403, { verdict: "refusal", code: "auth" }],
    ["before a hello", 4401, { verdict: "refusal", code: "auth" }],
    ["before a hello", 1006, { verdict: "silence", vain: true }],
    ["before a hello", 1012, { verdict: "silence", retry: 1500 }],
    ["after a hello", 4401, { verdict: "silence", retry: 0 }],
    ["after a hello", 4400, { verdict: "silence", vain: true }],
    ["after a hello", 1001, { verdict: "silence", retry: 3500 }],
  ])("tells a close %s with %i apart", async (when, code, end) => {
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    const made = harness();
    made.transport.open(STREAM, made.sink, at());
    await settle();
    made.sockets[0]!.open();
    if (when === "after a hello")
      made.sockets[0]!.say({ type: "hello", topics: {}, reconnect: 7000 });
    made.sockets[0]!.close(code);
    made.sockets[0]!.close(1006);
    expect(made.sink.ended).toHaveBeenCalledExactlyOnceWith(end);
    expect(made.sockets[0]!.control.close).toHaveBeenCalledOnce();
  });

  it("returns within the time the last hello named, also where the next socket says none", async () => {
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    const made = harness();
    made.transport.open(STREAM, made.sink, at());
    await settle();
    made.sockets[0]!.open();
    made.sockets[0]!.say({ type: "hello", topics: {}, reconnect: 7000 });
    made.transport.open("https://example.test/other/", made.sink, at());
    await settle();
    made.sockets[1]!.close(1012);
    expect(made.sink.ended).toHaveBeenCalledWith({ verdict: "silence", retry: 3500 });
  });

  it("tells the pause a frame named, also where no close follows it", async () => {
    vi.useFakeTimers();
    const made = harness();
    made.transport.open(STREAM, made.sink, at());
    await settle();
    made.sockets[0]!.open();
    made.sockets[0]!.say({ type: "error", code: "busy", retry: 1200 });
    await vi.advanceTimersByTimeAsync(5000);
    expect(made.sink.ended).toHaveBeenCalledExactlyOnceWith({
      verdict: "silence",
      retry: 1200,
    });
  });

  it("ignores a negotiation that ends after the pipe was closed", async () => {
    const made = harness();
    let reject: (reason: Error) => void = () => undefined;
    let resolve: (response: Response) => void = () => undefined;
    made.fetch.mockImplementation(
      () => new Promise((ok, no) => ([resolve, reject] = [ok, no])),
    );
    made.transport.open(STREAM, made.sink, at()).close();
    reject(new Error("late network error"));
    made.transport.open(STREAM, made.sink, at()).close();
    resolve(grant());
    await settle();
    expect(made.sockets).toHaveLength(0);
    expect(made.sink.ended).not.toHaveBeenCalled();
  });

  it("does not open a socket for a pipe closed as its ticket was read", async () => {
    const made = harness();
    const answer = grant();
    const read = answer.json.bind(answer);
    made.fetch.mockResolvedValue(answer);
    const pipe = open(made);
    vi.spyOn(answer, "json").mockImplementation(() => {
      pipe.close();
      return read();
    });
    await settle();
    expect(made.fetch).toHaveBeenCalledOnce();
    expect(made.sockets).toHaveLength(0);
    expect(made.sink.ended).not.toHaveBeenCalled();
  });

  it("takes a malformed frame for the word of another server", async () => {
    const made = harness();
    made.transport.open(STREAM, made.sink, at());
    await settle();
    made.sockets[0]!.open();
    made.sockets[0]!.message("not-json");
    expect(made.sockets[0]!.control.close).toHaveBeenCalledOnce();
    expect(made.sink.ended).toHaveBeenCalledExactlyOnceWith({ verdict: "refusal" });
  });

  it("uses the browser fetch and socket adapters by default", async () => {
    class FakeWebSocket {
      static latest: FakeWebSocket | undefined;
      onopen: (() => void) | null = null;
      onmessage: ((event: { data: unknown }) => void) | null = null;
      onclose: ((event: { code: number }) => void) | null = null;
      onerror: (() => void) | null = null;
      send = vi.fn();
      close = vi.fn();
      constructor(readonly url: string) {
        FakeWebSocket.latest = this;
      }
    }
    vi.stubGlobal("WebSocket", FakeWebSocket);
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(grant());
    const { origin, host } = globalThis.location;
    const transport = createWebSocketTransport({ ...streamSeams, origin });
    const pipe = transport.open(`${origin}/stream/`, harness().sink, at());
    await settle();
    expect(fetch).toHaveBeenCalledOnce();
    expect(FakeWebSocket.latest?.url).toBe(`ws://${host}/_next/ws/`);
    FakeWebSocket.latest?.onopen?.();
    pipe.close();
    vi.unstubAllGlobals();
  });

  it("accepts an HTTP grant and tolerates duplicate closes", async () => {
    const origin = "http://example.test";
    const made = harness({ origin });
    const pipe = made.transport.open(`${origin}/stream/`, made.sink, at());
    await settle();
    expect(made.sockets[0]!.url).toBe("ws://example.test/_next/ws/");
    pipe.close();
    pipe.close();
    made.sockets[0]!.open();
    expect(made.sockets[0]!.sent).toEqual([]);
    expect(made.sockets[0]!.control.close).toHaveBeenCalledOnce();
  });

  it("ignores non-record frames and errors it does not know", async () => {
    const made = harness();
    const pipe = made.transport.open(STREAM, made.sink, at());
    await settle();
    made.sockets[0]!.open();
    made.sockets[0]!.message("null");
    made.sockets[0]!.say({ type: "error", data: { code: "other" } });
    expect(made.sink.ended).not.toHaveBeenCalled();
    pipe.close();
  });

  it("accepts a JSON reply whose content type carries parameters", async () => {
    const made = harness();
    const { body } = grant();
    const headers = { "Content-Type": "Application/JSON; charset=utf-8" };
    made.fetch.mockResolvedValue(new Response(body, { headers }));
    made.transport.open(STREAM, made.sink, at());
    await settle();
    expect(made.sockets).toHaveLength(1);
  });

  it("drops an accepted socket that sends no hello in time", async () => {
    vi.useFakeTimers();
    const made = harness();
    made.transport.open(STREAM, made.sink, at());
    await settle();
    made.sockets[0]!.open();
    await vi.advanceTimersByTimeAsync(1000);
    made.sockets[0]!.say({ type: "ping", server_time: 1 });
    await vi.advanceTimersByTimeAsync(3999);
    expect(made.sockets[0]!.control.close).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(made.sockets[0]!.control.close).toHaveBeenCalledOnce();
    expect(made.sink.ended).toHaveBeenCalledExactlyOnceWith({
      verdict: "silence",
      vain: true,
    });
  });

  it("leaves no timer behind a pipe that was closed or refused", async () => {
    vi.useFakeTimers();
    const made = harness();
    const first = made.transport.open(STREAM, made.sink, at());
    await settle();
    made.sockets[0]!.open();
    made.sockets[0]!.say({ type: "hello", topics: {}, heartbeat: 1 });
    first.close();
    made.transport.open(STREAM, made.sink, at());
    await settle();
    made.sockets[1]!.refuse(4403);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("reads an auth frame that no close follows as a 4401", async () => {
    vi.useFakeTimers();
    const made = harness();
    made.transport.open(STREAM, made.sink, at());
    await settle();
    made.sockets[0]!.open();
    made.sockets[0]!.say({ type: "hello", topics: {}, heartbeat: 1 });
    made.sockets[0]!.say({ type: "error", code: "auth" });
    await vi.advanceTimersByTimeAsync(4999);
    expect(made.sink.ended).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(made.sockets[0]!.control.close).toHaveBeenCalledOnce();
    expect(made.sink.ended).toHaveBeenCalledExactlyOnceWith({
      verdict: "silence",
      retry: 0,
    });
  });
});

async function subscribed(
  topics: unknown = { room: {} },
  limits: Record<string, unknown> = { tunnel: {} },
) {
  const made = harness();
  const position = at();
  const open = async () => {
    const pipe = made.transport.open(STREAM, made.sink, position);
    await settle();
    return pipe;
  };
  const control = await open();
  const socket = made.sockets[0]!;
  const greet = (to = socket): void => {
    to.open();
    to.say({ type: "hello", topics, heartbeat: 0, ...limits });
  };
  greet();
  const last = (): Record<string, unknown> =>
    JSON.parse(socket.sent[socket.sent.length - 1]!) as Record<string, unknown>;
  const reply = (frame: Record<string, unknown>): void =>
    socket.say({ id: last().id, ...frame });
  return {
    made,
    transport: made.transport,
    control,
    socket,
    last,
    reply,
    // Open the stream anew as its owner does after an end, and bring it to a hello.
    async again() {
      const pipe = await open();
      const next = made.sockets.at(-1)!;
      greet(next);
      return { pipe, next };
    },
  };
}

function formBody(entries: [string, string | Blob][]): FormData {
  const body = new FormData();
  for (const [key, value] of entries) body.append(key, value);
  return body;
}

describe("WebSocket connection id", () => {
  const meta = (topic: string): StreamMeta => ({
    topic,
    epoch: "e",
    seq: 1,
    serverTime: 0,
  });

  it("names the connection a hello announced for the topics it holds", async () => {
    const s = await subscribed({ room: {} }, { connection: "c-1" });
    expect(s.transport.tag(meta("room")).connection).toBe("c-1");
    expect(s.transport.tag(meta("other")).connection).toBeUndefined();
    expect(s.transport.tag(undefined)).toBeUndefined();
    s.socket.say({ type: "hello", topics: { room: {} } });
    expect(s.transport.tag(meta("room")).connection).toBeUndefined();
    s.control.close();
  });

  it("names no connection once the socket is gone", async () => {
    const s = await subscribed({ room: {} }, { connection: "c-1" });
    s.socket.refuse(4403);
    expect(s.transport.tag(meta("room")).connection).toBeUndefined();
  });
});

describe("WebSocket upstream events", () => {
  it("sends an up frame and resolves with the ack", async () => {
    const s = await subscribed();
    const sent = s.transport.up("room", "typing", { user: 1 });
    expect(s.last()).toEqual({
      type: "up",
      topic: "room",
      name: "typing",
      data: { user: 1 },
      id: expect.any(String),
    });
    s.reply({ type: "ack", ok: true });
    await expect(sent).resolves.toBe(true);
    const refused = s.transport.up("room", "typing", null);
    s.reply({ type: "ack", ok: false, error: "denied" });
    await expect(refused).resolves.toBe(false);
    s.control.close();
  });

  it("resolves false without a subscribed socket for the topic", async () => {
    await expect(harness().transport.up("room", "typing", {})).resolves.toBe(false);
    const s = await subscribed();
    await expect(s.transport.up("other", "typing", {})).resolves.toBe(false);
    expect(s.socket.sent.map((body) => JSON.parse(body).type)).toEqual(["sub"]);
    s.control.close();
  });

  it("takes no topics from a hello that lists none", async () => {
    const s = await subscribed(["room"]);
    await expect(s.transport.up("room", "typing", {})).resolves.toBe(false);
    s.control.close();
  });

  it("resolves false when the ack does not come in time and ignores it later", async () => {
    vi.useFakeTimers();
    const s = await subscribed();
    const sent = s.transport.up("room", "typing", {});
    const id = s.last().id;
    await vi.advanceTimersByTimeAsync(5000);
    await expect(sent).resolves.toBe(false);
    s.socket.say({ type: "ack", id, ok: true });
    s.socket.say({ type: "error", code: "limit" });
    expect(s.made.sink.ended).not.toHaveBeenCalled();
    s.control.close();
  });

  it("waits for an ack as long as the hello's upstream timeout plus a margin", async () => {
    vi.useFakeTimers();
    const s = await subscribed({ room: {} }, { upstream: { timeout: 10 } });
    let done = false;
    const sent = s.transport.up("room", "typing", {});
    const { id } = s.last();
    void sent.then(() => (done = true));
    for (let i = 0; i < 14; i += 1) {
      await vi.advanceTimersByTimeAsync(1000);
      s.socket.say({ type: "ping" });
    }
    expect(done).toBe(false);
    s.socket.say({ type: "ack", id, ok: true });
    await expect(sent).resolves.toBe(true);
    const late = s.transport.up("room", "typing", {});
    for (let i = 0; i < 15; i += 1) {
      await vi.advanceTimersByTimeAsync(1000);
      s.socket.say({ type: "ping" });
    }
    await expect(late).resolves.toBe(false);
    s.control.close();
  });

  it("resolves false when the socket closes before the ack", async () => {
    const s = await subscribed();
    const sent = s.transport.up("room", "typing", {});
    s.socket.close(1006);
    await expect(sent).resolves.toBe(false);
    await expect(s.transport.up("room", "typing", {})).resolves.toBe(false);
  });

  it("resolves false for an event larger than an inbound frame", async () => {
    const s = await subscribed();
    await expect(s.transport.up("room", "typing", "x".repeat(65536))).resolves.toBe(
      false,
    );
    expect(s.socket.sent).toHaveLength(1);
    s.control.close();
  });

  it("ignores a hello and an ack that arrive before the socket opened", async () => {
    const made = harness();
    const pipe = made.transport.open(STREAM, made.sink, at());
    await settle();
    made.sockets[0]!.say({ type: "hello", topics: { room: {} } });
    made.sockets[0]!.say({ type: "ack", id: "1", ok: true });
    await expect(made.transport.up("room", "typing", {})).resolves.toBe(false);
    pipe.close();
  });

  it("drops the socket the server denied, so events report false", async () => {
    const s = await subscribed();
    s.socket.refuse(4403);
    await expect(s.transport.up("room", "typing", {})).resolves.toBe(false);
  });
});

describe("WebSocket sign of life", () => {
  const pings = (socket: { sent: string[] }): number =>
    socket.sent.filter((body) => body === '{"type":"ping"}').length;

  it("asks a socket nothing while it owes nothing", async () => {
    vi.useFakeTimers();
    const s = await subscribed();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(pings(s.socket)).toBe(0);
    s.control.close();
  });

  it("ends a socket that gives none within five seconds of a probe", async () => {
    vi.useFakeTimers();
    const s = await subscribed();
    s.control.probe!();
    await vi.advanceTimersByTimeAsync(4999);
    s.socket.say({ type: "error", code: "unsupported" });
    await vi.advanceTimersByTimeAsync(60_000);
    expect(s.made.sink.ended).not.toHaveBeenCalled();
    s.control.probe!();
    await vi.advanceTimersByTimeAsync(5000);
    expect(s.made.sink.ended).toHaveBeenCalledExactlyOnceWith({
      verdict: "silence",
      vain: true,
    });
  });

  it("watches for the replies it owes and counts the silence from the first", async () => {
    vi.useFakeTimers();
    const s = await subscribed({ room: {} }, { tunnel: { repeats: true } });
    const post = { method: "POST", body: "" };
    const first = s.transport.http("https://example.test/f/", post);
    await vi.advanceTimersByTimeAsync(6000);
    const second = s.transport.http("https://example.test/f/", post);
    expect(pings(s.socket)).toBe(2);
    await vi.advanceTimersByTimeAsync(1500);
    const lost = { reason: "closed" };
    await expect(Promise.all([first, second])).resolves.toEqual([lost, lost]);
    expect(s.made.sink.ended).toHaveBeenCalledOnce();
  });
});

describe("WebSocket close with replies in flight", () => {
  const target = "https://example.test/_next/form/u1/";
  const post = { method: "POST", body: "" };

  it("keeps the socket until a tunneled reply lands and only answers pings", async () => {
    const s = await subscribed();
    const reply = s.transport.http(target, post);
    const id = s.last().id;
    const sent = s.socket.sent.length;
    s.control.close();
    expect(s.socket.control.close).not.toHaveBeenCalled();
    expect(s.transport.http(target, post)).toBeUndefined();
    await expect(s.transport.up("room", "typing", {})).resolves.toBe(false);
    s.socket.say({ type: "patches", data: { seq: 1 } });
    s.socket.say({ type: "ping" });
    s.socket.message("{");
    s.socket.say({ type: "http", id, status: 204 });
    await expect(reply).resolves.toMatchObject({ response: { status: 204 } });
    expect(s.socket.control.close).toHaveBeenCalledOnce();
    expect(s.socket.sent.slice(sent)).toEqual(['{"type":"pong"}']);
    expect(s.made.sink.patches).not.toHaveBeenCalled();
    expect(s.made.sink.ended).not.toHaveBeenCalled();
    s.control.close();
    expect(s.socket.control.close).toHaveBeenCalledOnce();
  });

  it("drains a pending up ack before the socket goes", async () => {
    const s = await subscribed();
    const sent = s.transport.up("room", "typing", {});
    const id = s.last().id;
    s.control.close();
    expect(s.socket.control.close).not.toHaveBeenCalled();
    s.socket.say({ type: "ack", id, ok: true });
    await expect(sent).resolves.toBe(true);
    expect(s.socket.control.close).toHaveBeenCalledOnce();
  });

  it("closes the socket once the tunnel timeout gives up on the reply", async () => {
    vi.useFakeTimers();
    const s = await subscribed({ room: {} }, { tunnel: { timeout: 2 } });
    const reply = s.transport.http(target, post);
    s.control.close();
    await vi.advanceTimersByTimeAsync(6000);
    s.socket.say({ type: "pong" });
    await vi.advanceTimersByTimeAsync(999);
    expect(s.socket.control.close).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await expect(reply).resolves.toEqual({ reason: "timeout" });
    expect(s.socket.control.close).toHaveBeenCalledOnce();
  });

  it("closes at once without a reply in flight and for a socket known dead", async () => {
    const quiet = await subscribed();
    quiet.control.close();
    expect(quiet.socket.control.close).toHaveBeenCalledOnce();
    const dead = await subscribed();
    const reply = dead.transport.http(target, post);
    dead.control.close(true);
    expect(dead.socket.control.close).toHaveBeenCalledOnce();
    await expect(reply).resolves.toMatchObject({ reason: "closed" });
  });
});

describe("WebSocket request tunnel", () => {
  const target = "https://example.test/_next/form/u1/?step=2";

  it("sends a form post as an http frame with its tunnel headers", async () => {
    const s = await subscribed();
    const reply = s.transport.http(
      target,
      {
        method: "POST",
        headers: new Headers({
          "X-Next-Request": "1",
          "X-Next-Request-Id": "r1",
          "X-CSRFToken": "tok",
          Accept: "application/json",
          "Content-Type": "multipart/form-data",
        }),
        body: formBody([
          ["title", "a b&c"],
          ["n", "1"],
        ]),
      },
      "X-CSRFToken",
    );
    expect(s.last()).toEqual({
      type: "http",
      id: expect.any(String),
      method: "POST",
      path: "/_next/form/u1/?step=2",
      headers: {
        "x-next-request": "1",
        "x-next-request-id": "r1",
        "x-csrftoken": "tok",
        accept: "application/json",
        "content-type": "application/x-www-form-urlencoded;charset=UTF-8",
      },
      body: "title=a+b%26c&n=1",
    });
    s.reply({
      type: "http",
      status: 200,
      headers: { "content-type": "application/vnd.next.patches+json" },
      body: '{"ops":[]}',
    });
    const { response, redirected } = (await reply) as Reply;
    expect(response.status).toBe(200);
    expect(redirected).toBe(false);
    expect(response.headers.get("content-type")).toBe(
      "application/vnd.next.patches+json",
    );
    await expect(response.text()).resolves.toBe('{"ops":[]}');
    void s.transport.http(
      target,
      { method: "POST", headers: { "X-XSRF-Token": "xs" } },
      "X-XSRF-TOKEN",
    );
    expect(s.last().headers).toEqual({ "x-xsrf-token": "xs" });
    s.control.close();
  });

  it.each([
    [{ Authorization: "secret" }, "X-CSRFToken"],
    [{ "X-Other": "1", "X-Next-Request": "1" }, "X-CSRFToken"],
    [{ "X-CSRFToken": "tok" }, "X-XSRF-TOKEN"],
    [{ "X-CSRFToken": "tok" }, undefined],
  ])(
    "leaves a request with a foreign header %j to plain HTTP",
    async (headers, csrf) => {
      const s = await subscribed();
      expect(
        s.transport.http(target, { method: "POST", headers }, csrf),
      ).toBeUndefined();
      expect(s.socket.sent).toHaveLength(1);
      s.control.close();
    },
  );

  it("carries a text, url-encoded or empty body as it is", async () => {
    const s = await subscribed();
    void s.transport.http(target, { method: "POST", body: '{"a":1}' });
    expect(s.last().body).toBe('{"a":1}');
    expect(s.last().headers).toEqual({});
    void s.transport.http(target, {
      method: "POST",
      body: new URLSearchParams([["a", "1"]]),
    });
    expect(s.last().body).toBe("a=1");
    void s.transport.http(target, { method: "POST" });
    expect(s.last().body).toBe("");
    void s.transport.http(target, { method: "POST", body: null });
    expect(s.last().body).toBe("");
    s.control.close();
  });

  it("leaves files, binary and oversized bodies to plain HTTP", async () => {
    const s = await subscribed();
    const file = new File(["data"], "a.txt");
    expect(
      s.transport.http(target, { method: "POST", body: formBody([["f", file]]) }),
    ).toBeUndefined();
    expect(s.transport.http(target, { method: "POST", body: new Blob(["x"]) })).toBe(
      undefined,
    );
    expect(
      s.transport.http(target, { method: "POST", body: "x".repeat(65536) }),
    ).toBeUndefined();
    expect(s.socket.sent).toHaveLength(1);
    s.control.close();
  });

  it("leaves a request to plain HTTP without an open socket", () => {
    const { transport } = harness();
    expect(transport.http(target, { method: "POST", body: "" })).toBeUndefined();
  });

  it("refuses a redirect off the origin like a same-origin fetch", async () => {
    const s = await subscribed();
    const reply = s.transport.http(target, { method: "POST", body: "" });
    s.reply({
      type: "http",
      status: 302,
      headers: { location: "https://evil.test/" },
      body: "",
    });
    await expect(reply).rejects.toThrow(TypeError);
    const local = s.transport.http(target, { method: "POST", body: "" });
    s.reply({ type: "http", status: 303, headers: { location: "//example.test/x" } });
    expect(((await local) as Reply).url).toBe("https://example.test/x");
    s.control.close();
  });

  it("refuses a redirect to a location that parses as no URL like a fetch", async () => {
    const s = await subscribed();
    const reply = s.transport.http(target, { method: "POST", body: "" });
    s.reply({ type: "http", status: 302, headers: { location: "https://[::1" } });
    await expect(reply).rejects.toThrow("cross-origin redirect refused");
    s.control.close();
  });

  it("marks a redirect so the wire navigates to its location", async () => {
    const s = await subscribed();
    const reply = s.transport.http(target, { method: "POST", body: "" });
    s.reply({ type: "http", status: 302, headers: { location: "/done/" }, body: "" });
    const response = (await reply) as Reply;
    expect(response.redirected).toBe(true);
    expect(response.url).toBe("https://example.test/done/");
    expect(response.response.redirected).toBe(false);
    const moved = s.transport.http(target, { method: "POST", body: "" });
    s.reply({ type: "http", status: 304 });
    const unchanged = (await moved) as Reply;
    expect([unchanged.redirected, unchanged.url]).toEqual([false, ""]);
    await expect(unchanged.response.text()).resolves.toBe("");
    const located = s.transport.http(target, { method: "POST", body: "" });
    s.reply({ type: "http", status: 201, headers: { location: "/new/" } });
    expect(((await located) as Reply).redirected).toBe(false);
    s.control.close();
  });

  it.each([
    [{ status: 0, error: "http_only", retry: false }, "http_only"],
    [{ status: 0, error: "timeout", retry: false }, "timeout"],
    [{ status: 0, error: "limit" }, "limit"],
  ])("names why a request the server ran got no reply %j", async (frame, reason) => {
    const s = await subscribed({ room: {} }, { tunnel: { repeats: true } });
    const reply = s.transport.http(target, { method: "POST", body: "" });
    s.reply({ type: "http", ...frame });
    await expect(reply).resolves.toEqual({ reason });
    s.control.close();
  });

  it.each([
    [{ error: "unknown" }, "unknown"],
    [{ status: 42 }, "range"],
  ])("rejects a malformed reply %j", async (frame, error) => {
    const s = await subscribed();
    const reply = s.transport.http(target, { method: "POST", body: "" });
    s.reply({ type: "http", ...frame });
    await expect(reply).rejects.toThrow(error);
    s.control.close();
  });

  it.each([
    [{}, 0],
    [{ repeats: "yes" }, 0],
    [{ repeats: true }, 1],
  ])(
    "repeats a form whose reply went with the socket only where %j lets it",
    async (tunnel, times) => {
      const s = await subscribed({ room: {} }, { tunnel });
      const init: RequestInit = { method: "POST", body: "" };
      const answer = new Response("done");
      const resend = vi.fn(async () => answer);
      const reply = s.transport.http(target, init, undefined, resend);
      s.socket.close(1006);
      const redirected = false;
      await expect(reply).resolves.toEqual(
        times ? { response: answer, url: "", redirected } : { reason: "closed" },
      );
      expect(resend).toHaveBeenCalledTimes(times);
      expect(new Headers(init.headers).get("X-Next-Repeat")).toBe(times ? "1" : null);
    },
  );

  it("ignores a reply with an id it never sent", async () => {
    const s = await subscribed();
    const reply = s.transport.http(target, { method: "POST", body: "" });
    s.socket.say({ type: "http", id: "nope", status: 200 });
    s.control.close();
    s.socket.say({ type: "http", id: "nope", status: 200 });
    expect(s.socket.control.close).not.toHaveBeenCalled();
    s.socket.close(1006);
    await expect(reply).resolves.toMatchObject({ reason: "closed" });
    expect(s.socket.control.close).toHaveBeenCalledOnce();
  });
});

describe("WebSocket tunnel refusals", () => {
  const target = "https://example.test/_next/form/u1/";
  const post = { method: "POST", body: "" };
  const STALE = { type: "http", status: 0, error: "stale", retry: true };
  const NEW: End = { verdict: "answer", retry: 0 };
  const kinds = (socket: { sent: string[] }): unknown[] =>
    socket.sent.map((body) => JSON.parse(body).type);
  const lastId = (socket: { sent: string[] }): string =>
    (JSON.parse(socket.sent.at(-1)!) as { id: string }).id;

  it.each(["limit", "transport", "path", "method", "headers", "body"])(
    "leaves a request the server did not run to fetch on %s",
    async (error) => {
      const s = await subscribed();
      const reply = s.transport.http(target, post);
      s.reply({ type: "http", status: 0, error, retry: true });
      await expect(reply).resolves.toBeUndefined();
      expect(s.transport.http(target, post)).toBeInstanceOf(Promise);
      expect(s.made.fetch).toHaveBeenCalledOnce();
      s.control.close();
    },
  );

  it("keeps a socket stale twice in a row on fetch without reconnecting again", async () => {
    const s = await subscribed();
    const first = s.transport.http(target, post);
    s.reply(STALE);
    await expect(first).resolves.toBeUndefined();
    expect(s.made.sink.ended).toHaveBeenCalledExactlyOnceWith(NEW);
    const { pipe, next } = await s.again();
    expect(s.made.fetch).toHaveBeenCalledTimes(2);
    const second = s.transport.http(target, post);
    next.say({ ...STALE, id: lastId(next) });
    await expect(second).resolves.toBeUndefined();
    expect(s.transport.http(target, post)).toBeUndefined();
    expect(next.control.close).not.toHaveBeenCalled();
    expect(s.made.sink.ended).toHaveBeenCalledOnce();
    pipe.close();
  });

  it("tunnels again once a stale-cut socket reconnects for another reason", async () => {
    const s = await subscribed();
    const first = s.transport.http(target, post);
    s.reply(STALE);
    await first;
    const { next } = await s.again();
    const second = s.transport.http(target, post);
    next.say({ ...STALE, id: lastId(next) });
    await second;
    next.close(1006);
    const { pipe, next: later } = await s.again();
    void s.transport.http(target, post);
    expect(kinds(later)).toEqual(["sub", "http"]);
    pipe.close();
  });

  it("sends nothing more through a socket that has the tunnel disabled", async () => {
    const s = await subscribed();
    const reply = s.transport.http(target, post);
    s.reply({ type: "http", status: 0, error: "disabled", retry: true });
    await expect(reply).resolves.toBeUndefined();
    expect(s.transport.http(target, post)).toBeUndefined();
    const event = s.transport.up("room", "typing", {});
    s.reply({ type: "ack", ok: true });
    await expect(event).resolves.toBe(true);
    expect(kinds(s.socket)).toEqual(["sub", "http", "up"]);
    expect(s.made.sockets).toHaveLength(1);
    s.control.close();
  });

  it("routes requests to fetch from a stale socket to the hello of the next", async () => {
    const s = await subscribed();
    const reply = s.transport.http(target, post);
    s.reply(STALE);
    await expect(reply).resolves.toBeUndefined();
    expect(s.socket.control.close).toHaveBeenCalledOnce();
    expect(s.transport.http(target, post)).toBeUndefined();
    const { pipe, next } = await s.again();
    void s.transport.http(target, post);
    expect(kinds(next)).toEqual(["sub", "http"]);
    pipe.close();
  });

  it("waits for the pending replies of a stale socket before it goes", async () => {
    const s = await subscribed();
    const first = s.transport.http(target, post);
    const firstId = s.last().id;
    const event = s.transport.up("room", "typing", {});
    const eventId = s.last().id;
    const second = s.transport.http(target, post);
    s.reply(STALE);
    await expect(second).resolves.toBeUndefined();
    expect(s.socket.control.close).not.toHaveBeenCalled();
    s.socket.say({ type: "ack", id: eventId, ok: true });
    await expect(event).resolves.toBe(true);
    expect(s.socket.control.close).not.toHaveBeenCalled();
    s.socket.say({ type: "http", id: firstId, status: 204, headers: {} });
    expect(((await first) as Reply).response.status).toBe(204);
    expect(s.socket.control.close).toHaveBeenCalledOnce();
  });

  it("settles the replies of a stale socket that drops before they arrive", async () => {
    const s = await subscribed();
    const first = s.transport.http(target, post);
    const second = s.transport.http(target, post);
    s.reply(STALE);
    await expect(second).resolves.toBeUndefined();
    s.socket.close(1006);
    await expect(first).resolves.toMatchObject({ reason: "closed" });
  });

  it("opens every socket anew with a new ticket once the visitor is another", async () => {
    const s = await subscribed();
    const pending = s.transport.http(target, post);
    s.transport.renew();
    expect(s.socket.control.close).not.toHaveBeenCalled();
    expect(s.transport.http(target, post)).toBeUndefined();
    s.reply({ type: "http", status: 200, body: "ok" });
    expect(((await pending) as Reply).response.status).toBe(200);
    expect(s.socket.control.close).toHaveBeenCalledOnce();
    expect(s.made.sink.ended).toHaveBeenCalledExactlyOnceWith(NEW);
    const { pipe, next } = await s.again();
    expect(s.made.fetch).toHaveBeenCalledTimes(2);
    expect(s.transport.http(target, post)).toBeInstanceOf(Promise);
    expect(next.control.close).not.toHaveBeenCalled();
    pipe.close();
  });

  it("lets go of a socket whose ticket predates the visitor once it says hello", async () => {
    const made = harness();
    made.transport.renew();
    made.transport.open(STREAM, made.sink, at());
    await settle();
    made.sockets[0]!.open();
    made.transport.renew();
    expect(made.sink.ended).not.toHaveBeenCalled();
    made.sockets[0]!.say({ type: "hello", topics: {}, heartbeat: 5 });
    expect(made.sink.ended).toHaveBeenCalledExactlyOnceWith(NEW);
    expect(made.transport.http(target, post)).toBeUndefined();
  });

  it("does not keep a ticket asked for by the visitor before", async () => {
    const made = harness();
    const position = at();
    made.transport.open(STREAM, made.sink, position);
    made.transport.renew();
    await settle();
    made.sockets[0]!.close(1006);
    made.transport.open(STREAM, made.sink, position);
    await settle();
    expect(made.fetch).toHaveBeenCalledTimes(2);
  });

  it("gives up on a reply after 35 seconds and ignores it later", async () => {
    vi.useFakeTimers();
    const s = await subscribed();
    const reply = s.transport.http(target, post);
    const id = s.last().id;
    for (let second = 0; second < 35; second += 1) {
      s.socket.say({ type: "pong" });
      await vi.advanceTimersByTimeAsync(1000);
    }
    await expect(reply).resolves.toEqual({ reason: "timeout" });
    s.socket.say({ type: "http", id, status: 200 });
    expect(s.made.sink.ended).not.toHaveBeenCalled();
    s.control.close();
  });
});

describe("WebSocket fire-and-forget events", () => {
  it("sends an up frame without an id and resolves true at once", async () => {
    const s = await subscribed();
    await expect(s.transport.up("room", "typing", { user: 1 }, false)).resolves.toBe(
      true,
    );
    expect(s.last()).toEqual({
      type: "up",
      topic: "room",
      name: "typing",
      data: { user: 1 },
    });
    s.socket.say({ type: "error", code: "limit" });
    await expect(s.transport.up("other", "typing", {}, false)).resolves.toBe(false);
    await expect(
      s.transport.up("room", "typing", "x".repeat(65536), false),
    ).resolves.toBe(false);
    expect(s.socket.sent).toHaveLength(2);
    s.control.close();
  });
});

describe("WebSocket limits from the hello", () => {
  const target = "https://example.test/_next/form/u1/";
  const post = { method: "POST", body: "" };

  it("keeps requests on fetch when the hello advertises no tunnel", async () => {
    const s = await subscribed({ room: {} }, {});
    expect(s.transport.http(target, post)).toBeUndefined();
    const event = s.transport.up("room", "typing", {});
    s.reply({ type: "ack", ok: true });
    await expect(event).resolves.toBe(true);
    s.control.close();
  });

  it("admits exactly the headers and the CSRF name the hello lists", async () => {
    const s = await subscribed(
      { room: {} },
      { tunnel: { headers: ["accept"], prefixes: ["x-app-"], csrf: "x-token" } },
    );
    void s.transport.http(
      target,
      { ...post, headers: { Accept: "a", "X-App-Id": "1", "X-Token": "t" } },
      "X-CSRFToken",
    );
    expect(s.last().headers).toEqual({ accept: "a", "x-app-id": "1", "x-token": "t" });
    for (const headers of [
      { "Content-Type": "text/plain" },
      { "X-Next-Request": "1" },
      { "X-CSRFToken": "t" },
    ])
      expect(s.transport.http(target, { ...post, headers }, "X-CSRFToken")).toBe(
        undefined,
      );
    expect(s.socket.sent).toHaveLength(2);
    s.control.close();
  });

  it("caps a tunneled request at the frame the hello names", async () => {
    const s = await subscribed({ room: {} }, { tunnel: { frame: 200 } });
    expect(s.transport.http(target, { method: "POST", body: "x".repeat(200) })).toBe(
      undefined,
    );
    expect(s.transport.http(target, { method: "POST", body: "x" })).toBeInstanceOf(
      Promise,
    );
    expect(s.socket.sent).toHaveLength(2);
    s.control.close();
  });

  it("waits five seconds past the server timeout the hello names", async () => {
    vi.useFakeTimers();
    const s = await subscribed({ room: {} }, { tunnel: { timeout: 10 } });
    const reply = s.transport.http(target, post);
    let settled = false;
    void reply?.then(() => (settled = true));
    for (let second = 0; second < 14; second += 1) {
      s.socket.say({ type: "pong" });
      await vi.advanceTimersByTimeAsync(1000);
    }
    expect(settled).toBe(false);
    await vi.advanceTimersByTimeAsync(1000);
    await expect(reply).resolves.toEqual({ reason: "timeout" });
    s.control.close();
  });

  it("falls back to the defaults for malformed tunnel limits", async () => {
    vi.useFakeTimers();
    const s = await subscribed(
      { room: {} },
      {
        tunnel: { timeout: "10", frame: -1, headers: "accept", prefixes: [1], csrf: 2 },
      },
    );
    expect(
      s.transport.http(
        target,
        { ...post, headers: { "Content-Type": "text/plain", "X-CSRFToken": "t" } },
        "X-CSRFToken",
      ),
    ).toBeInstanceOf(Promise);
    expect(s.transport.http(target, { ...post, headers: { "X-Next-Zone": "z" } })).toBe(
      undefined,
    );
    const reply = s.transport.http(target, post);
    for (let second = 0; second < 35; second += 1) {
      s.socket.say({ type: "pong" });
      await vi.advanceTimersByTimeAsync(1000);
    }
    await expect(reply).resolves.toEqual({ reason: "timeout" });
    expect(s.transport.http(target, { method: "POST", body: "x".repeat(65536) })).toBe(
      undefined,
    );
    s.control.close();
  });

  it("refuses an up frame that outgrows the upstream limit unsent", async () => {
    const s = await subscribed({ room: {} }, { upstream: { frame: 64 } });
    await expect(s.transport.up("room", "typing", "x".repeat(11), false)).resolves.toBe(
      false,
    );
    await expect(s.transport.up("room", "typing", "é".repeat(6), false)).resolves.toBe(
      false,
    );
    await expect(s.transport.up("room", "typing", "x".repeat(10))).resolves.toBe(false);
    await expect(s.transport.up("room", "typing", "x".repeat(10), false)).resolves.toBe(
      true,
    );
    await expect(s.transport.up("room", "typing", "é".repeat(5), false)).resolves.toBe(
      true,
    );
    expect(s.socket.sent).toHaveLength(3);
    s.control.close();
  });

  it("holds an up frame to 16 KiB without an upstream limit", async () => {
    const s = await subscribed({ room: {} }, { upstream: { frame: 0 } });
    await expect(
      s.transport.up("room", "typing", "x".repeat(16331), false),
    ).resolves.toBe(false);
    await expect(
      s.transport.up("room", "typing", "x".repeat(16330), false),
    ).resolves.toBe(true);
    expect(s.socket.sent).toHaveLength(2);
    s.control.close();
  });

  it("resolves false on a receiver timeout and sends the event once", async () => {
    const s = await subscribed({ room: {} });
    const sent = s.transport.up("room", "typing", { user: 1 });
    s.reply({ type: "ack", ok: false, error: "timeout" });
    await expect(sent).resolves.toBe(false);
    expect(s.socket.sent.filter((body) => body.includes('"up"'))).toHaveLength(1);
    s.control.close();
  });
});
