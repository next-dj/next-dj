// Link prefetch for the router: intent and viewport wishes under a request limit, the
// full request a press sends ahead of its click, and the cache a visit takes from.

import { defaultObserver } from "./adapters";
import { inPlace, isPlainActivation } from "./events";
import { ORDER_VIEWPORT } from "./kernel";
import {
  ACCEPT,
  HEADER_ACCEPT,
  assetKey,
  ATTR_ACTION,
  ATTR_CONFIRM,
  ATTR_LAYER,
  ATTR_PREFETCH,
  ATTR_PRESS,
  CONTENT_TYPE,
  HEADER_ORIGIN,
  HEADER_PREFETCH,
  HEADER_VERSION,
  PREFETCH_FULL,
  PREFETCH_SHELL,
  ROUTER_CLEAR,
  bare,
  isRecord,
  matching,
  mime,
  says,
} from "./protocol";
import type { Flight, HistoryHost, Kept, Prefetched, Prefetcher } from "./router";
import type { IntersectionAdapter } from "./triggers";
import type { FetchAdapter } from "./wire";

// A page the visitor may open next, queued until a request slot frees up. An urgent
// wish (a press, a focus) jumps the queue, a viewport wish waits for a spare slot. A
// visit that finds it in flight adopts it, and the answer goes to the visit alone.
interface Wish {
  urgent: boolean;
  settle: () => void;
  done: Promise<void>;
  el?: Element | undefined;
  stop?: (() => void) | undefined;
  controller?: AbortController;
  adopt?: (kept: Kept | undefined) => void;
}

// A prefetched answer kept for the visit, the shell living longer than a full page.
interface Cached {
  expires: number;
  raw: Record<string, unknown>;
  response: Response;
  stored: number;
}

// The full request a pointer press sent, held for the click that usually follows.
interface Press {
  url: string;
  key: string;
  // The epoch it was asked in.
  asked: number;
  link: HTMLAnchorElement;
  timer: ReturnType<typeof setTimeout>;
  flight: Flight;
  disarm: () => void;
  response?: Response;
}

type Net = Navigator & { connection?: { saveData?: boolean; effectiveType?: string } };

const SKIP =
  `[download],[rel~=external],[${ATTR_PREFETCH}=off],[${ATTR_CONFIRM}],` +
  `[${ATTR_ACTION}]`;
const MODE = ATTR_PREFETCH;
const PRESS = ATTR_PRESS;
const VIEWPORT = `[${MODE}=viewport] a[href],a[href][${MODE}=viewport]`;
// The refused and the fetched URLs a page remembers, the oldest dropped past this many.
const REMEMBERED = 200;
// The prefetches in flight at once, one kept free for an urgent wish.
const LIMIT = 3;
// How long a press waits for its click before its answer goes to the cache.
const HOLD = 1000;

// Remember a URL at the young end of a bounded set.
function remember(urls: Set<string>, url: string): void {
  urls.delete(url);
  urls.add(url);
  for (const old of urls) if (urls.size > REMEMBERED) urls.delete(old);
}

