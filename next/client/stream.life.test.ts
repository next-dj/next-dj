import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPartial } from "./partial";
import type { PartialSurface } from "./partial";
import { CONTENT_TYPE } from "./protocol";
import {
  HTML,
  chunkModules,
  manualVisibility,
  memorySession,
  submit,
} from "./test-doubles";
import type { Outcome } from "./wire";

type Answer = () => Response | Promise<Response>;
type Kind = "grant" | "socket" | "sse" | "http";

interface Asked {
  at: number;
  kind: Kind;
  url: string;
  headers: Headers;
  body: BodyInit | null | undefined;
  signal: AbortSignal;
  credentials: RequestCredentials | undefined;
  cache: RequestCache | undefined;
}

interface Played {
  sent: Record<string, unknown>[];
  closed: boolean;
  open(): void;
  say(frame: object | string): void;
  close(code: number): void;
}

const encoder = new TextEncoder();
const STREAM = '<i id="s" data-next-stream="/stream/"></i>';
const ZONE = '<p data-next-zone="z"></p>';
const HELLO = { protocol: 2, topics: { room: { epoch: "e", seq: 0 } } };
const TUNNEL = { timeout: 30, frame: 65536, repeats: true };
const SOCKET_HELLO = {
  type: "hello",
  heartbeat: 25,
  reconnect: 5000,
  tunnel: TUNNEL,
  ...HELLO,
};
const NUMBER = "_next_form_number";
const message = (seq: number) => ({
  version: "",
  topic: "room",
  epoch: "e",
  seq,
  ops: [],
});

const status =
  (code: number, headers: Record<string, string> = {}): Answer =>
  () =>
    new Response("", { status: code, headers });
const status204: Answer = () => new Response(null, { status: 204 });
const offline: Answer = () => Promise.reject(new TypeError("offline"));
const stalled: Answer = () => new Promise(() => undefined);
const page: Answer = () => new Response("<p>Sign in</p>", { headers: HTML });
const grant =
  (parts: Record<string, unknown> = {}): Answer =>
  () =>
    Response.json({
      protocol: 2,
      transport: "ws",
      ticket: "t",
      url: "/_next/ws/",
      expires_in: 600,
      ...parts,
    });
const envelope: Answer = () =>
  new Response('{"version":"","ops":[]}', {
    headers: { "content-type": CONTENT_TYPE },
  });

const surfaces: PartialSurface[] = [];

// The whole runtime over one page, its server and its sockets played by the case. The
// jitter is half of its span, so a growing pause is three quarters of its ceiling.
function room({ ws = true, html = STREAM + ZONE, timeout = 30_000 } = {}) {
  const start = performance.now();
  const asked: Asked[] = [];
  const events: { event: string; detail: Record<string, unknown> }[] = [];
  const sockets: Played[] = [];
  const bodies: ReadableStreamDefaultController<Uint8Array>[] = [];
  const reload = vi.fn();
  const visibility = manualVisibility();
  const live =
    (headers: Record<string, string> = {}, opening = "retry: 4000\n\n"): Answer =>
    () =>
      new Response(
        new ReadableStream<Uint8Array>({
          start(controller) {
            bodies.push(controller);
            controller.enqueue(encoder.encode(opening));
          },
        }),
        { headers: { "content-type": "text/event-stream", ...headers } },
      );
  const answers: Record<Kind, Answer> = {
    grant: grant(),
    socket: grant(),
    sse: live(),
    http: envelope,
  };
  const note = (kind: Kind, url: string, init: RequestInit = {}): void =>
    void asked.push({
      at: performance.now() - start,
      kind,
      url,
      headers: new Headers(init.headers),
      body: init.body,
      signal: init.signal!,
      credentials: init.credentials,
      cache: init.cache,
    });
  const { partial } = createPartial(
    {
      ...chunkModules,
      context: () => ({
        $realtime: { transports: ws ? ["ws", "sse"] : ["sse"] },
        $timeout: timeout,
      }),
      dispatch: (event, detail) => void events.push({ event, detail }),
      mergeContext: () => undefined,
    },
    {
      document,
      visibility,
      reload,
      session: memorySession(),
      dialog: { open: () => () => undefined },
      websocket: {
        open(url, onOpen, onMessage, onClose) {
          const socket: Played = {
            sent: [],
            closed: false,
            open: () => onOpen((body) => void socket.sent.push(JSON.parse(body))),
            say: (frame) =>
              onMessage(typeof frame === "string" ? frame : JSON.stringify(frame)),
            close: onClose,
          };
          sockets.push(socket);
          note("socket", url);
          return { close: () => void (socket.closed = true) };
        },
      },
      fetch(url, init) {
        const headers = new Headers(init.headers);
        const kind = headers.has("X-Next-Transport")
          ? "grant"
          : headers.get("Accept") === "text/event-stream"
            ? "sse"
            : "http";
        note(kind, url, init);
        return Promise.resolve().then(() => answers[kind]());
      },
    },
  );
  surfaces.push(partial);
  document.body.innerHTML = html;
  partial.ready();

  const tries = () => asked.filter(({ kind }) => kind !== "http");
  // The asks a case has seen, so the next one counts also where it left at once.
  let seen = 0;
  const flush = async (): Promise<void> => {
    await vi.advanceTimersByTimeAsync(0);
    seen = tries().length;
  };
  const self = {
    partial,
    asked,
    sockets,
    bodies,
    reload,
    visibility,
    answers,
    live,
    flush,
    tries,
    of: (kind: Kind) => asked.filter((one) => one.kind === kind),
    details: (name: string) =>
      events.filter(({ event }) => event === name).map(({ detail }) => detail),
    states: () =>
      self
        .details("next:stream-state")
        .map(({ state, transport }) => `${String(state)} ${String(transport)}`),
    socket: () => sockets.at(-1)!,
    async hello(parts: object = {}): Promise<void> {
      if (self.socket().sent.length === 0) self.socket().open();
      self.socket().say({ ...SOCKET_HELLO, ...parts });
      await flush();
    },
    async send(text: string): Promise<void> {
      bodies.at(-1)!.enqueue(encoder.encode(text));
      await vi.advanceTimersByTimeAsync(0);
    },
    event: (name: string, data: object, extra = "") =>
      self.send(`${extra}event: ${name}\ndata: ${JSON.stringify(data)}\n\n`),
    // Bring the page to a live stream of its first transport.
    async open(): Promise<void> {
      await flush();
      if (ws) await self.hello();
      else await self.event("next-hello", HELLO);
      await flush();
    },
    // Run until the stream is asked for again, and tell by what and after how long.
    async next(within = 700_000): Promise<[kind: Kind, waited: number] | undefined> {
      const from = performance.now();
      await vi.advanceTimersByTimeAsync(0);
      while (tries().length === seen) {
        if (vi.getTimerCount() === 0 || performance.now() - from > within)
          return undefined;
        await vi.advanceTimersToNextTimerAsync();
      }
      const { kind, at } = tries()[seen]!;
      await flush();
      return [kind, at + start - from];
    },
  };
  return self;
}

type Room = ReturnType<typeof room>;

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(Math, "random").mockReturnValue(0.5);
});

afterEach(() => {
  for (const partial of surfaces.splice(0)) partial._reset();
  document.body.innerHTML = "";
  vi.useRealTimers();
});

const addressed = (url: string): void =>
  document.querySelector("#s")!.setAttribute("data-next-stream", url);
const drop = (code: number) => (p: Room) => p.socket().close(code);
const named = (code: string, close: number, retry: number) => (p: Room) => {
  p.socket().say({ type: "error", code, retry });
  p.socket().close(close);
};

