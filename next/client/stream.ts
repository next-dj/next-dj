// The transport-neutral stream layer owns cursors, resync, events, and visibility.

import { defaultVisibility } from "./adapters";
import {
  ATTR_STREAM,
  ATTR_ZONE,
  ECHO_LIMIT,
  EPOCH,
  PROTOCOL,
  SEQ,
  SERVER_TIME,
  TOPIC,
  asString,
  holding,
  isRecord,
  matching,
  pageOf,
} from "./protocol";
import type { ApplyOptions } from "./apply";
import type { Fire, PartialError } from "./protocol";

// A shorter flip re-GETs nothing for a stream that cannot tell what it missed, so
// flicking between tabs does not storm the server.
const RESUME_REVALIDATE_MS = 3000;
// The server refuses a subscribe frame whose cursor names more topics than this.
const MAX_CURSOR = 64;
// The placeholder control before a real socket exists, and the lasting control of
// a connection registered while paused whose socket resume opens.
const NOOP: TransportControl = { close: () => undefined };
const STREAM_SELECTOR = `[${ATTR_STREAM}]`;

/** A patches frame body, raw text for the parse hook or an already decoded object. */
export type PatchesData = string | Record<string, unknown>;

/** The handle returned by a transport and closed on teardown. */
export interface TransportControl {
  close(): void;
  // The transport actually carrying the stream, when it differs from the named one.
  readonly transport?: string | undefined;
}

/** Messages a transport delivers to the shared stream protocol. */
export interface TransportSink {
  patches(this: void, data: PatchesData): void;
  hello(this: void, data: string): void;
  skip(this: void, data: string): void;
  // A terminal frame, the server denied or revoked access and the stream stays closed.
  end(this: void, data: string): void;
  clock(this: void, serverTime: unknown): void;
  opened(this: void): void;
  closed(this: void, reason: "fatal" | "transient"): void;
}

/** A transport owns framing and connection setup, while stream state stays shared. */
export interface Transport {
  readonly name: string;
  open(
    url: string,
    sink: TransportSink,
    cursor?: ReadonlyMap<string, Readonly<Cursor>>,
  ): TransportControl;
}

/** The visibility seam over document.visibilityState and visibilitychange. */
export interface VisibilityAdapter {
  hidden(): boolean;
  onChange(listener: () => void): () => void;
}

/** The seams the bridge draws on, injectable so jsdom-blind pieces stay testable. */
export interface StreamDeps {
  // A parsed envelope goes through the same apply pipeline as an HTTP response.
  apply: (raw: unknown, options: ApplyOptions) => void;
  parse?: (body: string) => unknown;
  // Mark comma-joined zone names stale, settled once the GETs they caused are.
  refresh: (names: string) => Promise<void>;
  fire: Fire;
  document?: Document;
  transport: Transport;
  visibility?: VisibilityAdapter;
  // The address of the page a container is on.
  pageUrl: (el: Element) => string;
  // The monotonic clock the resume gate reads to measure the hidden span.
  now?: () => number;
  // Told when a hello names another wire protocol, the runtime then reloads once.
  release?: (current: boolean) => void;
}