export function createPrefetch(
  host: HistoryHost,
  listening: AddEventListenerOptions = {},
  observer: IntersectionAdapter = defaultObserver(),
): Prefetcher {
  const doc = document;
  const cfg = host.settings;
  const cache = new Map<string, Cached>();
  const wishes = new Map<string, Wish>();
  const refused = new Set<string>();
  const tried = new Set<string>();
  const seen = new WeakSet<Element>();
  let aimed: HTMLAnchorElement | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let pressed: Press | undefined;
  let touched: string | undefined;
  let x = NaN;
  let y = NaN;

  // An answer only fits the layout chain it was asked under, so the chain is in the key.
  const cacheKey = (id: string): string => {
    const chain = host.chain().map((layout) => layout[0] + layout[1]);
    return `${id} ${chain.join()}`;
  };

  // The page a prefetch brings is a base one, whatever layer is over it.
  const onScreen = (url: string): boolean => url === bare(host.pages.base().url);

  // A layer link answers with its zone for the page it opens over, so both join its URL.
  const requestId = (href: string, zone?: string | null): string =>
    zone ? `${bare(href)} ${zone} ${host.pages.pathFor()}` : bare(href);

  const urlIn = (id: string): URL => new URL(id.replace(/ .*/, ""));

  const linkId = (link: HTMLAnchorElement): string =>
    requestId(host.pages.link(link) ?? "", link.getAttribute(ATTR_LAYER));

  const request = (
    id: string,
    signal: AbortSignal,
    depth: string,
  ): Promise<Response> => {
    const [url = "", zone, origin = ""] = id.split(" ");
    // No redirected answer is kept, so only a press, whose click may take it, follows.
    const redirect = depth === PREFETCH_SHELL ? "manual" : undefined;
    return zone
      ? host.exchange(url, {
          signal,
          kind: "prefetch",
          zone,
          headers: {
            [HEADER_ACCEPT]: ACCEPT,
            [HEADER_ORIGIN]: origin,
            [HEADER_PREFETCH]: PREFETCH_FULL,
          },
          speculative: true,
          redirect,
        })
      : host.ask(url, signal, { [HEADER_PREFETCH]: depth }, redirect);
  };

  // Whether the overload breaker holds every prefetch back.
  const overloaded = (): boolean => host.backoff() > 0;

  // A layer body stays unread for the layer to apply, so its record holds the facts
  // the cache reads. A navigation body is the envelope, kept when it lists layouts.
  const readAnswer = async (id: string, response: Response): Promise<unknown> => {
    const type = mime(response);
    if (!response.ok || response.redirected || type !== (cfg().type ?? CONTENT_TYPE))
      return undefined;
    if (id.includes(" "))
      return { complete: true, version: response.headers.get(HEADER_VERSION) };
    const raw = host.parse(type, await response.text());
    return isRecord(raw) && Array.isArray(raw.layouts) ? raw : undefined;
  };

  const preloadStyles = (assets: unknown, urgent: boolean): void => {
    const known = new Set(
      [...doc.querySelectorAll<HTMLLinkElement>("link[href]")].map((el) =>
        assetKey(el.href, doc),
      ),
    );
    for (const asset of Array.isArray(assets) ? (assets as unknown[]) : []) {
      if (
        !isRecord(asset) ||
        typeof asset.url !== "string" ||
        !asset.url ||
        asset.load !== "link"
      )
        continue;
      // The identity the asset loader keys a sheet by, so a fragment preloads no twin.
      const key = assetKey(asset.url, doc);
      if (known.has(key)) continue;
      known.add(key);
      const link = doc.createElement("link");
      link.rel = urgent ? "preload" : "prefetch";
      link.as = "style";
      link.href = asset.url;
      if (host.nonce) link.nonce = host.nonce;
      doc.head.append(link);
    }
  };

  const cancelBody = (entry?: Pick<Prefetched, "response">): void =>
    void entry?.response?.body?.cancel().catch(() => undefined);

  const evict = (key: string): void => {
    cancelBody(cache.get(key));
    cache.delete(key);
  };

  const clear = (): void => {
    for (const key of cache.keys()) evict(key);
  };

  const hasRoom = (): boolean => {
    const now = Date.now();
    const stale = now - 1000 * (cfg().prefetch_ttl ?? 30);
    const pointed = aimed ? cacheKey(linkId(aimed)) : "";
    const limit = (cfg().prefetch_entries ?? 16) - inFlight();
    for (const [key, entry] of cache)
      if (
        entry.expires <= now ||
        (cache.size >= limit && entry.stored <= stale && key !== pointed)
      )
        evict(key);
    return cache.size < limit;
  };

  const inFlight = (): number => {
    let flying = 0;
    for (const wish of wishes.values()) if (wish.controller) flying += 1;
    return flying;
  };

  // Drop the wishes no request left for, those of a link in view kept when asked.
  const forget = (kept = false): void => {
    for (const [queued, held] of wishes)
      if (!held.controller && !(kept && held.stop)) {
        wishes.delete(queued);
        held.settle();
      }
  };

  // A page asked while a mutation is in flight could show what it is about to change.
  const writing = (): boolean => isNaN(host.epoch());

  // A 204 refuses this page for good, and an answer that opened the overload breaker
  // drops the wishes still queued, the breaker holding back every prefetch after them.
  const obeyServer = (url: string, response: Response): void => {
    if (response.status === 204) remember(refused, url);
    if (overloaded()) forget();
  };

  const store = (
    key: string,
    raw: unknown,
    response: Response,
    urgent: boolean,
    asked: number,
  ): boolean => {
    // An answer asked before or during a mutation shows the page as it was.
    if (!isRecord(raw) || asked !== host.epoch()) return false;
    const now = Date.now();
    const life =
      raw.complete === true
        ? (cfg().prefetch_ttl ?? 30)
        : (cfg().prefetch_shell_ttl ?? 300);
    evict(key);
    cache.set(key, { expires: now + 1000 * life, raw, response, stored: now });
    for (const old of cache.keys())
      if (cache.size > (cfg().prefetch_entries ?? 16)) evict(old);
    preloadStyles(raw.assets, urgent);
    return true;
  };

  // An answer from another asset version would only load hard, so it counts as stale.
  const current = (raw: Record<string, unknown>): boolean => {
    const known = host.version();
    return !known || known === raw.version;
  };

  const freshEntry = (found: Cached | undefined): Cached | undefined =>
    found && found.expires > Date.now() && current(found.raw) ? found : undefined;

  // A press that saw no click hands its answer to the cache, or stops it unread.
  const releasePress = (kept = true): void => {
    const held = pressed;
    if (!held) return;
    pressed = undefined;
    clearTimeout(held.timer);
    const { response } = held;
    if (!kept || !response) {
      held.disarm();
      held.flight.stop();
    } else
      void readAnswer(held.url, response)
        .then((raw) => store(held.key, raw, response, true, held.asked))
        .catch(() => false)
        .then((stored) => {
          held.disarm();
          if (!stored) held.flight.stop();
        });
  };

  // A press sends the full request at once, so the click that follows finds it under way.
  const startPress = (link: HTMLAnchorElement): void => {
    const url = linkId(link);
    if (pressed?.url === url) return;
    releasePress();
    const key = cacheKey(url);
    const queued = wishes.get(url);
    if (
      freshEntry(cache.get(key))?.raw.complete === true ||
      (queued?.controller && url.includes(" ")) ||
      refused.has(url) ||
      onScreen(url) ||
      writing() ||
      overloaded()
    )
      return;
    if (queued && !queued.controller) {
      wishes.delete(url);
      queued.settle();
    }
    const controller = new AbortController();
    const held: Press = {
      url,
      key,
      asked: host.epoch(),
      link,
      timer: setTimeout(releasePress, HOLD),
      disarm: host.arm(controller),
      flight: {
        answer: request(url, controller.signal, PREFETCH_FULL).then(
          (response) => {
            obeyServer(url, response);
            if (response.status === 204 || overloaded()) return undefined;
            held.response = response;
            return response;
          },
          () => undefined,
        ),
        stop: () => controller.abort(),
      },
    };
    pressed = held;
  };

  // A wish ends on the deadline like any request, so a stalled one frees its slot.
  const send = (url: string, wish: Wish): void => {
    const controller = (wish.controller = new AbortController());
    const disarm = host.arm(controller);
    const { signal } = controller;
    const key = cacheKey(url);
    const asked = host.epoch();
    void request(url, signal, PREFETCH_SHELL)
      .then(async (response) => {
        obeyServer(url, response);
        if (says(response, ROUTER_CLEAR)) host.flush();
        const raw = await readAnswer(url, response);
        if (signal.aborted) return;
        remember(tried, url);
        wish.stop?.();
        if (wish.adopt && isRecord(raw) && current(raw)) {
          preloadStyles(raw.assets, true);
          wish.adopt({ raw, response });
        } else if (wish.adopt || !store(key, raw, response, wish.urgent, asked))
          cancelBody({ response });
      })
      .catch(() => undefined)
      .then(() => {
        disarm();
        wishes.delete(url);
        wish.adopt?.(undefined);
        wish.settle();
        sendWishes();
      });
  };

  // Send the queued wishes while slots are free, urgent first, the last slot kept for one.
  const sendWishes = (): void => {
    while (!writing()) {
      let pick: [string, Wish] | undefined;
      for (const entry of wishes)
        if (!entry[1].controller && (entry[1].urgent || !pick)) pick = entry;
      const flying = inFlight();
      if (!pick || flying >= LIMIT) return;
      const [url, wish] = pick;
      if (wish.el?.isConnected === false) {
        wishes.delete(url);
        wish.stop?.();
        wish.settle();
        continue;
      }
      if (!wish.urgent && (flying >= LIMIT - 1 || !hasRoom())) return;
      send(url, wish);
    }
  };

  const queueWish = (
    url: string,
    urgent: boolean,
    el?: Element,
    stop?: () => void,
  ): Promise<void> => {
    if (urgent && writing()) return Promise.resolve();
    const held = wishes.get(url);
    if (held) {
      if (stop) {
        held.el = el;
        held.stop = stop;
      }
      if (urgent && !held.controller) {
        held.urgent = true;
        wishes.delete(url);
        wishes.set(url, held);
        sendWishes();
      }
      return held.done;
    }
    if (
      pressed?.url === url ||
      host.going() === url ||
      onScreen(url) ||
      !host.owned(urlIn(url)) ||
      freshEntry(cache.get(cacheKey(url))) ||
      refused.has(url) ||
      overloaded()
    )
      return Promise.resolve();
    let settle!: () => void;
    const done = new Promise<void>((resolve) => (settle = resolve));
    wishes.set(url, { urgent, settle, done, el, stop });
    sendWishes();
    return done;
  };

  const dropWish = (el: Element | undefined, pointer = false): void => {
    const url = el instanceof HTMLAnchorElement ? linkId(el) : "";
    const wish = wishes.get(url);
    if (!wish || wish.controller || wish.el !== el) return;
    if (pointer && wish.stop) wish.urgent = false;
    else {
      wishes.delete(url);
      wish.settle();
    }
  };

  // The visit that claims a press arms its own deadline over the flight.
  const claimPress = (url: string): Press | undefined => {
    const held = pressed;
    if (held?.url !== url) return undefined;
    pressed = undefined;
    clearTimeout(held.timer);
    held.disarm();
    return held;
  };

  // A prefetch in flight handed to a visit, which stops it once its own request answers
  // first. An answer that still arrives after the stop is let go unread.
  const adopt = (wish: Wish): Flight<Kept> => {
    const answer = new Promise<Kept | undefined>((resolve) => (wish.adopt = resolve));
    return {
      answer,
      stop: () => {
        wish.controller?.abort();
        void answer.then(cancelBody);
      },
    };
  };

  // A visit takes the cached answer or the press in flight, never both for one URL, and
  // adopts a prefetch still under way rather than waiting for it or asking it again.
  const takeAnswer = (url: string, held: Press | undefined): Prefetched | undefined => {
    const wish = wishes.get(url);
    if (touched === url) touched = undefined;
    const key = cacheKey(url);
    const kept = freshEntry(cache.get(key));
    if (kept) cache.delete(key);
    else evict(key);
    const pending = !kept && wish?.controller ? adopt(wish) : undefined;
    if (wish && !wish.controller) {
      wishes.delete(url);
      wish.settle();
    }
    if (!kept && !held && !pending) return undefined;
    return { raw: kept?.raw, response: kept?.response, flight: held?.flight, pending };
  };

  // The first useful answer of a prefetch in flight and of a request of one's own sent
  // at once beside it, the loser stopped.
  const race = async (
    pending: Flight<Kept>,
    target: string,
    init: RequestInit,
    fetch: FetchAdapter,
  ): Promise<Response> => {
    const own = new AbortController();
    init.signal?.addEventListener("abort", () => own.abort(init.signal?.reason));
    const mine = fetch(target, { ...init, signal: own.signal });
    const theirs = pending.answer.then(
      (kept) => kept?.response ?? Promise.reject(new Error("no prefetched answer")),
    );
    try {
      const [response, adopted] = await Promise.any([
        mine.then((response) => [response, false] as const),
        theirs.then((response) => [response, true] as const),
      ]);
      if (adopted) own.abort();
      else pending.stop();
      return response;
    } catch {
      return mine;
    }
  };

  const ownedLink = (el: Element | null): HTMLAnchorElement | undefined => {
    if (!(el instanceof HTMLAnchorElement)) return undefined;
    const url = host.pages.link(el);
    return url &&
      inPlace(el.getAttribute("target")) &&
      !el.closest(SKIP) &&
      host.owned(new URL(url), el.getAttribute(ATTR_LAYER) ? undefined : el)
      ? el
      : undefined;
  };

  const mayPrefetch = (): boolean => {
    const net = (navigator as Net).connection;
    return (
      cfg().prefetch !== "off" &&
      !doc.hidden &&
      !net?.saveData &&
      !(net?.effectiveType ?? "").includes("2g")
    );
  };

  const prefetchIntent = (link: HTMLAnchorElement): void => {
    if (mayPrefetch()) void queueWish(linkId(link), true, link);
  };

  const sendsFull = (event: Event, link: HTMLAnchorElement): boolean => {
    const mode = link.closest(`[${PRESS}]`)?.getAttribute(PRESS) ?? cfg().press;
    return (
      event.type === "pointerdown" &&
      (mode === "all" ||
        (mode !== "off" && (event as PointerEvent).pointerType === "mouse")) &&
      isPlainActivation(event, link) &&
      !host.plain(urlIn(linkId(link))) &&
      mayPrefetch()
    );
  };

  // A hover or a focus waits out the delay before it wishes, a press or a touch at once.
  // The pointer position tells a real hover from a link scrolled under a resting cursor.
  const onPointer = (event: Event): void => {
    const target =
      event.target instanceof Element ? event.target.closest("a[href]") : null;
    // A press or a touch wishes at once, a hover or a focus after the delay.
    const urgent = event.type === "pointerdown" || event.type === "touchstart";
    const { clientX, clientY, pointerType } = event as PointerEvent;
    const moved = clientX !== x || clientY !== y;
    if (event.type === "pointerover") {
      x = clientX;
      y = clientY;
    }
    if (!urgent && target === aimed) return;
    const link = ownedLink(target);
    if (urgent) {
      if (event.type === "touchstart" || pointerType === "touch")
        touched = link && linkId(link);
      if (link && sendsFull(event, link)) startPress(link);
      else if (link) prefetchIntent(link);
      return;
    }
    clearTimeout(timer);
    aimed = moved ? link : undefined;
    if (aimed)
      timer = setTimeout(prefetchIntent, 1000 * (cfg().prefetch_delay ?? 0.065), aimed);
  };

  // A cancelled touch stops what it started, unless the viewport also wants that page.
  const onCancel = (): void => {
    releasePress();
    const url = touched ?? "";
    const wish = wishes.get(url);
    touched = undefined;
    if (!wish || wish.stop) return;
    if (wish.controller) wish.controller.abort();
    else {
      wishes.delete(url);
      wish.settle();
    }
  };

  const onLeave = (event: Event): void => {
    if (aimed?.contains((event as MouseEvent).relatedTarget as Node | null)) return;
    clearTimeout(timer);
    dropWish(aimed, true);
    aimed = undefined;
  };

  const watchViewport = (root: ParentNode): void => {
    const all = cfg().prefetch === "viewport";
    if (cfg().prefetch === "off") return;
    for (const el of matching(root, all ? "a[href]" : VIEWPORT)) {
      if (seen.has(el)) continue;
      seen.add(el);
      const mode =
        el.closest(`[${MODE}]`)?.getAttribute(MODE) ??
        (el.getAttribute(ATTR_LAYER) ? "" : cfg().prefetch);
      const link = mode === "viewport" && ownedLink(el);
      if (!link) continue;
      const stop = observer.observe(
        el,
        (visible) => {
          if (tried.has(linkId(link))) stop();
          else if (!visible) dropWish(el);
          else if (mayPrefetch()) void queueWish(linkId(link), false, el, stop);
        },
        "",
      );
    }
  };

  for (const type of ["pointerover", "focusin", "pointerdown", "touchstart"])
    doc.addEventListener(type, onPointer, { ...listening, passive: true });
  for (const type of ["pointerout", "focusout"])
    doc.addEventListener(type, onLeave, listening);
  doc.addEventListener("pointercancel", onCancel, listening);
  for (const type of ["dragstart", "contextmenu", "router:start"])
    doc.addEventListener(type, () => releasePress(), listening);
  doc.addEventListener(
    "pointerup",
    (event) => {
      const { clientX, clientY } = event;
      if (!pressed?.link.contains(doc.elementFromPoint(clientX, clientY)))
        releasePress();
    },
    listening,
  );
  host.hook("applied", ORDER_VIEWPORT, ({ nodes }) => nodes?.forEach(watchViewport));
  addEventListener(
    "pageshow",
    (event) => {
      if (event.persisted) clear();
    },
    listening,
  );
  watchViewport(doc);

  // A layer takes the answer held for its link, or fetches as it would without one.
  host.serve("take", (href, zone) => {
    const url = requestId(href, zone);
    const found = takeAnswer(url, claimPress(url));
    return (
      found &&
      (async (target, init, fetch) => {
        const { signal } = init;
        const { flight, pending, response } = found;
        const stop = (): void => {
          flight?.stop();
          pending?.stop();
        };
        if (signal?.aborted) {
          stop();
          cancelBody(found);
          signal.throwIfAborted();
        }
        if (response) {
          stop();
          return response;
        }
        signal?.addEventListener("abort", stop);
        if (pending) return race(pending, target, init, fetch);
        const answer = flight && (await flight.answer);
        if (signal?.aborted) cancelBody({ response: answer });
        signal?.throwIfAborted();
        return answer ?? fetch(target, init);
      })
    );
  });

  return {
    take: (href) => {
      const url = bare(href);
      return takeAnswer(url, claimPress(url));
    },
    prefetch: (href) => queueWish(bare(href), true),
    drop: (stay = false) => {
      releasePress(false);
      clearTimeout(timer);
      aimed = undefined;
      forget(true);
      for (const wish of wishes.values()) wish.controller?.abort();
      clear();
      if (stay) sendWishes();
    },
  };
}
