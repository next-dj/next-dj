// The WebSocket transport, a session-bound ticket negotiated over the stream URL. Its
// socket also carries the requests and the events of the page.

import { defaultFetch, defaultWebSocket } from "./adapters";
import type { AskDeps, End, Pipe, Position, StreamMeta, Transport } from "./stream";
import {
  CLOSE_GOING_AWAY,
  CLOSE_SESSION,
  CLOSE_TOPIC_DENIED,
  CLOSE_TRY_AGAIN,
  EVENT_STREAM,
  FORM_RUNNING,
  HEADER_ACCEPT,
  HEADER_FORM,
  HEADER_REPEAT,
  HEADER_TRANSPORT,
  MAX_FRAME,
  PROTOCOL,
  REFUSAL_DISABLED,
  REFUSAL_STALE,
  SPREAD_MS,
  asString,
  asUrl,
  carries,
  isRecord,
  judged,
  mime,
  share,
} from "./protocol";
import type { Reply, Tunnel, Unanswered } from "./wire";

// The ms a server needs at most for a ticket, a hello, or any word once it is asked.
const SIGN_MS = 5000;
// Used until a hello names the server's upstream handler timeout.
const ACK_MS = 5000;
const MAX_UP = 16384;
const TUNNEL_S = 30;
// A margin over the server's own timeout, so its timeout answer arrives first.
const MARGIN_S = 5;
// The codes a server ends all its sockets with at once, no fault of the transport. The
// middle one is the restart of an ASGI server, which no code of ours names.
const SERVICE = [CLOSE_GOING_AWAY, 1012, CLOSE_TRY_AGAIN];
const LOST: Unanswered = { reason: "closed" };

type Frame = Record<string, unknown>;

interface Limits {
  ms: number;
  headers: string[];
  prefixes: string[];
  csrf: string | undefined;
  // Whether the server runs a numbered form once wherever its repeat lands.
  repeats: boolean;
}

interface Link {
  send: (body: string) => void;
  topics: Set<string>;
  replies: Map<string, (reply: Frame | null) => void>;
  // The visitor it speaks for, and none once the server found it stale.
  born: number;
  tunnel: Limits;
  // Set until a hello advertises the tunnel, and again once the server refuses it.
  off: boolean;
  frame: number;
  up: number;
  ack: number;
  renewed: boolean;
  // Look for signs of life while a reply is owed.
  watch: () => void;
  // Open it anew, as it no longer speaks for the visitor.
  renew: () => void;
  // Set once its owner let go of it, so the last reply it owes closes the socket.
  closing?: () => void;
  connection?: string | undefined;
}

interface Grant {
  url: string;
  ticket: string;
  // The visitor it was granted to, and until when.
  born: number;
  until: number;
}

/** A WebSocket seam that returns a send function only after the handshake opens. */
export interface WebSocketAdapter {
  open(
    url: string,
    onOpen: (send: (body: string) => void) => void,
    onMessage: (body: unknown) => void,
    onClose: (code: number) => void,
  ): { close(): void };
}

/** The seams the lazy WebSocket factory needs, all replaceable in tests. */
export interface WsTransportDeps extends AskDeps {
  socket?: WebSocketAdapter | undefined;
}

export interface SocketTransport extends Transport {
  up(topic: string, name: string, data: unknown, ack?: boolean): Promise<boolean>;
  http: Tunnel;
  renew(): void;
  tag<T extends StreamMeta | undefined>(meta: T): T;
}

export type WsTransportFactory = (deps: WsTransportDeps) => SocketTransport;

