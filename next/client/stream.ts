// The transport-neutral stream layer owns the life of a connection, its cursors, its
// events, the resync and the visibility. A transport only carries the stream.

import { defaultVisibility } from "./adapters";
import {
  ATTR_STREAM,
  ATTR_ZONE,
  ECHO_LIMIT,
  EPOCH,
  MAX_PAUSE,
  MAX_TOPICS,
  PROTOCOL,
  REQUEST_TIMEOUT_MS,
  SEQ,
  SERVER_TIME,
  TOPIC,
  asString,
  asUrl,
  holding,
  isRecord,
  matching,
  nameOf,
  pageOf,
  resolveUrl,
  zonesIn,
} from "./protocol";
import type { ApplyOptions } from "./apply";
import type { Fields } from "./frames";
import type { Fire, PartialError, Verdict } from "./protocol";
import type { FetchAdapter, Wire } from "./wire";

// A shorter flip re-GETs nothing for a stream that cannot tell what it missed, so
// flicking between tabs does not storm the server.
const RESUME_REVALIDATE_MS = 3000;
// A line that carried the stream for so long worked, so its end is no failure in a row.
const SETTLED_MS = 5000;
// The heartbeats a server may miss before its silence ends the line.
const MISSED_BEATS = 2.5;
// The ceiling of the growing pause, a lower one than that of a request.
const PAUSE_CAP_MS = 30_000;
// The ceiling of a pause the server names, and the time to the trial of a transport.
const LONGEST_MS = MAX_PAUSE * 1000;
// The lines in a row a transport may lose before the next one carries the stream.
const MAX_VAIN = 3;
const STREAM_SELECTOR = `[${ATTR_STREAM}]`;

/** A patches frame body, raw text for the parse hook or an already decoded object. */
export type PatchesData = string | Record<string, unknown>;

/** How a pipe ended, the evidence its transport has and nothing it concludes. */
export interface End {
  // An answer is an end in order, a refusal the last word, silence anything else.
  verdict: Verdict;
  // The ms to stay away, named by the server or a share of the time it named for a
  // crowd. Absent for a loss no one explained.
  retry?: number | undefined;
  // The word the server gave with a refusal.
  code?: string | undefined;
  // The address answered and the transport lost the stream, which speaks against it.
  vain?: boolean;
}

/** What the page has seen of a stream, handed to every pipe that carries it. */
export interface Position extends Fields {
  topics: Map<string, Cursor>;
  /** The place on each topic as the server reads it, in a frame and a header alike. */
  seen(): Record<string, { epoch: string; seq: number }>;
}

/** Start a position at the places an earlier stream reached. */
export const positionAt = (topics: Iterable<[string, Cursor]> = []): Position => ({
  topics: new Map(topics),
  seen() {
    return Object.fromEntries(
      Array.from(this.topics, ([topic, [epoch, seq]]) => [topic, { epoch, seq }]),
    );
  },
});

/** One connection of a transport, which opens once and ends once. */
export interface Pipe {
  // Let go of it past the replies it owes, or at once where it is known dead.
  close(dead?: boolean): void;
  // Ask the server for a sign of life now, the pipe ending without one.
  probe?(): void;
}

/** What a pipe tells the owner of the connection. */
export interface TransportSink {
  // The server granted the stream ahead of its hello, with a sign of life each beat.
  open(this: void, beat: number): void;
  // A sign of life, a frame or a bare byte.
  alive(this: void): void;
  patches(this: void, data: PatchesData): void;
  hello(this: void, data: string): void;
  skip(this: void, data: string): void;
  clock(this: void, serverTime: unknown): void;
  ended(this: void, end: End): void;
}

/** A way to carry a stream, which neither returns nor gives up on its own. */
export interface Transport {
  readonly name: string;
  open(url: string, sink: TransportSink, position: Position): Pipe;
  // Forget what the server granted, as the visitor is another one now.
  renew?(): void;
}

