// The SSE transport reads an event stream through fetch, as EventSource keeps the
// status, the pause and the silence of a failed one to itself.

import { defaultFetch } from "./adapters";
import { onNewSecret } from "./csrf";
import { frames } from "./frames";
import { createStream } from "./stream";
import type {
  AskDeps,
  End,
  Stream,
  StreamDeps,
  StreamMeta,
  Transport,
  VisibilityAdapter,
} from "./stream";
import {
  EVENT_STREAM,
  HEADER_ACCEPT,
  HEADER_CURSOR,
  HEADER_HEARTBEAT,
  MAX_CURSOR,
  SPREAD_MS,
  SSE_END,
  SSE_HELLO,
  SSE_PATCHES,
  SSE_SKIP,
  asString,
  asUrl,
  carries,
  judged,
  mime,
  share,
} from "./protocol";
import type { WsTransportFactory } from "./ws";

/** The seams the SSE factory draws on, injectable so jsdom-blind pieces stay testable. */
export type SseDeps = Omit<StreamDeps, "transports"> &
  Partial<Pick<StreamDeps, "transports">> &
  Omit<AskDeps, "origin"> & {
    // The transport of a page whose server takes sockets.
    websocket?: WsTransportFactory | undefined;
    // The CSRF token of the page, whose secret tells one visitor from another.
    token?: string | undefined;
  };

/** The bridge handle scanned per apply, fed own request ids and tokens by the page. */
export type Sse = Omit<Stream, "renew"> & {
  renew(token: string | undefined): void;
};

export type SseFactory = (deps: SseDeps) => Sse;

/** Build the bridge over the transports the server offers, the best one first. */
export function createSse(deps: SseDeps): Sse {
  // A document outside a window has no address.
  const { origin } =
    (deps.document?.location as Location | null | undefined) ?? location;
  const ask = { ...deps, origin };
  const socket = deps.websocket?.(ask);
  const sse = createSseTransport(ask);
  const transports = socket ? [socket, sse] : [sse];
  const stream = createStream({ transports, ...deps });
  return { ...stream, renew: onNewSecret(deps.token, () => stream.renew()) };
}

/** Read a stream of server-sent events for the owner of the connection. */
export function createSseTransport({
  fetch = defaultFetch(),
  origin,
  wire,
}: AskDeps): Transport {
  return {
    name: "sse",
    open(url, sink, position) {
      const controller = new AbortController();

      const read = async (): Promise<End> => {
        const headers: Record<string, string> = { [HEADER_ACCEPT]: EVENT_STREAM };
        // A header of ours would cost a stream of another origin a preflight.
        const own = asUrl(url)?.origin === origin;
        if (own) {
          const { id, topics } = position;
          const cursor = latin(JSON.stringify(position.seen()));
          if (topics.size > 0 && cursor.length <= MAX_CURSOR)
            headers[HEADER_CURSOR] = cursor;
          if (id) headers["Last-Event-ID"] = latin(id);
        }
        const response = await fetch(url, {
          headers,
          credentials: "include",
          cache: "no-store",
          signal: controller.signal,
        });
        // The overload of another origin holds back no request to this one.
        if (!carries(response))
          return {
            verdict: judged(response.status),
            retry: own ? wire.heed(response) : undefined,
          };
        const body = response.body?.getReader();
        // A page in its place, as of a sign-in, says nothing of the stream.
        if (!body || mime(response).toLowerCase() !== EVENT_STREAM)
          return { verdict: "silence" };
        sink.open(Number(response.headers.get(HEADER_HEARTBEAT)) * 1000);
        const heard = {
          read: async () => {
            const part = await body.read();
            sink.alive();
            return part;
          },
        };
        for await (const [event, data] of frames(heard, position)) {
          if (event === SSE_PATCHES) sink.patches(data);
          else if (event === SSE_HELLO) sink.hello(data);
          else if (event === SSE_SKIP) sink.skip(data);
          else if (event === SSE_END) return { verdict: "refusal", code: codeOf(data) };
        }
        // A body that ends in order was ended on purpose, a cut one throws.
        return { verdict: "answer", retry: share(position.retry ?? SPREAD_MS) };
      };

      void read()
        .catch((): End => ({ verdict: "silence" }))
        .then((end) => {
          controller.abort();
          sink.ended(end);
        });
      return { close: () => controller.abort() };
    },
  };
}

// The bytes of a text as a header carries them, which takes no character past a byte.
const latin = (text: string): string =>
  String.fromCharCode(...new TextEncoder().encode(text));

function codeOf(data: string): string | undefined {
  try {
    return asString((JSON.parse(data) as { code?: unknown } | null)?.code);
  } catch {
    return undefined;
  }
}

export type { StreamMeta, VisibilityAdapter };