/** Create the WebSocket transport, whose sockets carry requests as well. */
export function createWebSocketTransport({
  fetch = defaultFetch(),
  socket = defaultWebSocket(),
  origin,
  wire,
}: WsTransportDeps): SocketTransport {
  const links = new Set<Link>();
  // The ticket of each stream, good for every handshake until it expires.
  const grants = new WeakMap<Position, Grant>();
  // The streams whose socket is opened anew for a handshake that had gone stale.
  const renewed = new WeakSet<Position>();
  let asked = 0;
  // The number of the visitor, another one once the secret of the page changed.
  let visitor = 0;
  // The ms the server last said its clients are to return within once it cuts them all.
  let spread = SPREAD_MS;

  const drain = (link: Link): void => {
    if (link.replies.size > 0) return;
    if (link.closing) link.closing();
    else if (link.born !== visitor && links.has(link)) link.renew();
  };

  const ask = (
    link: Link | undefined,
    frame: Frame,
    ms: number,
    limit: "frame" | "up",
    ack = true,
  ): Promise<Frame | null> | undefined => {
    if (link === undefined) return undefined;
    const id = String((asked += 1));
    const body = JSON.stringify(ack ? { ...frame, id } : frame);
    if (new TextEncoder().encode(body).length > link[limit]) return undefined;
    if (!ack) {
      link.send(body);
      return Promise.resolve({ ok: true });
    }
    return new Promise((resolve) => {
      const settle = (reply: Frame | null): void => {
        clearTimeout(timer);
        link.replies.delete(id);
        resolve(reply);
        drain(link);
      };
      const timer = setTimeout(settle, ms, { status: 0, error: "timeout" });
      link.replies.set(id, settle);
      link.send(body);
      if (link.replies.size === 1) link.watch();
    });
  };

  const holder = (topic: string): Link | undefined =>
    [...links].find((open) => open.topics.has(topic));

  // The ticket a stream address answers with, or how it failed to.
  const negotiate = async (url: string, signal: AbortSignal): Promise<Grant | End> => {
    // A socket serves the origin of the page alone, and so does its ticket.
    if (asUrl(url)?.origin !== origin) return { verdict: "refusal" };
    const born = visitor;
    const response = await fetch(url, {
      method: "GET",
      credentials: "same-origin",
      headers: { [HEADER_TRANSPORT]: "ws", [HEADER_ACCEPT]: "application/json" },
      signal,
    });
    if (!carries(response))
      return { verdict: judged(response.status), retry: wire.heed(response) };
    const kind = mime(response).toLowerCase();
    const json = kind === "application/json";
    const target = json && grantOf(await response.json(), origin, wire.now());
    if (target) return { ...target, born };
    // An event stream or a ticket no one here can read means no socket, and a page a
    // sign-in or a maintenance that passes.
    return { verdict: json || kind === EVENT_STREAM ? "refusal" : "silence" };
  };

  // A form whose reply went with its socket goes out again as it is, marked as a repeat,
  // and waits for the copy that may still run, as long as its sender waits for it.
  const repeat = async (
    init: RequestInit,
    resend: () => Promise<Response>,
  ): Promise<Reply | Unanswered> => {
    const headers = new Headers(init.headers);
    headers.set(HEADER_REPEAT, "1");
    init.headers = headers;
    for (let attempt = 1; !init.signal?.aborted; attempt += 1) {
      const response = await resend();
      if (response.status === 503) {
        // Nothing tells the server of the first copy now, so it runs no repeat.
        wire.report(response);
        break;
      }
      if (response.headers.get(HEADER_FORM) !== FORM_RUNNING)
        return { response, url: response.url, redirected: response.redirected };
      const ms = wire.after(response) || wire.grown(attempt);
      await new Promise((go) => setTimeout(go, ms));
    }
    return LOST;
  };

  return {
    name: "ws",
    tag(meta) {
      if (meta) meta.connection = holder(meta.topic)?.connection;
      return meta;
    },
    up(topic, name, data, ack) {
      const link = holder(topic);
      const reply = ask(
        link,
        { type: "up", topic, name, data },
        link?.ack ?? ACK_MS,
        "up",
        ack,
      );
      return reply?.then((frame) => frame?.ok === true) ?? Promise.resolve(false);
    },
    http(target, init, csrf, resend) {
      const pairs = [...new Headers(init.headers)];
      const headers = Object.fromEntries(pairs);
      const body = tunnelBody(init.body, headers);
      const link = [...links].find((open) => open.born === visitor && !open.off);
      if (
        link === undefined ||
        pairs.some(
          ([key]) =>
            !link.tunnel.headers.includes(key) &&
            !link.tunnel.prefixes.some((prefix) => key.startsWith(prefix)) &&
            key !== (link.tunnel.csrf ?? csrf?.toLowerCase()),
        ) ||
        body === undefined
      )
        return undefined;
      const url = new URL(target);
      return ask(
        link,
        {
          type: "http",
          method: init.method,
          path: url.pathname + url.search,
          headers,
          body,
        },
        link.tunnel.ms,
        "frame",
      )?.then((reply) => {
        if (reply === null)
          return link.tunnel.repeats && resend ? repeat(init, resend) : LOST;
        if (reply.status !== 0) return tunnelResponse(reply, url);
        const stale = reply.error === REFUSAL_STALE;
        if (reply.error === REFUSAL_DISABLED || (stale && link.renewed))
          link.off = true;
        else if (stale) {
          link.born = -1;
          drain(link);
        }
        return reply.retry === true ? undefined : { reason: String(reply.error) };
      });
    },
    renew() {
      visitor += 1;
      links.forEach(drain);
    },
    open(url, sink, position): Pipe {
      // Set once the owner is done with the pipe, which may still wait for its replies.
      let over = false;
      let controller: AbortController | undefined;
      let active: { close(): void } | undefined;
      let link: Link | undefined;
      let sign: ReturnType<typeof setTimeout> | undefined;
      let live = false;
      // The pause the server named, sent ahead of its close.
      let hint: number | undefined;

      // Let go of the socket, whose replies are lost with it.
      const finish = (): void => {
        clearTimeout(sign);
        controller?.abort();
        const [gone, control] = [link, active];
        link = active = undefined;
        if (gone) {
          links.delete(gone);
          for (const settle of gone.replies.values()) settle(null);
        }
        control?.close();
      };

      const end = (verdict: End["verdict"], rest?: Partial<End>): void => {
        finish();
        if (over) return;
        over = true;
        sink.ended({ verdict, ...rest });
      };

      const lose = (rest: Partial<End>): void =>
        end("silence", hint === undefined ? rest : { retry: hint });

      // A dead socket reports nothing for minutes, so one that owes a word is asked for
      // a sign of life twice and ends without one.
      const watch = (missed = 0): void => {
        clearTimeout(sign);
        sign = setTimeout(() => {
          if (missed > 1) lose({ vain: true });
          else probe(missed);
        }, SIGN_MS / 2);
      };
      const probe = (missed = 0): void => {
        link?.send('{"type":"ping"}');
        watch(missed + 1);
      };

      const connect = async (): Promise<void> => {
        const kept = grants.get(position);
        const usable = kept?.born === visitor && kept.until > wire.now();
        controller = new AbortController();
        // A ticket that never comes speaks against the socket, as SSE needs none.
        sign = setTimeout(() => lose({ vain: true }), SIGN_MS);
        const grant = usable ? kept : await negotiate(url, controller.signal);
        if (over) return;
        clearTimeout(sign);
        if ("verdict" in grant) {
          end(grant.verdict, grant);
          return;
        }
        grants.set(position, grant);
        // Nothing of a socket counts once it is let go of, as its close still reports.
        const mine = (): boolean => active === opened;
        // A handshake lost without a word speaks against the socket only with a ticket
        // just drawn, as HTTP worked then. The next attempt draws its own.
        const lost = (): void => {
          if (!live && hint === undefined) grants.delete(position);
          lose(live || !usable ? { vain: true } : {});
        };
        const ended = (code: number): void => {
          if (!mine()) return;
          if (code !== CLOSE_SESSION && code !== CLOSE_TOPIC_DENIED) {
            if (SERVICE.includes(code)) lose({ retry: share(spread) });
            else lost();
            return;
          }
          grants.delete(position);
          if (code === CLOSE_TOPIC_DENIED) end("refusal", { code: "auth" });
          else if (live) end("silence", { retry: 0 });
          // A server that refuses a new ticket refuses all, a kept one is just old.
          else if (!usable) end("refusal", { code: "auth" });
          else {
            finish();
            dial();
          }
        };
        const opened = socket.open(
          grant.url,
          (send) => {
            if (!mine()) return;
            link = {
              send,
              topics: new Set(),
              replies: new Map(),
              born: grant.born,
              tunnel: limitsOf({}),
              off: true,
              frame: MAX_FRAME,
              up: MAX_UP,
              ack: ACK_MS,
              renewed: renewed.delete(position),
              watch,
              renew: () => {
                renewed.add(position);
                grants.delete(position);
                // Ended by the page itself, so it is no loss and grows no pause.
                end("answer", { retry: 0 });
              },
            };
            send(
              JSON.stringify({
                type: "sub",
                ticket: grant.ticket,
                last_seq: position.seen(),
              }),
            );
          },
          (body) => {
            const held = link;
            if (!mine() || held === undefined || typeof body !== "string") return;
            let frame: unknown;
            try {
              frame = JSON.parse(body);
            } catch {
              // No server of ours speaks so, yet a closed pipe waits for its reply.
              if (!over) end("refusal");
              return;
            }
            if (!isRecord(frame)) return;
            const { type } = frame;
            if (type === "ping") held.send('{"type":"pong"}');
            else if (type === "ack" || type === "http")
              held.replies.get(String(frame.id))?.(frame);
            if (live && link) {
              if (held.replies.size > 0) watch();
              else clearTimeout(sign);
            }
            // A socket its owner let go of only waits for its replies.
            if (over) return;
            sink.alive();
            if (type === "hello") {
              live = true;
              clearTimeout(sign);
              held.topics = new Set(
                isRecord(frame.topics) ? Object.keys(frame.topics) : [],
              );
              const { tunnel, upstream } = frame;
              const limits = isRecord(upstream) ? upstream : {};
              spread = positive(frame.reconnect, SPREAD_MS);
              held.up = positive(limits.frame, MAX_UP);
              held.ack = (positive(limits.timeout, 0) + MARGIN_S) * 1000;
              held.connection = asString(frame.connection);
              if (isRecord(tunnel)) {
                held.off = false;
                held.frame = positive(tunnel.frame, MAX_FRAME);
                held.tunnel = limitsOf(tunnel);
              }
              links.add(held);
              sink.hello(body);
            } else if (type === "patches") {
              if (typeof frame.data === "string" || isRecord(frame.data))
                sink.patches(frame.data);
            } else if (type === "skip") sink.skip(body);
            else if (type === "ping") sink.clock(frame.server_time);
            else if (type === "error") {
              if (typeof frame.retry === "number" && frame.retry >= 0)
                hint = frame.retry;
              if (frame.code === "auth") {
                clearTimeout(sign);
                sign = setTimeout(ended, SIGN_MS, CLOSE_SESSION);
              }
            }
            drain(held);
          },
          ended,
        );
        active = opened;
        // An accepted socket that never says hello would otherwise hang the stream.
        sign = setTimeout(lost, SIGN_MS);
      };

      const dial = (): void => void connect().catch(() => end("silence"));

      dial();
      return {
        probe,
        close(dead) {
          if (over) return;
          over = true;
          // A sent request may have run on the server, so its reply is awaited first.
          if (link && !dead && link.replies.size > 0) {
            links.delete(link);
            link.closing = finish;
          } else finish();
        },
      };
    },
  };
}

