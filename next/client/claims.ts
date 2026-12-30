// The order of the requests and answers that write one zone. A GET claims its zones, every
// answer tells here what it put on the page, and a page remembers for each of its zones
// when the answer it shows was asked for, which is what a refresh is measured against.

import type { ApplyOptions } from "./apply";
import type { LayerStack } from "./layers";
import {
  ATTR_KEEP,
  ATTR_ZONE,
  NEVER,
  markBusy,
  nameOf,
  pageOf,
  screenKey,
  stamp,
  stamped,
  zonesIn,
} from "./protocol";
import type { Moment } from "./protocol";
import type { WireRequest } from "./wire";

const ZONE = `[${ATTR_ZONE}]`;
const KEPT = `[${ATTR_KEEP}]`;

// The key of a GET whose first envelope is on the page, its stream still filling it.
const streaming = (key: string): string => `~${key}`;
const both = (key: string): string[] => [key, streaming(key)];

/**
 * What a request asks to hold, its zones with the page each one is on.
 *
 * Background work yields to whatever holds a zone, and the batch of a visitor, which has a
 * turn, goes ahead of the one a sentinel sent.
 */
export interface Wanted extends Pick<
  WireRequest,
  "queue" | "boundaries" | "background" | "past" | "turn"
> {
  // False for a mutation, which joins no queue and which nothing ends.
  queued: boolean;
  zones: string[];
  // Whether it holds them against other requests. A mutation does not, and neither does an
  // inline validation, which only names the zone its answer may bring.
  claims: boolean;
  pageFor: (zone: string) => Element | undefined;
  // Its rows go to those on screen, so it needs the list as it is, its link included.
  adds: boolean;
}

/** What one request holds until it ends. */
export interface Claim extends Pick<Wanted, "adds"> {
  background: boolean;
  // The moment it left, the first one while it waits.
  at: Moment;
  signal: AbortSignal | undefined;
  // The elements it fills, and its boundaries with the pages of its zones, by which a sweep
  // tells that they are gone.
  targets: Element[];
  places: Element[];
  /** Give up one zone, or the whole request when none is named. */
  lose(zone?: string): void;
  /** Whether it still holds a zone, and when none is named anything at all. */
  holds(zone?: string): boolean;
  /** The zones nothing has taken from it. */
  zones(): string[];
  /** Its first envelope is on the page, and a stream goes on to fill the boundaries. */
  show(): void;
  /**
   * It was answered, which pays for its zones even where the answer changed none.
   *
   * Once, as a reply may take a zone back while the rest of the answer still streams.
   */
  pay(): void;
  free(fault?: string | null): void;
}

/** The place of an answer among the others, read as it lands. */
export interface Asked {
  // A GET, of zones or of the page on screen, the reply of an action, an inline validation,
  // which has no place in the order, or a page in place of the last one.
  kind: "get" | "act" | "check" | "page";
  // The moment its request left.
  at: Moment;
  // The request itself, of an answer the wire classified.
  claim?: Claim;
  // What a stream fills a boundary with, behind the page of the same answer.
  fill?: boolean;
}

export type Landed = NonNullable<ApplyOptions["landed"]>;

export interface Claims {
  /** Claim what a request wants, undefined where it yields to one in flight. */
  open(wanted: Wanted): Claim | undefined;
  /**
   * Abort the in-flight request on a named queue without starting a new one, so a form
   * submit can cancel its own inline validation and a late reply to it is dropped.
   */
  abort(queue: string | Element): void;
  /**
   * Abort every queued request whose targets have all left the document, or root with it.
   *
   * A navigation that replaced a zone or a closed layer frees the server slot the answer
   * holds. For a layer the page of a zone counts, as a patch may have replaced the zone
   * of another one. A mutation queues nowhere and goes on.
   */
  sweep(root?: Element): void;
  /**
   * Order what an answer wrote against the other requests of the same zones.
   *
   * The reply of an action ends background GETs alone, a background GET the older ones of
   * its kind, and a GET of the visitor or a script every older one. A page in place of the
   * last one ends them all, as that one asked for them. A refresh told while an action ran
   * is owed again, as either may hold what the other lacks.
   */
  landed(asked: Asked): Landed;
  /** Whether a GET has yet to land on a zone. */
  taken(zone: Element): boolean;
  /** Take a zone from the GET yet to land on it, telling whether there was one. */
  evict(zone: Element): boolean;
  /**
   * When the answer a zone shows was asked for, the first moment for one of the document.
   *
   * It goes by the name on its page, as the markup a push brings has no order of its own.
   */
  shows(zone: Element): Moment;
  /** Harness seam, absent from the shipped bundles: end every request in flight. */
  _reset(): void;
}

export interface ClaimsDeps {
  layers: () => Pick<LayerStack, "resolveZone">;
  // Look again at the zones a refresh still owes, and at one that shows an older answer now.
  look: (zone?: Element) => void;
}