/** The bridge handle, scanned per apply and fed own request ids by the wire. */
export interface Stream {
  // Open a stream for every stream container in a freshly inserted subtree.
  scan(root: ParentNode): void;
  // Feed an own request id into the echo ring so the matching event is dropped.
  remember(id: string): void;
  // Drop the id of a mutation that got no reply, re-GETting if its echo was dropped.
  forget(id: string): void;
  size(): number;
  /** Estimate server epoch time in milliseconds from recent stream frames. */
  now(): number;
  /** Median server clock offset in milliseconds. */
  offset(): number;
  /** Listen to one named event from one topic without changing the global event detail. */
  on(
    topic: string,
    name: string,
    callback: (detail: Record<string, unknown>, meta: StreamMeta) => void,
  ): () => void;
  /** Metadata for the event currently being delivered to a callback. */
  meta(): StreamMeta | undefined;
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

export type StreamFactory = (deps: StreamDeps) => Stream;

// A counter that starts again gets a new epoch, so a seq is unique only per epoch.
export type Cursor = [epoch: string, seq: number];

interface Connection {
  url: string;
  control: TransportControl;
  state: "connecting" | "open" | "closed";
  // The stream containers, whose page the stream belongs to. The last one closes it.
  owners: Set<Element>;
  cursor: Map<string, Cursor>;
  // Set once this socket's hello lands, so a frame is known to follow the live cursor.
  live?: boolean;
  // The tab was hidden past the threshold and no hello has landed since.
  away: boolean;
}

interface Gap extends Record<string, unknown> {
  topic: string;
  from: number;
  to: number;
}

/** Metadata carried beside a topic event, never merged into its detail. */
export interface StreamMeta {
  topic: string;
  epoch: string;
  seq: number | undefined;
  serverTime: number;
  connection?: string | undefined;
}

interface Listener {
  topic: string;
  name: string;
  callback: (detail: Record<string, unknown>, meta: StreamMeta) => void;
}

function isSeq(value: unknown): value is number {
  return Number.isSafeInteger(value) && (value as number) >= 0;
}

/** Build the transport-independent stream state machine. */
export function createStream(deps: StreamDeps): Stream {
  const doc = deps.document ?? document;
  const transport = deps.transport;
  const visibility = deps.visibility ?? defaultVisibility();
  const now = deps.now ?? (() => Date.now());
  // Keyed by url so a re-scan of a re-inserted container opens no second stream.
  const connections = new Map<string, Connection>();
  // A ring of the last ECHO_LIMIT own ids, true once an echo was dropped for the id.
  // A Map keeps insertion order, so its first key is the oldest.
  const echo = new Map<string, boolean>();
  // A tab loaded in the background starts paused, so its first show opens the sockets.
  let paused = visibility.hidden();
  // The clock at the last pause, so resume measures the hidden span.
  let pausedAt = paused ? now() : 0;
  let detachVisibility: (() => void) | null = null;
  // The resyncs whose GETs have not settled yet.
  let resyncing = 0;
  const offsets: number[] = [];
  const listeners = new Set<Listener>();
  let currentMeta: StreamMeta | undefined;
  const observer = new MutationObserver(prune);
  observer.observe(doc.documentElement, { childList: true, subtree: true });

  function offset(): number {
    if (offsets.length === 0) return 0;
    const sorted = [...offsets].sort((a, b) => a - b);
    // The one middle sample of an odd count, the two of an even one.
    const middle = sorted.slice((sorted.length - 1) >> 1, (sorted.length >> 1) + 1);
    return middle.reduce((sum, sample) => sum + sample, 0) / middle.length;
  }

  function sampleTime(serverTime: unknown): void {
    if (typeof serverTime !== "number" || !Number.isFinite(serverTime)) return;
    offsets.push(serverTime - now());
    if (offsets.length > 5) offsets.shift();
  }

  function setState(
    connection: Connection,
    state: Connection["state"],
    code?: string,
  ): void {
    if (connection.state === state) return;
    connection.state = state;
    deps.fire("next:stream-state", {
      url: connection.url,
      transport: connection.control.transport ?? transport.name,
      state,
      code,
    });
  }

  function isCurrent(connection: Connection): boolean {
    return connections.get(connection.url) === connection;
  }

  // The page of a stream, read as it is needed, since a filter can change its query. A
  // connection is dropped with its last container, so a live one always has the first. A
  // layer and the page under it may share one stream, and a zone both hold changes on the
  // last page that subscribed.
  function contextOf({ owners }: Connection): ApplyOptions & { page: Element } {
    const { value: first } = owners.values().next() as IteratorYieldResult<Element>;
    const pages = [...owners].map(pageOf).reverse();
    return {
      page: pageOf(first),
      owner: deps.pageUrl(first),
      pages: {
        get(zone) {
          const zones = matching(doc, holding(ATTR_ZONE, zone));
          const held = zones.map(pageOf);
          return pages.find((page) => held.includes(page));
        },
      },
    };
  }

  function detachConnection(connection: Connection, code?: string): void {
    connection.control.close();
    setState(connection, "closed", code);
    connections.delete(connection.url);
  }

  // Drop the containers that left the document or name another stream now, and close a
  // connection with its last one.
  function prune(): void {
    for (const connection of connections.values()) {
      const { owners, url } = connection;
      for (const el of owners)
        if (!el.isConnected || streamUrl(el) !== url) owners.delete(el);
      if (owners.size === 0) detachConnection(connection);
    }
  }

  // The lost messages may have named any zone, so all of them are stale, or those of
  // one page when it is given.
  function resync(gaps: Gap[], page?: Element): void {
    const names = matching(doc, `[${ATTR_ZONE}]`)
      .filter((el) => page === undefined || pageOf(el) === page)
      .map((el) => el.getAttribute(ATTR_ZONE));
    if (names.length > 0) {
      const settled = (): void => void (resyncing -= 1);
      resyncing += 1;
      deps.refresh(names.join()).then(settled, settled);
    }
    for (const gap of gaps) deps.fire("next:stream-gap", gap);
  }

  // False for a duplicate. An empty epoch is a never-published topic, not a restart.
  function advance(
    connection: Connection,
    topic: string,
    epoch: string,
    seq: number,
  ): boolean {
    const previous = connection.cursor.get(topic);
    if (previous?.[0] === epoch && seq <= previous[1]) return false;
    track(connection, topic, [epoch, seq]);
    const restarted =
      previous !== undefined && previous[0] !== epoch && previous[0] !== "";
    // A topic idle past the replay TTL restarts at seq 1, all of it seen live.
    const adopted =
      restarted && seq === 1 && connection.live === true && resyncing === 0;
    if (previous !== undefined && !adopted && (seq > previous[1] + 1 || restarted))
      resync([{ topic, from: previous[1], to: seq }]);
    return true;
  }

  // Re-inserting keeps the map in recency order, so the oldest topic goes first.
  function track(connection: Connection, topic: string, position: Cursor): void {
    const cursor = connection.cursor;
    cursor.delete(topic);
    cursor.set(topic, position);
    if (cursor.size <= MAX_CURSOR) return;
    // Insertion order makes the first key the oldest.
    for (const oldest of cursor.keys()) {
      cursor.delete(oldest);
      break;
    }
  }

  function control(data: string): Record<string, unknown> | undefined {
    let raw: unknown;
    try {
      raw = JSON.parse(data);
    } catch (error) {
      deps.fire("partial:error", {
        kind: "parse",
        body: data,
        error,
      } satisfies PartialError);
      return undefined;
    }
    return isRecord(raw) ? raw : undefined;
  }

  function onHello(connection: Connection, data: string): void {
    const raw = control(data);
    if (raw === undefined) return;
    // A server of another release speaks frames this runtime may misread.
    if (raw.protocol !== PROTOCOL) {
      detachConnection(connection, "protocol");
      deps.release?.(false);
      return;
    }
    connection.live = true;
    sampleTime(raw[SERVER_TIME]);
    const topics = raw.topics;
    if (!isRecord(topics)) return;
    // A hello lists every granted topic, so a cursor for any other is dead weight.
    for (const topic of connection.cursor.keys())
      if (!Object.hasOwn(topics, topic)) connection.cursor.delete(topic);
    const gaps: Gap[] = [];
    let missed = false;
    for (const [topic, position] of Object.entries(topics)) {
      if (!isRecord(position)) continue;
      const seq = position[SEQ];
      if (!isSeq(seq)) continue;
      const epoch = asString(position[EPOCH]) ?? "";
      const previous = connection.cursor.get(topic);
      if (previous?.[0] === epoch && previous[1] === seq) {
        // An idle topic reads as never published once its replay TTL passes, so its
        // equal position hides a message that came and expired while the tab was away.
        missed ||= connection.away && epoch === "";
        continue;
      }
      track(connection, topic, [epoch, seq]);
      missed ||= previous !== undefined;
      if (previous !== undefined || seq > 0)
        gaps.push({ topic, from: previous?.[1] ?? 0, to: seq });
    }
    connection.away = false;
    // A first hello covers the time between the render of its page and the subscription,
    // so it names the zones of that page only.
    if (missed || gaps.length > 0)
      resync(gaps, missed ? undefined : contextOf(connection).page);
  }

  function onSkip(connection: Connection, data: string): void {
    const raw = control(data);
    const topic = asString(raw?.[TOPIC]);
    const seq = raw?.[SEQ];
    if (topic !== undefined && isSeq(seq))
      advance(connection, topic, asString(raw?.[EPOCH]) ?? "", seq);
  }

  function remember(id: string): void {
    // Re-inserting renews the id, so its newest use decides its age.
    echo.delete(id);
    echo.set(id, false);
    if (echo.size <= ECHO_LIMIT) return;
    for (const oldest of echo.keys()) {
      echo.delete(oldest);
      break;
    }
  }

  function isEcho(id: string | undefined): boolean {
    if (id === undefined || !echo.has(id)) return false;
    echo.set(id, true);
    return true;
  }

  // A mutation with no reply may have committed, and an echo already dropped for it
  // left the zones behind, so they re-GET. An echo still to come applies itself.
  function forget(id: string): void {
    const dropped = echo.get(id);
    echo.delete(id);
    if (dropped === true) resync([]);
  }

  // A frame that fails to parse or apply fires partial:error and the stream lives on.
  function onFrame(connection: Connection, data: PatchesData): void {
    try {
      onMessage(connection, data);
    } catch (error) {
      deps.fire("partial:error", {
        kind: "parse",
        body: typeof data === "string" ? data : JSON.stringify(data),
        error,
      } satisfies PartialError);
    }
  }

  function onMessage(connection: Connection, data: PatchesData): void {
    // Read ahead of the listeners of the frame, as one may take the container away. One
    // that moves the address of its page moves the frame along.
    const context = contextOf(connection);
    const raw: unknown =
      typeof data === "string" ? (deps.parse ?? JSON.parse)(data) : data;
    if (isRecord(raw)) {
      sampleTime(raw[SERVER_TIME]);
      const topic = asString(raw[TOPIC]);
      const seq = raw[SEQ];
      if (topic !== undefined) {
        const epoch = asString(raw[EPOCH]) ?? "";
        // The gap check runs first, so an own echo cannot hide a lost frame.
        if (
          (isSeq(seq) && !advance(connection, topic, epoch, seq)) ||
          isEcho(asString(raw.request_id))
        )
          return;
        currentMeta = {
          topic,
          epoch,
          seq: isSeq(seq) ? seq : undefined,
          serverTime:
            typeof raw[SERVER_TIME] === "number" ? raw[SERVER_TIME] : now() + offset(),
        };
        try {
          for (const op of Array.isArray(raw.ops) ? raw.ops : []) {
            if (!isRecord(op) || op.op !== "event" || typeof op.name !== "string")
              continue;
            const detail = isRecord(op.detail) ? op.detail : {};
            for (const listener of listeners) {
              if (listener.topic === topic && listener.name === op.name) {
                try {
                  listener.callback(detail, currentMeta);
                } catch (error) {
                  console.error("[next] listener threw", error);
                }
              }
            }
          }
          if (context.page.isConnected) context.owner = deps.pageUrl(context.page);
          deps.apply(raw, context);
        } finally {
          currentMeta = undefined;
        }
        return;
      }
      if (isEcho(asString(raw.request_id))) return;
    }
    deps.apply(raw, context);
  }

  // A fatal error evicts the connection and fires partial:error once, a transient one
  // is left to the native reconnect so no toast spins on every retry.
  function onError(connection: Connection, code?: string): void {
    detachConnection(connection, code);
    deps.fire("partial:error", {
      kind: "network",
      error: code ?? null,
    } satisfies PartialError);
  }

  // Open a stream for its containers, a paused predecessor handing over its cursor.
  function openConnection(
    url: string,
    owners: Iterable<Element>,
    cursor?: Map<string, Cursor>,
    away = false,
  ): void {
    const connection: Connection = {
      url,
      control: NOOP,
      state: "closed",
      owners: new Set(owners),
      cursor: new Map(cursor),
      away,
    };
    connections.set(url, connection);
    // A container scanned while hidden registers but defers its socket to resume.
    if (paused) return;
    setState(connection, "connecting");
    const live =
      <T>(handle: (value: T) => void) =>
      (value: T): void => {
        if (!paused && isCurrent(connection)) handle(value);
      };
    connection.control = transport.open(
      url,
      {
        patches: live((data: PatchesData) => onFrame(connection, data)),
        hello: live((data: string) => onHello(connection, data)),
        skip: live((data: string) => onSkip(connection, data)),
        end: live((data: string) => onError(connection, asString(control(data)?.code))),
        clock: live(sampleTime),
        opened: live<void>(() => {
          connection.live = false;
          setState(connection, "open");
        }),
        closed: live((reason: "fatal" | "transient") => {
          if (reason === "fatal") onError(connection);
          else setState(connection, "connecting");
        }),
      },
      connection.cursor,
    );
  }

  // An element the stream selector matched carries the attribute.
  function streamUrl(el: Element): string {
    return String(el.getAttribute(ATTR_STREAM));
  }

  function scan(root: ParentNode): void {
    prune();
    for (const el of matching(root, STREAM_SELECTOR)) {
      // A container a patch removed while the chunk was loading opens no stream.
      if (!el.isConnected) continue;
      const url = streamUrl(el);
      if (url === "") continue;
      const existing = connections.get(url);
      if (existing !== undefined) {
        existing.owners.add(el);
        continue;
      }
      openConnection(url, [el]);
    }
  }

  // Pausing keeps the cursors, so the next hello tells what the hidden tab missed.
  function pause(): void {
    if (paused) return;
    paused = true;
    pausedAt = now();
    for (const connection of connections.values()) {
      connection.control.close();
      setState(connection, "closed");
    }
  }

  // On returning visibility every paused connection reopens. A stream with topics learns
  // from its hello what it missed. One without a cursor cannot, so past the threshold
  // the zones re-GET. A tab hidden again before the hello stays away.
  function resume(): void {
    // A second visible event must not reopen live sockets over the open ones.
    if (!paused) return;
    paused = false;
    const revalidate = now() - pausedAt >= RESUME_REVALIDATE_MS;
    const pending = [...connections.values()];
    connections.clear();
    for (const { url, owners, cursor, away } of pending)
      openConnection(url, owners, cursor, revalidate || away);
    if (revalidate && pending.some(({ cursor }) => cursor.size === 0)) resync([]);
  }

  detachVisibility = visibility.onChange(() => {
    if (visibility.hidden()) pause();
    else resume();
  });

  const exposed = {
    scan,
    remember,
    forget,
    size: () => connections.size,
    now: () => now() + offset(),
    offset,
    on(topic, name, callback) {
      const listener = { topic, name, callback };
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
    meta: () => currentMeta,
  } satisfies Omit<Stream, "_reset"> as Stream;

  TEST: {
    exposed._reset = () => {
      for (const connection of connections.values()) connection.control.close();
      connections.clear();
      observer.disconnect();
      echo.clear();
      offsets.length = 0;
      listeners.clear();
      currentMeta = undefined;
      paused = false;
      pausedAt = 0;
      if (detachVisibility !== null) detachVisibility();
      detachVisibility = null;
    };
  }

  return exposed;
}