function positive(value: unknown, fallback: number): number {
  return typeof value === "number" && value > 0 ? value : fallback;
}

function names(value: unknown, fallback: string[]): string[] {
  return Array.isArray(value)
    ? value.filter((name): name is string => typeof name === "string")
    : fallback;
}

function limitsOf(tunnel: Frame): Limits {
  return {
    ms: (positive(tunnel.timeout, TUNNEL_S) + MARGIN_S) * 1000,
    headers: names(tunnel.headers, ["accept", "content-type"]),
    prefixes: names(tunnel.prefixes, ["x-next-"]),
    csrf: asString(tunnel.csrf),
    repeats: tunnel.repeats === true,
  };
}

function tunnelBody(
  body: RequestInit["body"],
  headers: Record<string, string>,
): string | undefined {
  if (typeof body === "string") return body;
  if (body === undefined || body === null) return "";
  if (!(body instanceof FormData || body instanceof URLSearchParams)) return undefined;
  const fields: string[][] = [];
  for (const [key, value] of body) {
    if (typeof value !== "string") return undefined;
    fields.push([key, value]);
  }
  headers["content-type"] = "application/x-www-form-urlencoded;charset=UTF-8";
  return new URLSearchParams(fields).toString();
}

function tunnelResponse(reply: Frame, url: URL): Reply {
  if (typeof reply.status !== "number")
    throw new Error(`tunnel refused the request: ${String(reply.error)}`);
  const headers = new Headers(
    isRecord(reply.headers) ? (reply.headers as Record<string, string>) : {},
  );
  const empty = reply.status === 204 || reply.status === 205 || reply.status === 304;
  const response = new Response(
    empty ? null : typeof reply.body === "string" ? reply.body : "",
    {
      status: reply.status,
      headers,
    },
  );
  const location = headers.get("location");
  if (location === null || reply.status < 300 || reply.status >= 400)
    return { response, url: "", redirected: false };
  const next = asUrl(location, url.href);
  if (next?.origin !== url.origin) throw new TypeError("cross-origin redirect refused");
  return { response, url: next.href, redirected: true };
}

function grantOf(
  value: unknown,
  origin: string,
  drawn: number,
): Omit<Grant, "born"> | undefined {
  if (
    !isRecord(value) ||
    value.protocol !== PROTOCOL ||
    value.transport !== "ws" ||
    typeof value.ticket !== "string" ||
    value.ticket.length === 0 ||
    typeof value.url !== "string"
  )
    return undefined;
  const target = asUrl(value.url, origin);
  if (
    target?.origin !== origin ||
    (target.protocol !== "http:" && target.protocol !== "https:")
  )
    return undefined;
  target.protocol = target.protocol === "https:" ? "wss:" : "ws:";
  return {
    url: target.href,
    ticket: value.ticket,
    until: drawn + positive(value.expires_in, 0) * 1000,
  };
}