export function createClaims({ layers, look }: ClaimsDeps): Claims {
  // The newest request of each named queue and of each zone of each page on screen, a
  // stream under a key of its own. Only what is in flight stays.
  const flying = new Map<string | Element, Claim>();
  // Every request in flight that may be ended, so a sweep can stop the ones left orphaned.
  const running = new Set<Claim>();
  // By page and name, a closed layer taking its zones along.
  const pages = new WeakMap<Element, Map<string, Moment>>();

  const keyed = (zone: Element): string => screenKey(zone, nameOf(zone));

  // The zones an element is in, the closest one first.
  const around = (el: Element | null): Element[] => {
    const zone = el?.closest(ZONE);
    return zone ? [zone, ...around(zone.parentElement)] : [];
  };

  const shows = (zone: Element): Moment =>
    pages.get(pageOf(zone))?.get(nameOf(zone)) ?? NEVER;

  function show(from: Element, zone: string, at: Moment): void {
    const page = pageOf(from);
    pages.set(page, (pages.get(page) ?? new Map<string, Moment>()).set(zone, at));
  }

  function open(wanted: Wanted): Claim | undefined {
    const { queued, queue, claims, pageFor, boundaries = [] } = wanted;
    const { background, past, adds, turn } = wanted;
    let { zones } = wanted;
    const keyOf = (zone: string): string => screenKey(pageFor(zone), zone);
    const ahead = queue && flying.get(queue);
    if (background && ahead) return undefined;
    if (claims) {
      const free = zones.filter((zone) => {
        const older = flying.get(keyOf(zone));
        // A poll ahead of a stream would replace the components it still waits for.
        if (background)
          return !older && (past === true || !flying.has(streaming(keyOf(zone))));
        // Rows of the list on screen have no place in one a GET is about to replace.
        const holds = older && older !== ahead && !older.background;
        return !adds || !holds || (older.adds && turn);
      });
      if (zones.length && free.length < (adds ? zones.length : 1)) return undefined;
      zones = free;
    }
    if (ahead) ahead.lose();
    const entry = queued && (queue ?? zones[0]) ? new AbortController() : undefined;
    const release = markBusy(boundaries);
    const held = new Map<string, (fault?: string | null) => void>();
    let paid = false;
    const claim: Claim = {
      at: NEVER,
      background: !!background,
      adds,
      signal: entry?.signal,
      targets: [...boundaries],
      places: [...boundaries],
      lose(zone) {
        for (const name of zone && !adds ? [zone] : [...held.keys()]) {
          held.get(name)?.();
          held.delete(name);
          for (const key of both(keyOf(name)))
            if (flying.get(key) === claim) flying.delete(key);
        }
        if (held.size) return;
        entry?.abort();
        claim.free();
      },
      holds: (zone) =>
        (!zone || held.has(zone)) &&
        !entry?.signal.aborted &&
        // A queue an element names is its own, so its answer goes with it, as that of an
        // inline validation does with a form a patch replaced or a layer took away.
        !(queue instanceof Element && !queue.isConnected) &&
        !boundaries.some((el) => stamped(el) > claim.at),
      zones: () => [...held.keys()],
      show() {
        if (!claims) return;
        for (const zone of held.keys()) {
          flying.delete(keyOf(zone));
          flying.set(streaming(keyOf(zone)), claim);
        }
        look();
      },
      pay() {
        if (!claims || adds || paid) return;
        paid = true;
        for (const zone of held.keys()) {
          const page = pageFor(zone);
          if (page) show(page, zone, claim.at);
        }
      },
      free(fault) {
        release(fault);
        for (const settle of held.values()) settle(fault);
        running.delete(claim);
        for (const [key, one] of flying) if (one === claim) flying.delete(key);
        // What waited for the zones goes on.
        look();
      },
    };
    if (queue) flying.set(queue, claim);
    if (entry) running.add(claim);
    for (const zone of zones) {
      if (claims) {
        flying.get(keyOf(zone))?.lose(zone);
        // Rows land beside a stream, and a refresh lets it go on until its own answer.
        if (!adds && !background) flying.get(streaming(keyOf(zone)))?.lose(zone);
        flying.set(keyOf(zone), claim);
      }
      const page = pageFor(zone);
      const el = layers().resolveZone(zone, page, true);
      if (el) claim.targets.push(el);
      if (page) claim.places.push(page);
      held.set(zone, markBusy([el], background));
    }
    return claim;
  }

  const landed: Claims["landed"] =
    ({ kind, at, claim, fill }) =>
    (nodes, parts, invalid) => {
      const acts = kind === "act";
      const whole = nodes.filter((el) => el.isConnected);
      if (!fill) whole.forEach(stamp);
      // An invalid form changed nothing on the server, and no GET brings its errors back.
      if (kind === "check" || invalid) return;
      // Which requests of a zone an answer ends as it writes the zone. One the visitor asked
      // for goes on until its page shows, unless a newer one of theirs has landed.
      const turn = !!claim && !claim.background;
      const ends = ({ background, at: asked }: Claim, shown: boolean): boolean => {
        if (acts) return background;
        return kind === "page" || (asked < at && (background || shown || turn));
      };
      claim?.pay();
      for (const node of whole)
        for (const zone of zonesIn(node)) {
          // A morph passes over a kept node, so what is in it shows no newer answer.
          if (zone.closest(KEPT) !== node.closest(KEPT)) continue;
          const name = nameOf(zone);
          show(zone, name, at);
          both(keyed(zone)).forEach((key, shown) => {
            const other = flying.get(key);
            if (other && other !== claim && ends(other, !!shown)) other.lose(name);
          });
        }
      if (!acts) return;
      const places = [...parts, ...whole.map((node) => node.parentElement)];
      for (const zone of places.flatMap(around))
        if (shows(zone) > at) {
          show(zone, nameOf(zone), at);
          look(zone);
        }
    };

  const exposed = {
    open,
    landed,
    abort: (queue) => flying.get(queue)?.lose(),
    sweep(root) {
      for (const claim of running) {
        const held = root ? claim.places : claim.targets;
        if (held.length && held.every((el) => !el.isConnected || root?.contains(el)))
          claim.lose();
      }
    },
    taken: (zone) => flying.has(keyed(zone)),
    evict(zone) {
      const older = flying.get(keyed(zone));
      older?.lose(nameOf(zone));
      return !!older;
    },
    shows,
  } satisfies Omit<Claims, "_reset"> as Claims;

  TEST: exposed._reset = () => {
    for (const claim of running) claim.lose();
  };

  return exposed;
}