/** The seams every transport asks through, those of the wire. */
export interface AskDeps {
  fetch?: FetchAdapter | undefined;
  origin: string;
  // Its clock, which every span of a stream is measured by, and what takes the pause an
  // overload names, shared by every request of the page.
  wire: Pick<Wire, "now" | "heed" | "after" | "grown" | "report">;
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
  // Mark comma-joined zone names stale, owed until an answer asked for later lands.
  refresh: (names: string) => void;
  fire: Fire;
  document?: Document;
  // The best one first, each next one asked where the one before it does not carry.
  transports: readonly Transport[];
  // The clock of the page and its pauses, the one a server named, the growing one of a
  // loss, and the whole window of an overload.
  wire: Pick<Wire, "now" | "named" | "grown" | "backoff">;
  visibility?: VisibilityAdapter;
  // The address of the page a container is on.
  pageUrl: (el: Element) => string;
  // Told of each hello of another wire protocol, whose owner loads the page for it.
  release?: (() => void) | undefined;
}

/** The bridge handle, scanned per apply and fed own request ids by the wire. */
export interface Stream {
  // Open a stream for every stream container in a freshly inserted subtree.
  scan(root: ParentNode): void;
  // Feed an own request id into the echo ring so the matching event is dropped.
  remember(id: string): void;
  // Drop the id of a mutation that got no reply, re-GETting if its echo was dropped.
  forget(id: string): void;
  // Ask anew for what the server granted or refused, as the visitor is another one now.
  renew(): void;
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

// A counter that starts again gets a new epoch, so a seq is unique only per epoch.
export type Cursor = [epoch: string, seq: number];

/** A pipe as its owner holds it. */
interface Line {
  pipe?: Pipe | undefined;
  rung: number;
  // The ms between two signs of life, above zero only where the server promised them.
  beat: number;
  heard: number;
  // When the server granted it, absent until then.
  since?: number;
  // Where a trial began, as the line beside it goes on from there.
  from?: Position["topics"];
}

/** Where a container stands, the text of its address and the path of its page. */
type Stand = readonly [raw: string, path: string];

interface Connection {
  // The absolute address, resolved on the page of the container that opened it.
  url: string;
  state: "connecting" | "open" | "closed";
  // The stream belongs to the page of the first container, and the last one closes it.
  owners: Map<Element, Stand>;
  position: Position;
  // The place of its transport in the list, past the last one once the server refused.
  rung: number;
  // The line asked or live, absent through a pause.
  line?: Line | undefined;
  // The first transport on trial, while the line carries the stream.
  trial?: Line | undefined;
  // The end of the pause or the next look for a sign of life, and the next trial.
  timer?: ReturnType<typeof setTimeout>;
  retrial?: ReturnType<typeof setTimeout>;
  // The ends since a line settled or a trial took over, and those that speak against
  // the first transport among them.
  failures: number;
  vain: number;
  // Set once this line's hello lands, so a frame is known to follow the live cursor.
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

// Set the newest entry of a map that holds so many at most. Re-inserting keeps the map
// in recency order, so its first key is the oldest.
function keep<V>(map: Map<string, V>, key: string, value: V, most: number): void {
  map.delete(key);
  map.set(key, value);
  for (const oldest of map.keys()) if (map.size > most) map.delete(oldest);
}

/** Build the transport-independent stream state machine. */
export function createStream(deps: StreamDeps): Stream {
  const doc = deps.document ?? document;
  const { wire, transports } = deps;
  const visibility = deps.visibility ?? defaultVisibility();
  // Keyed by url so a re-scan of a re-inserted container opens no second stream.
  const connections = new Map<string, Connection>();
  // The place each container left its last stream at, where its next address goes on.
  const left = new WeakMap<Element, [path: string, topics: Position["topics"]]>();
  // A ring of the last ECHO_LIMIT own ids, true once an echo was dropped for the id.
  const echo = new Map<string, boolean>();
  // A tab loaded in the background starts paused, so its first show opens the pipes.
  let paused = visibility.hidden();
  // The clock at the last pause, so resume measures the hidden span.
  let pausedAt = paused ? wire.now() : 0;
  let detachVisibility: (() => void) | null = null;
  const offsets: number[] = [];
  const listeners = new Set<Listener>();
  let currentMeta: StreamMeta | undefined;
  const observer = new MutationObserver(() => prune());
  observer.observe(doc.documentElement, { childList: true, subtree: true });

  function offset(): number {
    if (offsets.length === 0) return 0;
    const sorted = [...offsets].sort((a, b) => a - b);
    // The one middle sample of an odd count, the two of an even one.
    const middle = sorted.slice((sorted.length - 1) >> 1, (sorted.length >> 1) + 1);
    return middle.reduce((sum, sample) => sum + sample, 0) / middle.length;
  }

  function sampleTime(serverTime: unknown): void {
    if (!Number.isFinite(serverTime)) return;
    offsets.push((serverTime as number) - Date.now());
    if (offsets.length > 5) offsets.shift();
  }

  const serverNow = (): number => Date.now() + offset();

  function setState(
    connection: Connection,
    state: Connection["state"],
    code?: string,
  ): void {
    if (connection.state === state) return;
    connection.state = state;
    const { url } = connection;
    const own = doc.location.origin;
    deps.fire("next:stream-state", {
      // The path alone on the origin of the page, as an address in markup reads.
      url: url.startsWith(`${own}/`) ? url.slice(own.length) : url,
      transport: transports[connection.rung]?.name,
      state,
      code,
    });
  }

  // The page of a stream, read as it is needed, since a filter can change its query. A
  // connection is dropped with its last container, so a live one always has the first. A
  // layer and the page under it may share one stream, and a zone both hold changes on the
  // last page that subscribed.
  function contextOf({ owners }: Connection): ApplyOptions & { page: Element } {
    const { value: first } = owners.keys().next() as IteratorYieldResult<Element>;
    const pages = [...owners.keys()].map(pageOf).reverse();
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

  // Let go of both lines of a connection and of whatever it waits for.
  function hang(connection: Connection): void {
    clearTimeout(connection.timer);
    clearTimeout(connection.retrial);
    const { line, trial } = connection;
    connection.line = connection.trial = undefined;
    line?.pipe?.close();
    trial?.pipe?.close();
  }

  // Drop the containers that left the document or name another stream now, and close a
  // connection with its last one. One with a relative address may name another one by
  // its page alone, which only a scan tells, as the page moves ahead of its markup.
  function prune(found?: ReadonlyMap<Element, string>): void {
    for (const connection of connections.values()) {
      const { owners, position, url } = connection;
      for (const [el, [raw, path]] of owners)
        if (!el.isConnected || rawOf(el) !== raw || (found?.get(el) ?? url) !== url) {
          owners.delete(el);
          left.set(el, [path, new Map(position.topics)]);
        }
      if (owners.size > 0) continue;
      hang(connection);
      setState(connection, "closed");
      connections.delete(url);
    }
  }

  const refused = (connection: Connection): boolean => !transports[connection.rung];

  // Ask for the stream, once a pause the server named to any request is over.
  function dial(connection: Connection): void {
    clearTimeout(connection.timer);
    setState(connection, "connecting");
    const hold = wire.named();
    if (hold > 0) connection.timer = setTimeout(dial, hold, connection);
    else {
      const line: Line = { rung: connection.rung, beat: 0, heard: wire.now() };
      connection.live = false;
      connection.line = line;
      // An ask no one answers ends by itself, whatever deadline the page set.
      connection.timer = setTimeout(lose, REQUEST_TIMEOUT_MS, connection, line);
      ask(connection, line);
    }
  }

  // Open one pipe. What comes of it counts only while the connection holds its line.
  function ask(connection: Connection, line: Line): void {
    const held =
      <T>(handle: (value: T) => void) =>
      (value: T): void => {
        if (connection.line === line || connection.trial === line) handle(value);
      };
    line.pipe = transports[line.rung]?.open(
      connection.url,
      {
        open: held((beat: number) => granted(connection, line, beat)),
        alive: held<void>(() => (line.heard = wire.now())),
        patches: held((data: PatchesData) => onFrame(connection, data)),
        hello: held((data: string) => onHello(connection, line, data)),
        skip: held((data: string) => onSkip(connection, data)),
        clock: held(sampleTime),
        ended: held((end: End) => ended(connection, line, end)),
      },
      connection.position,
    );
  }

  // Take the stream the server granted, a line on trial in place of the one beside it.
  function granted(connection: Connection, line: Line, beat: number): void {
    if (connection.trial === line) {
      connection.trial = undefined;
      hang(connection);
      connection.line = line;
      connection.rung = line.rung;
      connection.failures = connection.vain = 0;
      // The stream was open, and the event still names the transport it is on now.
      connection.state = "connecting";
    }
    clearTimeout(connection.timer);
    line.beat = beat;
    line.since = line.heard = wire.now();
    setState(connection, "open");
    listen(connection, line);
  }

  // A line that promised signs of life and gives none is dead, whatever it reports.
  function listen(connection: Connection, line: Line): void {
    if (!(line.beat > 0)) return;
    const rest = line.heard + line.beat * MISSED_BEATS - wire.now();
    if (rest > 0) connection.timer = setTimeout(listen, rest, connection, line);
    else lose(connection, line);
  }

  function lose(connection: Connection, line: Line): void {
    ended(connection, line, { verdict: "silence" }, true);
  }

  // Try the first transport beside the one in use, once nothing holds the page back.
  function retry(connection: Connection, ms = LONGEST_MS): void {
    connection.retrial = setTimeout(() => {
      const hold = wire.backoff();
      if (hold > 0) {
        retry(connection, hold);
        return;
      }
      const from = new Map(connection.position.topics);
      connection.trial = { rung: 0, beat: 0, heard: 0, from };
      ask(connection, connection.trial);
    }, ms);
  }

  // The one place that reads an end as the next transport, a pause or the last word.
  function ended(connection: Connection, line: Line, end: End, dead?: boolean): void {
    line.pipe?.close(dead);
    if (connection.trial === line) {
      connection.trial = undefined;
      retry(connection);
      return;
    }
    clearTimeout(connection.timer);
    connection.line = undefined;
    const { verdict, retry: named, code, vain } = end;
    const { since, rung } = line;
    const settled = since !== undefined && wire.now() - since >= SETTLED_MS;
    if (settled || (verdict === "answer" && connection.live)) connection.failures = 0;
    connection.failures += 1;
    if (!settled) connection.vain += vain ? 1 : 0;
    else if (rung === 0) connection.vain = 0;
    const final = verdict === "refusal";
    if ((final || connection.vain >= MAX_VAIN) && transports[rung + 1]) {
      connection.rung = rung + 1;
      if (!final) retry(connection);
      dial(connection);
      return;
    }
    if (final) {
      refuse(connection, code);
      return;
    }
    setState(connection, "connecting");
    const { failures } = connection;
    // The time the server named is the least. The growing pause joins it from the second
    // end in a row, or where no time was named.
    const alone = named !== undefined && failures < 2;
    const wait = Math.max(named ?? 0, alone ? 0 : wire.grown(failures, PAUSE_CAP_MS));
    connection.timer = setTimeout(dial, Math.min(wait, LONGEST_MS), connection);
  }

  // The word of the server is final for the page, so the connection stays to keep it.
  function refuse(connection: Connection, code?: string): void {
    hang(connection);
    setState(connection, "closed", code);
    connection.rung = transports.length;
    deps.fire("partial:error", {
      kind: "network",
      error: code ?? null,
    } satisfies PartialError);
  }

  // Ask from the first transport with a clean count, a hidden page once it shows.
  function restart(connection: Connection): void {
    hang(connection);
    connection.rung = connection.failures = connection.vain = 0;
    if (!paused) dial(connection);
  }

  // The lost messages may have named any zone, so all of them are stale, or those of
  // one page when it is given.
  function resync(gaps: Gap[], page?: Element): void {
    const names = zonesIn(doc)
      .filter((el) => page === undefined || pageOf(el) === page)
      .map(nameOf);
    if (names.length > 0) deps.refresh(names.join());
    for (const gap of gaps) deps.fire("next:stream-gap", gap);
  }

  // False for a duplicate. An empty epoch is a never-published topic, not a restart.
  function advance(
    connection: Connection,
    topic: string,
    epoch: string,
    seq: number,
  ): boolean {
    const previous = connection.position.topics.get(topic);
    if (previous?.[0] === epoch && seq <= previous[1]) return false;
    keep(connection.position.topics, topic, [epoch, seq], MAX_TOPICS);
    const restarted =
      previous !== undefined && previous[0] !== epoch && previous[0] !== "";
    // A topic idle past the replay TTL restarts at seq 1, all of it seen live.
    const adopted = restarted && seq === 1 && connection.live === true;
    if (previous !== undefined && !adopted && (seq > previous[1] + 1 || restarted))
      resync([{ topic, from: previous[1], to: seq }]);
    return true;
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

  function onHello(connection: Connection, line: Line, data: string): void {
    const raw = control(data);
    if (raw === undefined) return;
    // A server of another release speaks frames this runtime may misread. The page asks
    // to load for it, and while it stays the stream waits for one it understands.
    if (raw.protocol !== PROTOCOL) {
      ended(connection, line, { verdict: "silence" });
      deps.release?.();
      return;
    }
    if (line.since === undefined)
      granted(connection, line, Number(raw.heartbeat) * 1000);
    connection.live = true;
    sampleTime(raw[SERVER_TIME]);
    const topics = raw.topics;
    if (!isRecord(topics)) return;
    // A hello lists every granted topic, so a cursor for any other is dead weight.
    const cursor = connection.position.topics;
    for (const topic of cursor.keys())
      if (!Object.hasOwn(topics, topic)) cursor.delete(topic);
    const gaps: Gap[] = [];
    let missed = false;
    for (const [topic, position] of Object.entries(topics)) {
      if (!isRecord(position)) continue;
      const seq = position[SEQ];
      if (!isSeq(seq)) continue;
      const epoch = asString(position[EPOCH]) ?? "";
      const previous = cursor.get(topic);
      // The line a trial ran beside may have brought more than this hello knows of. Any
      // other place ahead of it is one the broker lost, and the hello is the truth.
      const began = line.from?.get(topic);
      const least = began?.[0] === epoch ? began[1] : 0;
      if (
        previous?.[0] === epoch &&
        (previous[1] === seq || (line.from && previous[1] > seq && seq >= least))
      ) {
        // An idle topic reads as never published once its replay TTL passes, so its
        // equal position hides a message that came and expired while the tab was away.
        missed ||= connection.away && epoch === "";
        continue;
      }
      keep(cursor, topic, [epoch, seq], MAX_TOPICS);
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
            typeof raw[SERVER_TIME] === "number" ? raw[SERVER_TIME] : serverNow(),
        };
        try {
          for (const op of Array.isArray(raw.ops) ? raw.ops : []) {
            if (!isRecord(op) || op.op !== "event") continue;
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

  // An element the stream selector matched carries the attribute.
  function rawOf(el: Element): string {
    return String(el.getAttribute(ATTR_STREAM));
  }

  // The path of the page a container is on, as a filter changes its query in place.
  function pathOf(el: Element): string {
    return deps.pageUrl(el).replace(/[?#].*/s, "");
  }

  // The address of a container on its page, which holds while a layer over that page
  // moved the address bar. A base element of the document stands for every page of it.
  function urlOf(el: Element): string {
    const { baseURI, URL: shown } = doc;
    const page = baseURI === shown ? resolveUrl(deps.pageUrl(el), doc) : baseURI;
    return asUrl(rawOf(el), page)?.href ?? rawOf(el);
  }

  // Let a container share the stream of its address, false where there is none. A
  // refusal holds for the pages it was given to, so another page asks again.
  function join(el: Element, url: string): boolean {
    const known = connections.get(url);
    if (!known) return false;
    const path = pathOf(el);
    const told = [...known.owners.values()].some(([, page]) => page === path);
    known.owners.set(el, [rawOf(el), path]);
    if (refused(known) && !told) restart(known);
    return true;
  }

  function scan(root: ParentNode): void {
    // A container a patch removed while the chunk was loading opens no stream.
    const found = new Map(
      matching(root, STREAM_SELECTOR)
        .filter((el) => el.isConnected && rawOf(el) !== "")
        .map((el) => [el, urlOf(el)]),
    );
    // Joined ahead of the prune, so a container in place of its twin keeps the stream.
    const fresh = [...found].filter(([el, url]) => !join(el, url));
    prune(found);
    for (const [el, url] of fresh) {
      if (join(el, url)) continue;
      const path = pathOf(el);
      const [at, topics] = left.get(el) ?? [];
      const connection: Connection = {
        url,
        state: "closed",
        owners: new Map([[el, [rawOf(el), path]]]),
        position: positionAt(at === path ? topics : undefined),
        rung: 0,
        failures: 0,
        vain: 0,
        away: false,
      };
      connections.set(connection.url, connection);
      restart(connection);
    }
  }

  // The network is back, so a pause is over and so is an ask it may have lost. A live
  // line has to give a sign, and one that cannot opens again from its position.
  function online(): void {
    for (const connection of connections.values()) {
      const { line, position } = connection;
      if (paused || refused(connection)) continue;
      const pipe = line?.pipe;
      if (line?.since !== undefined) {
        pipe?.probe?.();
        if (pipe?.probe || position.topics.size === 0) continue;
      }
      connection.line = undefined;
      pipe?.close(true);
      dial(connection);
    }
  }

  // Pausing keeps the cursors, so the next hello tells what the hidden tab missed.
  function pause(): void {
    if (paused) return;
    paused = true;
    pausedAt = wire.now();
    for (const connection of connections.values()) {
      hang(connection);
      setState(connection, "closed");
    }
  }

  // On returning visibility every paused connection reopens. A stream with topics learns
  // from its hello what it missed. One without a cursor cannot, so past the threshold
  // the zones re-GET. A tab hidden again before the hello stays away.
  function resume(): void {
    // A second visible event must not reopen live pipes over the open ones.
    if (!paused) return;
    paused = false;
    const revalidate = wire.now() - pausedAt >= RESUME_REVALIDATE_MS;
    const asleep = [...connections.values()].filter((held) => !refused(held));
    for (const connection of asleep) {
      connection.away ||= revalidate;
      restart(connection);
    }
    if (revalidate && asleep.some(({ position }) => position.topics.size === 0))
      resync([]);
  }

  detachVisibility = visibility.onChange(() => {
    if (visibility.hidden()) pause();
    else resume();
  });
  addEventListener("online", online);

  const exposed = {
    scan,
    remember: (id) => keep(echo, id, false, ECHO_LIMIT),
    forget,
    renew() {
      for (const transport of transports) transport.renew?.();
      // What the last visitor was refused may be granted to this one.
      for (const connection of connections.values())
        if (refused(connection)) restart(connection);
    },
    size: () => connections.size,
    now: serverNow,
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
      for (const connection of connections.values()) hang(connection);
      removeEventListener("online", online);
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