describe("a stream that lived and ended", () => {
  it.each<[string, boolean, (p: Room) => unknown, Kind | undefined, number]>([
    ...[1000, 1006, 1008, 1009, 1011, 4400, 4429].map(
      (code): [string, boolean, (p: Room) => unknown, Kind, number] => [
        `the socket closes with ${code}`,
        true,
        drop(code),
        "socket",
        750,
      ],
    ),
    ...[1001, 1012, 1013].map(
      (code): [string, boolean, (p: Room) => unknown, Kind, number] => [
        `the socket closes with a bare ${code}`,
        true,
        drop(code),
        "socket",
        2500,
      ],
    ),
    ["the server names a pause", true, named("going_away", 1001, 2000), "socket", 2000],
    ["a busy server names one", true, named("busy", 1013, 3000), "socket", 3000],
    ["a pause goes before any close", true, named("busy", 1006, 20), "socket", 20],
    [
      "a pause is longer than the longest",
      true,
      named("busy", 1013, 9e6),
      "socket",
      3e5,
    ],
    ["a pause has no length", true, named("busy", 1013, -1), "socket", 2500],
    ["the session ended", true, drop(4401), "grant", 0],
    ["the socket is denied", true, drop(4403), "sse", 0],
    ["a frame is no JSON", true, (p) => p.socket().say("{"), "sse", 0],
    // The hello was the last sign of life, two and a half heartbeats before the end.
    ["the socket falls silent", true, () => undefined, "socket", 62_500 - 6000 + 750],
    ["the body ends in order", false, (p) => p.bodies[0]!.close(), "sse", 2000],
    [
      "the server names a pause and ends the body",
      false,
      async (p) => {
        await p.send("retry: 600\n\n");
        p.bodies[0]!.close();
      },
      "sse",
      300,
    ],
    [
      "the body is cut",
      false,
      (p) => p.bodies[0]!.error(new TypeError("cut")),
      "sse",
      750,
    ],
    [
      "the stream is over",
      false,
      (p) => p.event("next-end", { code: "denied" }),
      undefined,
      0,
    ],
    [
      "the stream is over for no reason it can tell",
      false,
      (p) => p.send("event: next-end\ndata: {\n\n"),
      undefined,
      0,
    ],
  ])("goes on as %s", async (_name, ws, end, kind, waited) => {
    const p = room({ ws });
    await p.open();
    await vi.advanceTimersByTimeAsync(6000);
    await end(p);
    expect(await p.next()).toEqual(kind && [kind, waited]);
    const name = ws ? "ws" : "sse";
    expect(p.states()).toEqual([
      `connecting ${name}`,
      `open ${name}`,
      ...(kind === "sse"
        ? ["connecting sse", "open sse"]
        : [kind ? "connecting ws" : "closed sse"]),
    ]);
    expect(p.details("partial:error")).toHaveLength(kind ? 0 : 1);
  });

  it("counts from the start after five seconds of life and grows under them", async () => {
    const p = room();
    await p.open();
    await vi.advanceTimersByTimeAsync(4999);
    const waits: unknown[] = [];
    for (const lived of [4999, 4999, 5000, 5000]) {
      p.socket().close(p.sockets.length === 3 ? 1012 : 1006);
      waits.push((await p.next())![1]);
      await p.hello();
      await vi.advanceTimersByTimeAsync(lived);
    }
    // The third end is explained and waits for its share of the crowd or the growing pause.
    expect(waits).toEqual([750, 1500, 3000, 750]);
  });

  it("parts the pages of a restarting server and grows as it stays away", async () => {
    const p = room();
    await p.open();
    await vi.advanceTimersByTimeAsync(6000);
    const waits: unknown[] = [];
    for (let i = 0; i < 6; i += 1) {
      p.socket().close(1012);
      waits.push(await p.next());
    }
    expect(waits).toEqual([
      ["socket", 2500],
      ["socket", 2500],
      ["socket", 3000],
      ["socket", 6000],
      ["socket", 12_000],
      ["socket", 22_500],
    ]);
  });

  it("spreads over the time an old server never names", async () => {
    const p = room();
    await p.flush();
    await p.hello({ reconnect: undefined });
    await vi.advanceTimersByTimeAsync(6000);
    p.socket().close(1012);
    expect(await p.next()).toEqual(["socket", 1500]);
  });
});

describe("a stream that does not open", () => {
  it.each<[string, Answer, Kind, number]>([
    ["the network is down", offline, "grant", 750],
    ["the server fails", status(500), "grant", 750],
    ["a balancer has no server", status(502), "grant", 750],
    ["the server is overloaded", status(503), "grant", 750],
    ["the server limits the page", status(429), "grant", 750],
    ["the overload names a pause", status(503, { "Retry-After": "2" }), "grant", 2000],
    ["the limit names a pause", status(429, { "Retry-After": "2" }), "grant", 2000],
    [
      "the pause is longer than the longest",
      status(503, { "Retry-After": "9000" }),
      "grant",
      300_000,
    ],
    ["a page comes in its place", page, "grant", 750],
    ["the server never answers", stalled, "grant", 5750],
    ["the server has nothing to stream", status204, "sse", 0],
    ["the visitor is unknown", status(401), "sse", 0],
    ["the visitor is refused", status(403), "sse", 0],
    ["the address is gone", status(404), "sse", 0],
    ["the server keeps to event streams", status(406), "sse", 0],
    [
      "the event stream comes for a ticket",
      () =>
        new Response("retry: 1\n\n", {
          headers: { "content-type": "text/event-stream" },
        }),
      "sse",
      0,
    ],
    ["the ticket speaks another protocol", grant({ protocol: 1 }), "sse", 0],
    ["the ticket leads off the origin", grant({ url: "https://x.test/ws/" }), "sse", 0],
  ])("asks for a ticket again as %s", async (_name, answer, kind, waited) => {
    const p = room();
    p.answers.grant = answer;
    await p.flush();
    const [first, again] = p.tries();
    expect(first!.kind).toBe("grant");
    expect(again ? [again.kind, again.at] : await p.next()).toEqual([kind, waited]);
    expect(p.details("partial:error")).toEqual([]);
  });

  it.each<[string, Answer, number | undefined]>([
    ["the network is down", offline, 750],
    ["the server fails", status(500), 750],
    ["the server is overloaded", status(503), 750],
    ["the server limits the page", status(429), 750],
    ["the overload names a pause", status(503, { "Retry-After": "2" }), 2000],
    ["a page comes in its place", page, 750],
    ["the server never answers", stalled, 30_750],
    ["the visitor is unknown", status(401), undefined],
    ["the visitor is refused", status(403), undefined],
    ["the address is gone", status(404), undefined],
    ["the server refuses the type", status(406), undefined],
    ["the server has nothing to stream", status204, undefined],
  ])("asks for an event stream again as %s", async (_name, answer, waited) => {
    const p = room({ ws: false });
    p.answers.sse = answer;
    await p.flush();
    expect(await p.next()).toEqual(waited && ["sse", waited]);
    expect(p.states().at(-1)).toBe(waited ? "connecting sse" : "closed sse");
    expect(p.details("partial:error")).toEqual(
      waited ? [] : [{ kind: "network", error: null }],
    );
  });

  it.each<[string, (p: Room) => unknown, number]>([
    ["the handshake is refused", drop(1006), 750],
    ["the server says no hello", (p) => p.socket().open(), 5750],
  ])("leaves the socket after three times as %s", async (_name, end, waited) => {
    const p = room();
    await p.flush();
    await end(p);
    expect(await p.next()).toEqual(["grant", waited]);
    await end(p);
    expect(await p.next()).toEqual(["grant", waited + 750]);
    await end(p);
    expect(await p.next()).toEqual(["sse", waited - 750]);
    expect(p.states()).toEqual(["connecting ws", "open sse"]);
    expect(p.sockets).toHaveLength(3);
  });

  it.each<[string, (p: Room) => unknown, number]>([
    ["the handshake is refused", drop(1006), 0],
    ["the server says no hello", (p) => p.socket().open(), 5000],
  ])("holds nothing against the socket for a kept ticket as %s", async (...row) => {
    const [, end, took] = row;
    const p = room();
    await p.open();
    await vi.advanceTimersByTimeAsync(6000);
    p.socket().close(1006);
    expect(await p.next()).toEqual(["socket", 750]);
    await end(p);
    expect(await p.next()).toEqual(["grant", took + 1500]);
    // Two more with a ticket of their own are not three in a row.
    for (const pause of [3000, 6000]) {
      await end(p);
      expect(await p.next()).toEqual(["grant", took + pause]);
    }
    await p.hello();
    expect(p.of("sse")).toEqual([]);
    expect(p.states().at(-1)).toBe("open ws");
  });

  it.each(
    [1000, 5000, 20_000].flatMap((down) =>
      [600, 5].flatMap((life) =>
        [1006, 1012].map((code): [number, number, number] => [down, life, code]),
      ),
    ),
  )(
    "stays on the socket through a restart of %i ms with a ticket of %i s and a %i",
    async (down, life, code) => {
      // The shortest pauses ask the server away most often.
      vi.spyOn(Math, "random").mockReturnValue(0);
      const p = room();
      p.answers.grant = grant({ expires_in: life });
      await p.open();
      await vi.advanceTimersByTimeAsync(6000);
      const back = performance.now() + down;
      const { grant: healthy } = p.answers;
      p.answers.grant = () => (performance.now() < back ? offline() : healthy());
      p.socket().close(code);
      while (p.states().at(-1) !== "open ws") {
        const [kind] = (await p.next())!;
        expect(kind).not.toBe("sse");
        if (p.socket().closed) continue;
        if (performance.now() < back) p.socket().close(1006);
        else await p.hello();
      }
      expect(performance.now() - back).toBeLessThan(30_000);
      expect(p.states()).toEqual([
        "connecting ws",
        "open ws",
        "connecting ws",
        "open ws",
      ]);
    },
  );

  it("keeps a named pause once and grows it where it is named again", async () => {
    const p = room();
    await p.flush();
    // The first pause is the named one. A server that names it again and again is away, so
    // the page asks less often, and never sooner than named.
    const waits: unknown[] = [];
    for (const retry of [100, 100, 5000, 100, 100, 100, 40_000]) {
      p.socket().open();
      named("busy", 1013, retry)(p);
      waits.push(await p.next());
    }
    expect(waits).toEqual(
      [100, 1500, 5000, 6000, 12_000, 22_500, 40_000].map((ms) => ["socket", ms]),
    );
    await p.hello();
    expect(p.states()).toEqual(["connecting ws", "open ws"]);
    expect(p.of("grant")).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(6000);
    named("going_away", 1001, 100)(p);
    expect(await p.next()).toEqual(["socket", 100]);
  });

  it("moves to the event stream after three sockets that said hello and died", async () => {
    const p = room();
    await p.flush();
    for (const waited of [750, 1500]) {
      await p.hello();
      p.socket().close(1006);
      expect(await p.next()).toEqual(["socket", waited]);
    }
    await p.hello();
    p.socket().close(1006);
    expect(await p.next()).toEqual(["sse", 0]);
    expect(p.of("grant")).toHaveLength(1);
  });

  it.each([0, 600_000])(
    "leaves a socket whose ticket never comes, $timeout %i or not",
    async (timeout) => {
      const p = room({ timeout });
      p.answers.grant = stalled;
      await p.flush();
      expect(await p.next()).toEqual(["grant", 5750]);
      expect(await p.next()).toEqual(["grant", 6500]);
      expect(await p.next()).toEqual(["sse", 5000]);
      expect(p.states()).toEqual(["connecting ws", "open sse"]);
      p.visibility.setHidden(true);
      p.answers.sse = stalled;
      p.answers.grant = status(406);
      p.visibility.setHidden(false);
      await p.flush();
      expect(await p.next()).toEqual(["sse", 31_500]);
    },
  );

  it("draws a new ticket for a visitor who signed in while the server was away", async () => {
    const p = room();
    p.partial.setCsrf({ header: "X-CSRFToken", token: "old" });
    await p.open();
    await vi.advanceTimersByTimeAsync(6000);
    p.socket().close(1006);
    p.partial.setCsrf({ header: "X-CSRFToken", token: "new" });
    expect(await p.next()).toEqual(["grant", 750]);
  });

  it("opens a socket anew where the visitor changed as its ticket was asked for", async () => {
    const p = room();
    p.partial.setCsrf({ header: "X-CSRFToken", token: "old" });
    let answer: () => void = () => undefined;
    const ready = new Promise<void>((resolve) => (answer = resolve));
    const real = p.answers.grant;
    p.answers.grant = () => ready.then(real);
    await p.flush();
    p.partial.setCsrf({ header: "X-CSRFToken", token: "new" });
    p.answers.grant = real;
    answer();
    await p.flush();
    await p.hello();
    expect(p.of("grant")).toHaveLength(2);
    expect(p.sockets).toHaveLength(2);
  });

  it("tries no socket again once the server refused it", async () => {
    const p = room();
    p.answers.grant = status(406);
    await p.flush();
    await p.event("next-hello", HELLO);
    await vi.advanceTimersByTimeAsync(900_000);
    expect(p.of("grant")).toHaveLength(1);
  });

  it("starts the pause over as the tab shows again", async () => {
    const p = room({ ws: false });
    p.answers.sse = status(500);
    await vi.advanceTimersByTimeAsync(60_000);
    p.visibility.setHidden(true);
    p.visibility.setHidden(false);
    await p.flush();
    expect(await p.next()).toEqual(["sse", 750]);
  });

  it("tells the end of a stream whose last container left", async () => {
    const p = room({ ws: false });
    await p.open();
    document.querySelector("#s")!.remove();
    await p.flush();
    expect(p.states()).toEqual(["connecting sse", "open sse", "closed sse"]);
  });

  it("leaves a live event stream alone as the visitor signs in", async () => {
    const p = room({ ws: false });
    await p.open();
    p.partial.setCsrf({ header: "X-CSRFToken", token: "new" });
    await p.flush();
    expect(p.of("sse")).toHaveLength(1);
  });

  it("goes on from a refused ticket to a new one and from that to the event stream", async () => {
    const p = room();
    await p.open();
    await vi.advanceTimersByTimeAsync(6000);
    p.socket().close(1006);
    await p.next();
    p.socket().close(4401);
    await p.flush();
    expect(p.of("grant")).toHaveLength(2);
    p.socket().close(4401);
    await p.flush();
    expect(p.of("sse")).toHaveLength(1);
    expect(p.states().at(-1)).toBe("open sse");
  });

  it("draws a new ticket once the kept one expired", async () => {
    const p = room();
    p.answers.grant = grant({ expires_in: 10 });
    await p.open();
    await vi.advanceTimersByTimeAsync(6000);
    p.socket().close(1006);
    expect(await p.next()).toEqual(["socket", 750]);
    await p.hello();
    await vi.advanceTimersByTimeAsync(6000);
    p.socket().close(1006);
    expect(await p.next()).toEqual(["grant", 750]);
  });
});

describe("the pause of an outage", () => {
  const between = (p: Room): number[] =>
    p.tries().flatMap(({ at }, i, all) => (i ? [at - all[i - 1]!.at] : []));
  const polled = (ms: number): string =>
    `${STREAM}<p data-next-zone="z" data-next-poll="${ms}"></p>`;
  // An event stream whose whole body comes and ends at once.
  const brief =
    (text: string): Answer =>
    () =>
      new Response(text, { headers: { "content-type": "text/event-stream" } });
  const hello = `event: next-hello\ndata: ${JSON.stringify(HELLO)}\n\n`;

  it.each<[string, boolean, Answer]>(
    [true, false].flatMap((ws): [string, boolean, Answer][] => [
      [`500 over ${ws ? "ws" : "sse"}`, ws, status(500)],
      [`503 over ${ws ? "ws" : "sse"}`, ws, status(503)],
      [`429 over ${ws ? "ws" : "sse"}`, ws, status(429)],
      [`no network over ${ws ? "ws" : "sse"}`, ws, offline],
    ]),
  )("stays under half a minute through %s and holds no poll back", async (...row) => {
    const [, ws, answer] = row;
    const p = room({ ws, html: polled(5000) });
    p.answers.grant = p.answers.sse = answer;
    await vi.advanceTimersByTimeAsync(600_000);
    expect(between(p).slice(0, 7)).toEqual([
      750, 1500, 3000, 6000, 12_000, 22_500, 22_500,
    ]);
    expect(Math.max(...between(p))).toBe(22_500);
    expect(p.of(ws ? "sse" : "grant")).toEqual([]);
    expect(p.of("http").length).toBeGreaterThan(110);
    p.answers.grant = grant();
    p.answers.sse = p.live();
    await p.flush();
    await p.next();
    if (ws) await p.hello();
    const name = ws ? "ws" : "sse";
    expect(p.states()).toEqual([`connecting ${name}`, `open ${name}`]);
    expect(p.details("partial:error")).toEqual([]);
  });

  it("stays under half a minute while the polls of the page back off for longer", async () => {
    const p = room({ html: polled(1000) });
    p.answers.grant = p.answers.http = status(503);
    await vi.advanceTimersByTimeAsync(600_000);
    expect(Math.max(...between(p))).toBe(22_500);
  });

  it("shares a pause the server names with the polls of the page", async () => {
    const p = room({ html: polled(5000) });
    p.answers.grant = status(429, { "Retry-After": "60" });
    await vi.advanceTimersByTimeAsync(59_999);
    expect(p.of("http")).toEqual([]);
    expect(p.of("grant")).toHaveLength(1);
    p.answers.grant = grant();
    await vi.advanceTimersByTimeAsync(1);
    expect(p.of("http").length).toBeGreaterThan(0);
    expect(p.of("grant")).toHaveLength(2);
  });

  it("holds the stream back for a pause another request was named", async () => {
    const p = room({ html: "" });
    p.answers.http = status(503, { "Retry-After": "20" });
    await p.partial.fetch({ url: "/feed/", zone: "z" });
    document.body.innerHTML = STREAM;
    p.partial.stream.scan(document);
    await vi.advanceTimersByTimeAsync(19_999);
    expect(p.tries()).toEqual([]);
    expect(p.states()).toEqual(["connecting ws"]);
    await vi.advanceTimersByTimeAsync(1);
    expect(p.tries().map(({ kind }) => kind)).toEqual(["grant", "socket"]);
  });

  it("does not hold other requests back for a stream of another origin", async () => {
    const html = '<i data-next-stream="https://live.test/s/"></i>';
    const p = room({ ws: false, html });
    p.answers.sse = status(503, { "Retry-After": "60" });
    await p.flush();
    await p.partial.fetch({ url: "/feed/", zone: "z", background: true });
    expect(p.of("http")).toHaveLength(1);
    expect(await p.next()).toEqual(["sse", 750]);
  });

  it("grows for a stream that ends in order before it lived", async () => {
    const p = room({ ws: false });
    p.answers.sse = brief("retry: 1000\n\n");
    await vi.advanceTimersByTimeAsync(120_000);
    expect(between(p).slice(0, 6)).toEqual([500, 1500, 3000, 6000, 12_000, 22_500]);
  });

  it("asks a stream that says hello and ends for its next part at its own pace", async () => {
    const p = room({ ws: false });
    p.answers.sse = brief(`retry: 1000\n\n${hello}`);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(new Set(between(p))).toEqual(new Set([500]));
  });

  it("leaves the page a turn between two asks without a pause", async () => {
    const p = room({ ws: false });
    p.answers.sse = brief(`retry: 0\n\n${hello}`);
    for (let turn = 1; turn < 4; turn += 1) {
      for (let i = 0; i < 100; i += 1) await Promise.resolve();
      expect(p.of("sse")).toHaveLength(turn);
      expect(vi.getTimerCount()).toBe(1);
      vi.advanceTimersToNextTimer();
    }
  });

  it("measures a silent stream by a clock no one sets back", async () => {
    const p = room({ ws: false });
    p.answers.sse = p.live({ "X-Next-Heartbeat": "10" });
    await p.open();
    await vi.advanceTimersByTimeAsync(1000);
    vi.setSystemTime(Date.now() - 3_600_000);
    expect(await p.next()).toEqual(["sse", 24_750]);
  });

  it("counts the silence of a stream from its answer, not from the ask", async () => {
    const p = room({ ws: false });
    const answer = p.live({ "X-Next-Heartbeat": "4" });
    p.answers.sse = () =>
      new Promise((resolve) => void setTimeout(() => resolve(answer()), 20_000));
    await vi.advanceTimersByTimeAsync(29_000);
    expect(p.of("sse")).toHaveLength(1);
  });

  it("asks for what a page may have missed while its device slept", async () => {
    const p = room({
      ws: false,
      html: `${STREAM}${ZONE}<p data-next-zone="y" data-next-poll="60000"></p>`,
    });
    await vi.advanceTimersByTimeAsync(1000);
    const zones = () => p.of("http").map(({ headers }) => headers.get("X-Next-Zone"));
    p.visibility.setHidden(true);
    await vi.advanceTimersByTimeAsync(1000);
    expect(zones()).toEqual([]);
    // The time that only a sleep skips, as most systems stop the monotonic clock in it.
    vi.setSystemTime(Date.now() + 8 * 3_600_000);
    p.visibility.setHidden(false);
    await p.flush();
    expect(new Set(zones().join().split(","))).toEqual(new Set(["z", "y"]));
  });

  it("watches a stream only for the heartbeat its server promised", async () => {
    const p = room({ ws: false });
    p.answers.sse = p.live({ "X-Next-Heartbeat": "0.5" });
    await p.open();
    for (let i = 0; i < 10; i += 1) {
      await vi.advanceTimersByTimeAsync(1000);
      await p.send(": heartbeat\n\n");
    }
    expect(p.of("sse")).toHaveLength(1);
    expect(await p.next()).toEqual(["sse", 1250 + 750]);
    p.answers.sse = p.live();
    p.bodies.at(-1)!.close();
    await p.next();
    expect(await p.next(3_600_000)).toBeUndefined();
  });
});

describe("a page that fell from its socket", () => {
  async function fallen(parts = {}): Promise<Room> {
    const p = room(parts);
    await p.flush();
    for (let i = 0; i < 3; i += 1) {
      p.socket().close(1006);
      await p.next();
    }
    expect(p.states().at(-1)).toBe("open sse");
    return p;
  }

  it("tries the socket beside the stream it has and moves over without a break", async () => {
    const p = await fallen();
    await p.event("next-hello", HELLO);
    const seen = p.states().length;
    for (let trial = 0; trial < 2; trial += 1) {
      expect(await p.next()).toEqual(["grant", 300_000]);
      p.socket().close(1006);
    }
    expect(await p.next()).toEqual(["grant", 300_000]);
    expect(p.states()).toHaveLength(seen);
    expect(p.of("sse")[0]!.signal.aborted).toBe(false);
    await p.hello();
    expect(p.states().slice(seen)).toEqual(["open ws"]);
    expect(p.of("sse")[0]!.signal.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(6000);
    p.socket().close(1006);
    expect(await p.next()).toEqual(["socket", 750]);
  });

  it("applies a message both carry once and refreshes nothing for a hello behind", async () => {
    const p = await fallen();
    await p.event("next-hello", HELLO);
    await p.next();
    p.socket().open();
    await p.event("next-patches", message(1));
    await p.event("next-patches", message(2));
    await p.hello({ topics: { room: { epoch: "e", seq: 1 } } });
    p.socket().say({ type: "patches", data: message(2) });
    p.socket().say({ type: "patches", data: message(3) });
    expect(p.details("partial:applied")).toHaveLength(3);
    expect(p.details("next:stream-gap")).toEqual([]);
    expect(p.of("http")).toEqual([]);
  });

  it("takes a hello behind where its trial began for the truth", async () => {
    const p = await fallen();
    await p.event("next-hello", { ...HELLO, topics: { room: { epoch: "e", seq: 9 } } });
    const before = p.of("http").length;
    await p.next();
    p.socket().open();
    await p.event("next-patches", message(10));
    await p.hello({ topics: { room: { epoch: "e", seq: 7 } } });
    p.socket().say({ type: "patches", data: message(8) });
    await p.flush();
    expect(p.details("next:stream-gap").slice(1)).toEqual([
      { topic: "room", from: 10, to: 7 },
    ]);
    expect(p.details("partial:applied").length).toBeGreaterThan(1);
    expect(p.of("http")).toHaveLength(before + 1);
  });

  it("keeps the socket a trial brought back through a restart soon after", async () => {
    const p = await fallen();
    await p.next();
    await p.hello();
    await vi.advanceTimersByTimeAsync(2000);
    p.socket().close(1012);
    expect(await p.next()).toEqual(["socket", 2500]);
    expect(p.states().slice(-2)).toEqual(["open ws", "connecting ws"]);
  });

  it.each<[string, (p: Room) => void]>([
    ["the tab is hidden", (p) => p.visibility.setHidden(true)],
    ["the container is gone", () => document.querySelector("#s")!.remove()],
  ])("tries no socket once %s", async (_name, leave) => {
    const p = await fallen();
    const asked = p.tries().length;
    leave(p);
    await vi.advanceTimersByTimeAsync(600_000);
    expect(p.tries()).toHaveLength(asked);
  });

  it("forgets what spoke against the socket as the tab shows again", async () => {
    const p = await fallen();
    p.visibility.setHidden(true);
    p.visibility.setHidden(false);
    await p.flush();
    p.socket().close(1006);
    expect((await p.next())![0]).toBe("grant");
  });

  it("does not try while the origin holds the page back", async () => {
    const p = await fallen();
    await vi.advanceTimersByTimeAsync(290_000);
    p.answers.http = status(503, { "Retry-After": "40" });
    await p.partial.fetch({ url: "/feed/", zone: "z" });
    const [kind, waited] = (await p.next())!;
    expect(kind).toBe("grant");
    expect(waited).toBeGreaterThan(40_000);
  });

  it("tries after a while however often the event stream ends meanwhile", async () => {
    const p = await fallen();
    const from = performance.now();
    for (;;) {
      await vi.advanceTimersByTimeAsync(100_000);
      if (p.sockets.length > 3) break;
      p.bodies.at(-1)!.close();
      await vi.advanceTimersByTimeAsync(3000);
    }
    expect(performance.now() - from).toBeLessThan(410_000);
  });

  it("keeps the event stream beside a socket of another protocol", async () => {
    const p = await fallen();
    await p.next();
    await p.hello({ protocol: 9 });
    expect(p.states().at(-1)).toBe("open sse");
    expect(p.of("sse")[0]!.signal.aborted).toBe(false);
    expect(p.reload).toHaveBeenCalledTimes(1);
  });

  it("lets go of both as the tab hides and starts from the socket again", async () => {
    const p = await fallen();
    await p.next();
    p.visibility.setHidden(true);
    expect(p.socket().closed).toBe(true);
    expect(p.of("sse")[0]!.signal.aborted).toBe(true);
    expect(await p.next()).toBeUndefined();
    p.visibility.setHidden(false);
    expect((await p.next())![0]).toBe("socket");
  });

  it("goes on with the socket on trial once the event stream ended", async () => {
    const p = await fallen();
    await p.next();
    p.bodies.at(-1)!.error(new TypeError("cut"));
    await p.flush();
    await p.hello();
    expect(p.states().slice(-2)).toEqual(["connecting sse", "open ws"]);
    expect(await p.next(20_000)).toBeUndefined();
  });
});

describe("a server of another protocol", () => {
  it.each(
    ["ws", "sse"].flatMap((name) =>
      [0, 1, 3].map((failed): [string, number] => [name, failed]),
    ),
  )("loads the page once over %s after %i failures", async (name, failed) => {
    const p = room({ ws: name === "ws" });
    const foreign = { protocol: 9, topics: { room: { epoch: "e", seq: 4 } } };
    const hello = p.live({}, `event: next-hello\ndata: ${JSON.stringify(foreign)}\n\n`);
    const failing = (answer: Answer): Answer => {
      let left = failed;
      return () => ((left -= 1) < 0 ? answer() : status(502)());
    };
    p.answers.grant = failing(grant());
    p.answers.sse = failing(hello);
    const loads: number[] = [];
    p.reload.mockImplementation(() => void loads.push(performance.now()));
    await p.flush();
    const waits: number[] = [];
    for (let i = 0; i < 8; i += 1) {
      if (name === "ws" && i >= failed) await p.hello(foreign);
      expect(loads.length > 0).toBe(i >= failed);
      waits.push((await p.next())![1]);
    }
    // Each hello asks for the load. Its owner gives the first one the time of a request.
    const spans = loads.flatMap((at, i) => (i ? [at - loads[i - 1]!] : []));
    expect(Math.min(30_000, ...spans)).toBe(30_000);
    expect(waits).toEqual([750, 1500, 3000, 6000, 12_000, 22_500, 22_500, 22_500]);
    expect(p.of("http")).toEqual([]);
    expect(p.states()[0]).toBe(`connecting ${name}`);
    // A socket opens with its hello alone, an event stream with the answer ahead of it.
    expect(p.states()).not.toContain("open ws");
    expect(p.states()).not.toContain(`closed ${name}`);
  });

  it("is loaded for once more where an action moved the page past the first ask", async () => {
    const p = room();
    let answer: (response: Response) => void = () => undefined;
    p.answers.http = () => new Promise((resolve) => (answer = resolve));
    void p.partial.fetch({ url: "/act/", method: "POST", uid: "x" });
    await p.flush();
    await p.hello({ protocol: 9 });
    const ops = [{ op: "url", action: "replace", href: "/?tab=2" }];
    answer(
      new Response(JSON.stringify({ version: "", ops }), {
        headers: { "content-type": CONTENT_TYPE },
      }),
    );
    await p.flush();
    expect(p.reload).not.toHaveBeenCalled();
    await p.next();
    await p.hello({ protocol: 9 });
    expect(p.reload).toHaveBeenCalledTimes(1);
    window.history.replaceState(null, "", "/");
  });
});

describe("a form sent over a socket that died", () => {
  const FORM: Record<string, string> = { [NUMBER]: "n-1", t: "x" };
  const send = (p: Room, data = FORM) => {
    const from = performance.now();
    return p.partial
      .submit({ action: "/act/", data, transport: "any" })
      .then((outcome): [Outcome, number] => [outcome, performance.now() - from]);
  };
  const posts = (p: Room) => p.of("http").filter(({ url }) => url.endsWith("/act/"));

  it.each<[string, (p: Room) => void, number]>([
    ["the page stays", () => undefined, 7500],
    ["the tab hides", (p) => p.visibility.setHidden(true), 7500],
    [
      "the tab hides and shows",
      (p) => {
        p.visibility.setHidden(true);
        p.visibility.setHidden(false);
      },
      7500,
    ],
    [
      "the container changes its address",
      (p) => {
        addressed("/stream/?team=7");
        p.partial.stream.scan(document);
      },
      7500,
    ],
    [
      "the container leaves",
      () => {
        document.querySelector("#s")!.remove();
      },
      7500,
    ],
    [
      "the visitor signs in",
      (p) => p.partial.setCsrf({ header: "X-CSRFToken", token: "new" }),
      7500,
    ],
    ["the network cuts the socket", (p) => p.socket().close(1006), 500],
    ["the network is said to be back", () => dispatchEvent(new Event("online")), 5500],
  ])("is sent once more as %s", async (_name, change, waited) => {
    const p = room();
    p.partial.setCsrf({ header: "X-CSRFToken", token: "old" });
    await p.open();
    await vi.advanceTimersByTimeAsync(1000);
    const [socket] = p.sockets;
    const sent = send(p);
    await vi.advanceTimersByTimeAsync(500);
    change(p);
    await vi.advanceTimersByTimeAsync(40_000);
    const [outcome, took] = await sent;
    expect([outcome.status, took]).toEqual(["ok", waited]);
    const frame = socket!.sent.find(({ type }) => type === "http")!;
    const headers = frame.headers as Record<string, string>;
    expect(posts(p)).toHaveLength(1);
    const [again] = posts(p);
    // A browser writes the type of a form it encodes itself, as a socket names its own.
    expect({
      ...Object.fromEntries(again!.headers),
      "content-type": "application/x-www-form-urlencoded;charset=UTF-8",
    }).toEqual({ ...headers, "x-next-repeat": "1" });
    expect(headers).toMatchObject({
      "x-csrftoken": "old",
      "x-next-request-id": expect.any(String) as string,
    });
    expect((again!.body as FormData).get(NUMBER)).toBe("n-1");
    expect(frame.body).toContain("n-1");
    expect(socket!.closed).toBe(true);
    expect(p.details("partial:error")).toEqual([]);
  });

  it.each<[string, object, Record<string, string>]>([
    ["the server shares no numbers", { ...TUNNEL, repeats: false }, FORM],
    ["an old server tells nothing of repeats", { timeout: 30 }, FORM],
    ["the form has no number", TUNNEL, { t: "x" }],
  ])("is freed and not repeated where %s", async (_name, tunnel, data) => {
    const p = room();
    await p.flush();
    await p.hello({ tunnel });
    const sent = send(p, data);
    await vi.advanceTimersByTimeAsync(40_000);
    const [outcome, took] = await sent;
    expect(took).toBe(7500);
    expect(outcome).toMatchObject({
      status: "error",
      error: { kind: "undelivered", reason: "closed" },
    });
    expect(posts(p)).toEqual([]);
  });

  it("is freed and not repeated again where the store of the numbers is away", async () => {
    const p = room();
    await p.open();
    p.answers.http = status(503);
    const sent = send(p);
    p.socket().close(1013);
    const [outcome] = await sent;
    expect(outcome).toMatchObject({
      status: "error",
      error: { kind: "undelivered", reason: "closed" },
    });
    expect(posts(p)).toHaveLength(1);
  });

  it.each<[number, string]>([
    [500, "http"],
    [503, "undelivered"],
  ])("ends in what the server says where a repeat gets %i", async (code, kind) => {
    const p = room();
    await p.open();
    p.answers.http = status(code, { "Retry-After": "20" });
    const sent = send(p);
    p.socket().close(1012);
    expect((await sent)[0].error).toMatchObject({ kind });
    await vi.advanceTimersByTimeAsync(19_000);
    // The overload names a pause for every request of the page.
    expect(p.sockets.length > 1).toBe(code !== 503);
  });

  const WITH_FORM =
    `${STREAM}${ZONE}<form action="/act/" data-next-action="u" ` +
    `data-next-transport="any"><input name="${NUMBER}" value="n-1"></form>`;
  const press = async (): Promise<void> => {
    submit(document.querySelector("form")!);
    await vi.advanceTimersByTimeAsync(10);
  };
  const numbers = (p: Room) =>
    posts(p).map(({ body, headers }) => [
      (body as FormData).get(NUMBER),
      headers.get("X-Next-Repeat"),
    ]);

  it.each([403, 404, 429, 500, 502, 503])(
    "stays the same send for the next press and owes its zones after a %i",
    async (code) => {
      const p = room({ html: WITH_FORM });
      await p.open();
      await press();
      const frame = p.socket().sent.find(({ type }) => type === "http")!;
      const { "x-next-request-id": id } = frame.headers as Record<string, string>;
      const ops = [{ op: "refresh", zone: "z" }];
      p.socket().say({ type: "patches", data: { ...message(1), ops, request_id: id } });
      await p.flush();
      expect(p.of("http")).toEqual([]);
      p.answers.http = status(code);
      p.socket().close(1006);
      await vi.advanceTimersByTimeAsync(10);
      p.answers.http = envelope;
      await vi.advanceTimersByTimeAsync(2000);
      const zones = p.of("http").filter(({ headers }) => headers.has("X-Next-Zone"));
      expect(zones.length).toBeGreaterThan(0);
      await press();
      expect(numbers(p)).toEqual([
        ["n-1", "1"],
        ["n-1", null],
      ]);
    },
  );

  it.each<[string, Answer]>([
    ["an envelope", envelope],
    [
      "an envelope that refuses",
      () =>
        new Response('{"version":"","ops":[]}', {
          status: 422,
          headers: { "content-type": CONTENT_TYPE },
        }),
    ],
    [
      "a page of the form",
      () =>
        new Response("<p>", {
          status: 422,
          headers: { ...HTML, "X-Next-Form": "invalid" },
        }),
    ],
  ])("is over once the repeat brought %s", async (_name, answer) => {
    const p = room({ html: WITH_FORM });
    await p.open();
    await press();
    p.answers.http = answer;
    p.socket().close(1006);
    await vi.advanceTimersByTimeAsync(10);
    await press();
    const [first, second] = numbers(p);
    expect(first).toEqual(["n-1", "1"]);
    expect(second![0]).not.toBe("n-1");
    expect(second![1]).toBeNull();
  });

  const running = (headers: Record<string, string> = {}): Answer =>
    status(409, { "X-Next-Form": "running", ...headers });

  it("waits for the copy that still runs, as long as the server names", async () => {
    const p = room();
    await p.open();
    p.answers.http = running({ "Retry-After": "1" });
    const sent = send(p);
    p.socket().close(1006);
    await vi.advanceTimersByTimeAsync(2500);
    expect(posts(p)).toHaveLength(3);
    p.answers.http = envelope;
    await vi.advanceTimersByTimeAsync(500);
    expect((await sent)[0].status).toBe("ok");
    expect(posts(p)).toHaveLength(4);
    const ids = posts(p).map(({ headers }) => headers.get("X-Next-Request-Id"));
    expect(new Set(ids).size).toBe(1);
  });

  it("waits longer each time where the server names no pause, and one deadline for all", async () => {
    const p = room();
    await p.open();
    p.answers.http = running();
    const sent = send(p);
    await vi.advanceTimersByTimeAsync(40_000);
    const [outcome, took] = await sent;
    expect(outcome.error).toMatchObject({ kind: "timeout" });
    expect(took).toBe(30_000);
    const at = posts(p).map((post) => post.at);
    expect(at.map((one) => one - at[0]!)).toEqual([0, 750, 2250, 5250, 11_250]);
  });

  it("keeps its lock and its marks until the repeat is answered", async () => {
    const p = room({
      html:
        `${STREAM}<form action="/act/" data-next-action="u" data-next-transport="any">` +
        `<input name="${NUMBER}" value="n-1"></form>`,
    });
    await p.open();
    const form = document.querySelector("form")!;
    p.answers.http = running({ "Retry-After": "1" });
    submit(form);
    await vi.advanceTimersByTimeAsync(8000);
    submit(form);
    expect(form.hasAttribute("data-next-pending")).toBe(true);
    expect(posts(p)).toHaveLength(1);
    p.answers.http = envelope;
    await vi.advanceTimersByTimeAsync(1000);
    expect(form.hasAttribute("data-next-pending")).toBe(false);
    expect(posts(p)).toHaveLength(2);
  });

  it("is sent once more as soon as its owner gave the silent socket up", async () => {
    const p = room();
    await p.flush();
    await p.hello({ heartbeat: 1 });
    const sent = send(p);
    await vi.advanceTimersByTimeAsync(10_000);
    const [outcome, took] = await sent;
    expect([outcome.status, took]).toEqual(["ok", 2500]);
    expect(posts(p)).toHaveLength(1);
  });

  it("waits for a slow answer while the server gives signs of life", async () => {
    const p = room();
    await p.open();
    const sent = send(p);
    for (let i = 0; i < 9; i += 1) {
      await vi.advanceTimersByTimeAsync(2500);
      const asks = p.socket().sent.filter(({ type }) => type === "ping");
      expect(asks).toHaveLength(i + 1);
      // An old server or a gateway does not know the question.
      p.socket().say(i % 2 ? { type: "pong" } : { type: "error", code: "unsupported" });
    }
    const { id } = p.socket().sent.find(({ type }) => type === "http")!;
    p.socket().say({
      type: "http",
      id,
      status: 200,
      headers: { "content-type": CONTENT_TYPE },
      body: '{"version":"","ops":[]}',
    });
    expect((await sent)[0].status).toBe("ok");
    expect(posts(p)).toEqual([]);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(p.socket().sent.filter(({ type }) => type === "ping")).toHaveLength(9);
    expect(p.socket().closed).toBe(false);
  });

  it("still reports the answer of a server that gave up on it", async () => {
    const p = room();
    await p.flush();
    await p.hello({ tunnel: { timeout: 1, repeats: true } });
    const sent = send(p);
    await p.flush();
    const { id } = p.socket().sent.find(({ type }) => type === "http")!;
    p.socket().say({ type: "http", id, status: 0, error: "timeout", retry: false });
    const [{ error }] = await sent;
    expect(error).toMatchObject({ kind: "undelivered", reason: "timeout" });
    expect(posts(p)).toEqual([]);
  });
});

describe("a stream the server refused", () => {
  const refused = (html = STREAM + ZONE): Room => {
    const p = room({ ws: false, html });
    p.answers.sse = status(403);
    return p;
  };

  it("stays closed through patches around it, replacements, shows and the network", async () => {
    const p = refused();
    await p.flush();
    expect(p.states()).toEqual(["connecting sse", "closed sse"]);
    const again = (): void => p.partial.stream.scan(document);
    again();
    document.querySelector("#s")!.outerHTML = STREAM;
    again();
    p.visibility.setHidden(true);
    p.visibility.setHidden(false);
    dispatchEvent(new Event("online"));
    await vi.advanceTimersByTimeAsync(600_000);
    expect(p.of("sse")).toHaveLength(1);
    expect(p.details("partial:error")).toEqual([{ kind: "network", error: null }]);
    expect(p.partial.stream.size()).toBe(1);
  });

  it("is asked once by a page and once by the layer over it, and by no poll of either", async () => {
    window.history.replaceState(null, "", "/list/");
    const p = refused(`<main>${STREAM}</main>`);
    await p.flush();
    p.answers.http = () =>
      new Response(
        JSON.stringify({
          version: "",
          ops: [
            {
              op: "morph",
              target: { zone: "m" },
              html: '<div data-next-zone="m"><i id="l" data-next-stream="/stream/"></i></div>',
            },
          ],
        }),
        { headers: { "content-type": CONTENT_TYPE } },
      );
    await p.partial.layers.open(null, "/list/7/", "m");
    await p.flush();
    expect(p.of("sse")).toHaveLength(2);
    for (let i = 0; i < 10; i += 1) {
      p.partial.stream.scan(document.querySelector("main")!);
      p.partial.stream.scan(document.querySelector("dialog")!);
      await vi.advanceTimersByTimeAsync(1000);
    }
    expect(p.of("sse")).toHaveLength(2);
    expect(p.details("partial:error")).toHaveLength(2);
    p.partial.layers.close({ dismiss: true });
    window.history.replaceState(null, "", "/");
  });

  it.each<[string, (p: Room) => void | Promise<void>]>([
    [
      "the visitor signs in",
      (p) => p.partial.setCsrf({ header: "X-CSRFToken", token: "new" }),
    ],
    [
      "the visitor signs in while the tab is hidden",
      (p) => {
        p.visibility.setHidden(true);
        p.partial.setCsrf({ header: "X-CSRFToken", token: "new" });
        p.visibility.setHidden(false);
      },
    ],
    [
      "the container shows on another page",
      (p) => {
        window.history.replaceState(null, "", "/other/");
        p.partial.stream.scan(document);
      },
    ],
    [
      "another container comes once the old one left",
      async (p) => {
        document.querySelector("#s")!.remove();
        await p.flush();
        document.body.insertAdjacentHTML("beforeend", STREAM);
        p.partial.stream.scan(document);
      },
    ],
  ])("is asked for again as %s", async (_name, change) => {
    const p = refused();
    await p.flush();
    p.answers.sse = p.live();
    await change(p);
    await p.flush();
    expect(p.of("sse")).toHaveLength(2);
    expect(p.states().at(-1)).toBe("open sse");
    window.history.replaceState(null, "", "/");
  });

  it("tells no change as the network comes back", async () => {
    const p = refused();
    await p.flush();
    dispatchEvent(new Event("online"));
    await p.flush();
    expect(p.states()).toEqual(["connecting sse", "closed sse"]);
  });

  it("is not asked for again by a filter of its page", async () => {
    const p = refused();
    await p.flush();
    window.history.replaceState(null, "", "/?q=a");
    p.partial.stream.scan(document);
    await p.flush();
    expect(p.of("sse")).toHaveLength(1);
    window.history.replaceState(null, "", "/");
  });
});

describe("the position of a container", () => {
  // The positions the last ask named, as each transport carries them.
  const named = (p: Room): unknown => {
    const last = p.tries().at(-1)!;
    return last.kind === "sse"
      ? (JSON.parse(last.headers.get("X-Next-Cursor") ?? "null") as unknown)
      : p.socket().sent[0]!.last_seq;
  };

  it.each(["ws", "sse"])("goes with it to its next address over %s", async (name) => {
    const ws = name === "ws";
    const p = room({ ws });
    await p.open();
    if (ws) p.socket().say({ type: "patches", data: message(1) });
    else await p.event("next-patches", message(1));
    const reached = { room: { epoch: "e", seq: 1 } };
    const show = async (url: string, path: string): Promise<unknown> => {
      window.history.replaceState(null, "", path);
      addressed(url);
      p.partial.stream.scan(document);
      await p.flush();
      if (ws) await p.hello({ topics: reached });
      else await p.event("next-hello", { protocol: 2, topics: reached });
      return named(p);
    };
    expect(await show("/stream/?team=7", "/")).toEqual(reached);
    expect(await show("/stream/?team=8", "/?q=a")).toEqual(reached);
    expect(p.of("http")).toEqual([]);
    expect(await show("/stream/?team=9", "/other/")).toEqual(ws ? {} : null);
    expect(p.of("http")).toHaveLength(1);
    window.history.replaceState(null, "", "/");
  });

  it("is a copy, which the container left behind does not move", async () => {
    const p = room({ ws: false, html: `${STREAM}<b data-next-stream="/stream/"></b>` });
    await p.open();
    await p.event("next-patches", message(1));
    addressed("/stream/?team=7");
    p.partial.stream.scan(document);
    await p.flush();
    p.bodies[0]!.enqueue(
      encoder.encode(`event: next-patches\ndata: ${JSON.stringify(message(2))}\n\n`),
    );
    await p.flush();
    p.bodies[1]!.error(new TypeError("cut"));
    await p.next();
    expect(named(p)).toEqual({ room: { epoch: "e", seq: 1 } });
  });

  it("names where a container left its stream, not where another took it", async () => {
    const p = room({ ws: false, html: `${STREAM}<b data-next-stream="/stream/"></b>` });
    await p.open();
    await p.event("next-patches", message(1));
    const el = document.querySelector("#s")!;
    el.remove();
    await p.flush();
    await p.event("next-patches", message(2));
    el.setAttribute("data-next-stream", "/stream/?team=7");
    document.body.append(el);
    p.partial.stream.scan(document);
    await p.flush();
    expect(named(p)).toEqual({ room: { epoch: "e", seq: 1 } });
  });

  it.each(["ws", "sse"])(
    "yields to a hello behind it over %s, as of a broker that lost its last writes",
    async (name) => {
      const ws = name === "ws";
      const p = room({ ws });
      const at = (seq: number) => ({ topics: { room: { epoch: "e", seq } } });
      const greet = (seq: number) =>
        ws ? p.hello(at(seq)) : p.event("next-hello", { protocol: 2, ...at(seq) });
      await p.flush();
      await greet(100);
      await vi.advanceTimersByTimeAsync(6000);
      const before = p.of("http").length;
      if (ws) p.socket().close(1013);
      else p.bodies[0]!.error(new TypeError("cut"));
      await p.next();
      await greet(97);
      for (const seq of [98, 99, 100, 101]) {
        const data = {
          ...message(seq),
          ops: [{ op: "event", name: "tick", detail: { seq } }],
        };
        if (ws) p.socket().say({ type: "patches", data });
        else await p.event("next-patches", data);
      }
      await p.flush();
      expect(p.of("http")).toHaveLength(before + 1);
      expect(p.details("next:stream-gap").slice(1)).toEqual([
        { topic: "room", from: 100, to: 97 },
      ]);
      expect(p.details("tick").map(({ seq }) => seq)).toEqual([98, 99, 100, 101]);
    },
  );

  it("moves past a message the server kept from an event stream", async () => {
    const p = room({ ws: false });
    p.answers.sse = p.live({}, "");
    await p.open();
    await p.event("next-skip", { topic: "room", epoch: "e", seq: 1 });
    await p.event("of-another-author", { topic: "room", epoch: "e", seq: 9 });
    p.bodies[0]!.close();
    // Its server names no pause, so it returns within three seconds.
    expect(await p.next()).toEqual(["sse", 1500]);
    expect(named(p)).toEqual({ room: { epoch: "e", seq: 1 } });
    expect(p.details("next:stream-gap")).toEqual([]);
  });

  it("goes with the last event id of an event stream and drops a cursor too long", async () => {
    const p = room({ ws: false });
    await p.open();
    await p.event("next-patches", message(1), "id: \u00e9\n");
    p.bodies[0]!.error(new TypeError("cut"));
    await p.next();
    const [, second] = p.of("sse");
    expect(second!.headers.get("Last-Event-ID")).toBe("\u00c3\u00a9");
    const reached = { epoch: "e", seq: 1 };
    const names = Array.from({ length: 40 }, (_, i) => `${"t".repeat(100)}${i}`);
    const topics = Object.fromEntries(names.map((name) => [name, reached]));
    await p.event("next-hello", { ...HELLO, topics });
    p.bodies[1]!.error(new TypeError("cut"));
    await p.next();
    expect(p.of("sse")[2]!.headers.has("X-Next-Cursor")).toBe(false);
  });

  it("asks another origin with credentials and without a header of the runtime", async () => {
    const p = room({ html: '<i data-next-stream="https://live.test/s/"></i>' });
    await p.flush();
    expect(p.of("grant")).toEqual([]);
    await p.event("next-hello", HELLO);
    await p.event("next-patches", message(1), "id: 1\n");
    p.bodies[0]!.error(new TypeError("cut"));
    await p.next();
    const [, again] = p.of("sse");
    expect([...again!.headers]).toEqual([["accept", "text/event-stream"]]);
    expect([again!.credentials, again!.cache]).toEqual(["include", "no-store"]);
  });
});

describe("the address of a stream", () => {
  const ROOM = '<i id="s" data-next-stream="stream/"></i>';
  const at = (path: string): void => window.history.replaceState(null, "", path);
  const asked = (p: Room): string[] =>
    p.of("sse").map(({ url }) => new URL(url, "http://any.test").pathname);

  beforeEach(() => at("/rooms/1/"));
  afterEach(() => {
    document.head.innerHTML = "";
    at("/");
  });

  it.each<[string, () => void]>([
    ["in place of the last one", () => void (document.body.innerHTML = ROOM)],
    ["in the container the page kept", () => undefined],
  ])("is another one on another page, %s", async (_name, change) => {
    const p = room({ ws: false, html: ROOM });
    await p.open();
    await p.event("next-patches", message(1));
    at("/rooms/2/");
    change();
    p.partial.stream.scan(document);
    await p.flush();
    expect(asked(p)).toEqual(["/rooms/1/stream/", "/rooms/2/stream/"]);
    expect(p.of("sse")[0]!.signal.aborted).toBe(true);
    // Nothing of the first room holds in the second.
    expect(p.of("sse")[1]!.headers.has("X-Next-Cursor")).toBe(false);
    expect(p.partial.stream.size()).toBe(1);
    const urls = p.details("next:stream-state").map(({ url }) => url);
    expect(new Set(urls)).toEqual(new Set(["/rooms/1/stream/", "/rooms/2/stream/"]));
  });

  it("stays the one of its page while a layer holds the address bar", async () => {
    const p = room({ ws: false, html: `<main>${ROOM}</main>` });
    await p.open();
    await p.partial.layers.open(null, "/items/5/", "m");
    expect(window.location.pathname).toBe("/items/5/");
    p.partial.stream.scan(document);
    p.bodies[0]!.error(new TypeError("cut"));
    await p.next();
    expect(asked(p)).toEqual(["/rooms/1/stream/", "/rooms/1/stream/"]);
    p.partial.layers.close({ dismiss: true });
  });

  it("is one for two spellings of it, read by the base of the document", async () => {
    document.head.innerHTML = '<base href="/live/">';
    const twin = '<b data-next-stream="/live/stream/"></b>';
    const p = room({ ws: false, html: ROOM + twin });
    await p.flush();
    expect(asked(p)).toEqual(["/live/stream/"]);
    expect(p.partial.stream.size()).toBe(1);
  });

  it("is reported as written where no one can read it, and costs the page nothing", async () => {
    const p = room({ html: `<i data-next-stream="http://["></i>${STREAM}` });
    p.answers.sse = () => Promise.reject(new TypeError("no such address"));
    await p.flush();
    await p.hello();
    const seen = p.details("next:stream-state").map(({ url, state }) => [url, state]);
    expect(seen).toEqual([
      ["http://[", "connecting"],
      ["/stream/", "connecting"],
      ["/stream/", "open"],
    ]);
  });

  it("is reported whole on another origin that names ours in its query", async () => {
    const hub = `https://hub.test/live?topic=${window.location.origin}/rooms/1/`;
    const p = room({ ws: false, html: `<i data-next-stream="${hub}"></i>` });
    await p.flush();
    const urls = p.details("next:stream-state").map(({ url }) => url);
    expect(new Set(urls)).toEqual(new Set([hub]));
  });

  it("stays the stream it is as the page changes its query and its markup", async () => {
    const p = room({ ws: false, html: ROOM });
    await p.open();
    at("/rooms/1/?q=a");
    document.body.append(document.createElement("p"));
    p.partial.stream.scan(document);
    await p.flush();
    expect(p.of("sse")).toHaveLength(1);
    expect(p.states()).toEqual(["connecting sse", "open sse"]);
  });
});

describe("a network that comes back", () => {
  it("ends the pause of a stream at once", async () => {
    const p = room();
    p.answers.grant = offline;
    await vi.advanceTimersByTimeAsync(60_000);
    const seen = p.tries().length;
    p.answers.grant = grant();
    dispatchEvent(new Event("online"));
    await p.flush();
    const kinds = p.tries().map(({ kind }) => kind);
    expect(kinds.slice(seen)).toEqual(["grant", "socket"]);
  });

  it("asks once for a stream whose pause the network ended", async () => {
    const p = room({ ws: false });
    p.answers.sse = status(500);
    await vi.advanceTimersByTimeAsync(60_000);
    p.answers.sse = p.live();
    const seen = p.of("sse").length;
    dispatchEvent(new Event("online"));
    await p.flush();
    await p.event("next-hello", HELLO);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(p.of("sse")).toHaveLength(seen + 1);
  });

  it.each([true, false])("asks anew where no one answered, ws %s", async (ws) => {
    const p = room({ ws });
    await p.open();
    p.answers.grant = p.answers.sse = stalled;
    if (ws) p.socket().close(4401);
    else p.bodies[0]!.error(new TypeError("cut"));
    const [kind] = (await p.next())!;
    p.answers.grant = grant();
    p.answers.sse = p.live();
    dispatchEvent(new Event("online"));
    await p.flush();
    const asks = p.of(kind);
    expect(asks).toHaveLength(3);
    expect(asks.map(({ signal }) => signal.aborted).slice(1)).toEqual([true, false]);
    // What the network lost speaks against nothing and grows no pause.
    if (ws) await p.hello();
    await vi.advanceTimersByTimeAsync(6000);
    expect(p.states().at(-1)).toBe(ws ? "open ws" : "open sse");
  });

  it("asks a socket for a sign of life and keeps the one that gives it", async () => {
    const p = room();
    await p.open();
    dispatchEvent(new Event("online"));
    expect(p.socket().sent.at(-1)).toEqual({ type: "ping" });
    p.socket().say({ type: "pong" });
    await vi.advanceTimersByTimeAsync(20_000);
    expect(p.sockets).toHaveLength(1);
    dispatchEvent(new Event("online"));
    expect(await p.next()).toEqual(["socket", 5750]);
  });

  it("opens an event stream again from the position it reached and leaves one without", async () => {
    const p = room({ ws: false });
    await p.flush();
    dispatchEvent(new Event("online"));
    await p.flush();
    expect(p.of("sse")).toHaveLength(1);
    await p.event("next-hello", HELLO);
    dispatchEvent(new Event("online"));
    await p.flush();
    const [, again] = p.of("sse");
    expect(again!.headers.get("X-Next-Cursor")).toBe('{"room":{"epoch":"e","seq":0}}');
    expect(p.states().slice(-2)).toEqual(["connecting sse", "open sse"]);
  });

  it("leaves a hidden page asleep", async () => {
    const p = room();
    await p.open();
    p.visibility.setHidden(true);
    dispatchEvent(new Event("online"));
    expect(await p.next()).toBeUndefined();
    expect(p.states().at(-1)).toBe("closed ws");
    p.visibility.setHidden(false);
    expect(await p.next()).toEqual(["socket", 0]);
  });
});
