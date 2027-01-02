// Which answer may write what. Every zone and boundary element carries one mark, the last
// answer it shows, and every request in flight is one ticket. A ticket is judged against
// the marks as it lands, on the elements the page holds by then.

import type { Envelope } from "./apply";
import { sealed, zonesOver } from "./morph";
import type { Pages } from "./pages";
import { ATTR_BOUNDARY, ATTR_ZONE, NEVER, matching, nameOf, pageOf } from "./protocol";
import type { Moment } from "./protocol";
import { markBusy, rebase, step } from "./state";
import type { WireRequest } from "./wire";

const ZONE = `[${ATTR_ZONE}]`;

/**
 * What a request is, told once from its shape.
 *
 * A quiet GET is work nobody waits for, an ask is one the visitor or a script made, rows
 * join a list, a part fills boundaries, a check validates a form, an act mutates, and a
 * page takes the place of the one on screen.
 */
export type Kind = "quiet" | "ask" | "rows" | "part" | "check" | "act" | "page";

// The GETs of zones by what each yields to, any of a higher rank, and at rank one and below
// one of its own as well. Rows the visitor pressed for stand one above those of a sentinel,
// and a request that holds no zone against the others is below zero.
const RANK: Partial<Record<Kind, number>> = { quiet: 0, rows: 1, ask: 3 };
const rankOf = (kind: Kind): number => RANK[kind] ?? -1;

/** The last answer an element shows. */
interface Mark {
  // When it landed, and when the request it answers left, none where no request brought it.
  landed: Moment;
  asked: Moment | undefined;
  // A request of the visitor, or a quiet one, that left before its moment changes nothing
  // here, and neither does any made before the page that took the place of the last one.
  ask: Moment;
  quiet: Moment;
  page: Moment;
  // The reply of an action that last wrote it whole, when it landed and when the server
  // began to render it.
  reply?: [landed: Moment, rendered: number];
}

/** The place of one answer among the others, asked as it lands. */
export interface Place {
  /** Whether it takes the place of the page on screen, so nothing of that one goes on. */
  page: boolean;
  /** Whether the answer still has anything to say. */
  live: () => boolean;
  /** Read off its envelope what the judgement needs, ahead of the calls below. */
  read: (envelope: Pick<Envelope, "form" | "rendered">) => void;
  /** Whether it may write an element, by the zone it is in and the replies around it. */
  admits: (el: Element | null) => boolean;
  /** Told of each pair of a morph, false for an element inside that is newer. */
  pair: (old: Node | null, fresh: Node) => boolean;
  /** Mark what it wrote whole, and the zones around the parts it wrote. */
  landed: (nodes: readonly Element[], parts: readonly (Element | null)[]) => void;
}

/** An answer that holds no ticket, a page, a snapshot or the fills behind a page. */
export interface Standing {
  kind: Kind;
  // The moment its request left.
  at: Moment;
  // Asked again ahead of every write.
  live: () => boolean;
  // A stream filling the boundaries of a page already on screen, each of which its reader
  // judges by itself, so the age of the page and of the zone around it says nothing.
  fill?: boolean | undefined;
  // When the answer each zone of a snapshot shows was asked for, by its copy, none where no
  // request brought it.
  shows?: Map<Node, Moment | undefined> | undefined;
}

/** What a request asks to hold. */
export interface Wanted {
  kind: Kind;
  queue?: string | Element | undefined;
  zones: string[];
  pageFor: (zone: string) => Element | undefined;
  boundaries?: readonly Element[] | undefined;
  // The visitor pressed for these rows.
  turn?: WireRequest["turn"];
  // A refresh, which goes past a stream still filling the zone.
  past?: boolean | undefined;
}

/** One request in flight. */
export interface Ticket {
  // The moment it left, the first one while it waits.
  at: Moment;
  signal: AbortSignal | undefined;
  live(): boolean;
  /** The elements it fills. */
  targets(): Element[];
  /** The zones no other request has taken from it. */
  zones(): string[];
  place(live: () => boolean, fill?: boolean): Place;
  /** Its page is on screen and only the boundaries are still to come. */
  show(): void;
  end(fault?: string | null): void;
}

export interface Order {
  /** Take a ticket, none where the request yields to one in flight. */
  open(wanted: Wanted): Ticket | undefined;
  place(standing: Standing): Place;
  /** Abort what is in flight on a queue. */
  abort(queue: string | Element): void;
  /** Abort what fills nothing on the page any more, or nothing outside root. */
  sweep(root?: Element): void;
  /** Whether a GET is on its way that will write the zone, a quiet one or of a kind above. */
  taken(zone: Element, kind?: Kind): boolean;
  /** Close zones to whatever is in flight, naming those an answer was on its way for. */
  close(zones: readonly Element[]): Element[];
  /** Take a zone as asked for at a moment, as a refusal says all there is to say. */
  pay(zone: Element, at: Moment): void;
  /** When the answer a zone shows was asked for, none where no request brought it. */
  shows(zone: Element): Moment | undefined;
  /** When an answer last wrote a zone or a boundary. */
  written(el: Element): Moment;
  /** Harness seam, absent from the shipped bundles: end every request in flight. */
  _reset(): void;
}

export interface OrderDeps {
  pages: Pick<Pages, "zone">;
  // Look again at the zones a refresh still owes, one that shows an older answer among them.
  look: (zone?: Element) => void;
}

// One thing a request fills, a zone by its name and a boundary by its element.
interface Hold {
  el: Element | null;
  page: Element | undefined;
  release: (fault?: string | null) => void;
  gone: boolean;
}

interface Flight extends Ticket {
  kind: Kind;
  queue: string | Element | undefined;
  rank: number;
  // The moment it was made for the page on screen, ahead of any wait.
  made: Moment;
  shown: boolean;
  held: Map<string | Element, Hold>;
  /** Give up one zone, or the whole request when none is named. */
  lose(zone?: string): void;
}

export function createOrder({ pages, look }: OrderDeps): Order {
  // By the element, as a morph never hands the element of one zone to another.
  const marks = new WeakMap<Element, Mark>();
  const flights = new Set<Flight>();

  const markOf = (el: Element): Mark => {
    const mark = marks.get(el) ?? {
      landed: NEVER,
      asked: undefined,
      ask: NEVER,
      quiet: NEVER,
      page: NEVER,
    };
    marks.set(el, mark);
    return mark;
  };
  const written = (el: Element): Moment => marks.get(el)?.landed ?? NEVER;
  const shows = (zone: Element): Moment | undefined => marks.get(zone)?.asked;

  // The one comparison of a GET with what a zone shows. One that waits to leave is younger
  // than every answer, yet it was made for the page of its time.
  const late = (kind: Kind, made: Moment, at: Moment, zone: Element): boolean => {
    const mark = kind in RANK && marks.get(zone);
    if (!mark) return false;
    const closed = mark[kind === "quiet" ? "quiet" : "ask"];
    return made < mark.page || (at > NEVER && at < closed);
  };

  const holdOf = (
    { held }: Flight,
    name: string,
    page: Element = document.body,
  ): Hold | undefined => {
    const hold = held.get(name);
    return hold && (hold.page ?? document.body) === page ? hold : undefined;
  };

  // Those that hold a zone against the rest, or the streams still filling it.
  const holders = (name: string, page?: Element, shown = false): Flight[] =>
    [...flights].filter(
      (one) =>
        one.rank >= 0 && one.shown === shown && holdOf(one, name, page)?.gone === false,
    );
  const holdersOf = (zone: Element): Flight[] => holders(nameOf(zone), pageOf(zone));

  // A landing may leave a flight with nothing to write. The element it was bound to is
  // asked, so a node a swap lifts out and sets back keeps the answer on its way.
  function review(own?: Flight): void {
    for (const one of flights) {
      if (one === own || one.rank < 0) continue;
      for (const [name, { el, page, gone }] of [...one.held]) {
        if (gone || typeof name !== "string") continue;
        const zone = el?.isConnected ? el : pages.zone(name, page, true);
        if (!zone) continue;
        // The stream behind a page already on screen goes on until a newer answer shows.
        const over = one.shown
          ? (shows(zone) ?? NEVER) > one.at
          : late(one.kind, one.made, one.at, zone);
        if (over) one.lose(name);
      }
    }
  }

  function place(
    { kind, at: sent, live, fill, shows: kept }: Standing,
    own?: Flight,
  ): Place {
    const passed: Element[] = [];
    // A page once more behind the one on screen is of the visit that brought that one.
    const made = own?.made ?? step();
    const at = (): Moment => own?.at ?? sent;
    // Two replies that crossed on their way stand as the server rendered them. One sent
    // after the other landed is the younger, whatever the clocks of two servers say.
    let rendered = Infinity;
    // Whether it settles what a zone shows, as an invalid form and a check do not.
    let orders = kind !== "check";
    const outrun = (el: Element): boolean => {
      const reply = marks.get(el)?.reply;
      return !!reply && reply[0] > at() && reply[1] > rendered;
    };
    const admits: Place["admits"] = (el) => {
      if (fill) return true;
      for (let one = el; one; one = one.parentElement) if (outrun(one)) return false;
      const zone = el?.closest(ZONE);
      return (
        !zone ||
        !(
          late(kind, made, at(), zone) ||
          (own && holdOf(own, nameOf(zone), pageOf(zone))?.gone)
        )
      );
    };
    return {
      page: kind === "page",
      live,
      read({ form, rendered: time }) {
        // An invalid form changed nothing on the server, and no other answer has its errors.
        if (form?.valid === false) orders = false;
        else if (time && kind === "act") rendered = time;
      },
      admits,
      pair(old, fresh) {
        if (!(old instanceof Element)) return true;
        const holds = outrun(old) || (old.matches(ZONE) && !admits(old));
        if (holds || sealed(old)) passed.push(old);
        // One an action wrote a part of alone shows no answer a refresh could count on.
        if (holds) markOf(old).asked ??= NEVER;
        // The element on the page takes the moment of the copy it is brought up to.
        const copied = kept?.get(fresh);
        if (copied !== undefined) kept?.set(old, copied);
        return !holds;
      },
      landed(nodes, parts) {
        const moment = step();
        const whole = nodes.filter((el) => el.isConnected);
        if (rendered < Infinity)
          for (const el of whole) markOf(el).reply = [moment, rendered];
        // A morph passes over a sealed node and a newer zone, so what is in them shows no
        // newer answer, but where another op wrote it by its own name.
        const wrote = whole.flatMap((node) => {
          const over = passed.filter((one) => node.contains(one));
          return matching(node, `${ZONE},[${ATTR_BOUNDARY}]`).filter(
            (el) => !over.some((one) => one.contains(el)),
          );
        });
        passed.length = 0;
        for (const el of wrote) {
          rebase(el);
          const mark = markOf(el);
          if (!fill) mark.landed = moment;
          if (!orders) continue;
          mark.asked = kept ? (kept.get(el) ?? NEVER) : at();
          if (kind === "page") mark.page = moment;
          else if (kind === "act") mark.quiet = moment;
          else {
            if (kind !== "quiet") mark.ask = at();
            if (mark.quiet < at()) mark.quiet = at();
          }
        }
        // Rows stay over an older render of their list, as the address bar records them.
        if (kind === "rows")
          for (const zone of parts.flatMap((el) => zonesOver(el).slice(0, 1)))
            markOf(zone).quiet = at();
        if (orders && kind === "act") {
          const over = [
            ...parts,
            ...whole.map((el) => (el.matches(ZONE) ? el : el.parentElement)),
          ].map(zonesOver);
          // A quiet GET that left ahead of a part would erase it. The zones further out pass
          // over this one, which is newer than their answer.
          for (const [zone] of over) if (zone) markOf(zone).quiet = moment;
          // A part of a zone is as old as its act, so a refresh told meanwhile is still owed.
          const older = over.flat().filter((zone) => (shows(zone) ?? NEVER) > at());
          // All of them ahead of the look, which asks for the outer one alone.
          for (const zone of older) markOf(zone).asked = at();
          older.forEach((zone) => look(zone));
        }
        review(own);
      },
    };
  }

  function open(wanted: Wanted): Ticket | undefined {
    const { pageFor, boundaries = [], turn, past } = wanted;
    let { zones } = wanted;
    // The body or a step of a layer is a page, which the requests of the one on screen
    // go beside until it lands. Nothing in the background goes ahead of it.
    const kind = turn === "page" ? "page" : wanted.kind;
    const rank = rankOf(wanted.kind) + (kind === "rows" && turn ? 1 : 0);
    // An action joins no queue, so nothing on one ends its reply.
    const queue = kind === "act" ? undefined : wanted.queue;
    const ahead = [...flights].find((one) => queue && one.queue === queue);
    if (kind === "quiet" && ahead) return undefined;
    if (rank >= 0) {
      const free = zones.filter((zone) => {
        const yields = holders(zone, pageFor(zone)).some(
          (one) => one !== ahead && one.rank >= (rank < 2 ? rank : rank + 1),
        );
        // A poll ahead of a stream would replace the components it still waits for.
        const waits =
          kind === "quiet" && !past && holders(zone, pageFor(zone), true)[0];
        return !yields && !waits;
      });
      // Rows go with the link that names the next ones, or not at all.
      if (zones.length && free.length < (kind === "rows" ? zones.length : 1))
        return undefined;
      zones = free;
    }
    ahead?.lose();
    const entry =
      kind !== "act" && (queue ?? zones[0]) ? new AbortController() : undefined;
    const held = new Map<string | Element, Hold>();
    const fills = (
      key: string | Element,
      el: Element | null,
      page?: Element,
      quiet?: boolean,
    ): void =>
      void held.set(key, { el, page, release: markBusy([el], quiet), gone: false });
    const live = (): boolean =>
      !entry?.signal.aborted &&
      // A queue an element names is its own, so its answer goes with it, as that of an
      // inline validation does with a form a patch replaced or a layer took away.
      !(queue instanceof Element && !queue.isConnected) &&
      ![...held.keys()].some((key) => key instanceof Element && written(key) > own.at);
    const own: Flight = {
      kind,
      queue,
      rank,
      made: step(),
      at: NEVER,
      shown: false,
      held,
      signal: entry?.signal,
      live,
      targets: () =>
        [...held.values()].flatMap(({ el, gone }) => (gone ? [] : (el ?? []))),
      zones: () =>
        [...held].flatMap(([key, { gone }]) =>
          gone || key instanceof Element ? [] : key,
        ),
      // What fills a page later is no page of its own.
      place: (live, fill) =>
        place({ kind: fill ? wanted.kind : kind, at: NEVER, live, fill }, own),
      show() {
        own.shown = true;
        look();
      },
      lose(zone) {
        let left = false;
        for (const [key, hold] of held)
          if (!zone || kind === "rows" || key === zone) {
            hold.release();
            hold.gone = true;
          } else left ||= !hold.gone;
        if (left) return;
        entry?.abort();
        own.end();
      },
      end(fault) {
        for (const { release } of held.values()) release(fault);
        flights.delete(own);
        // What waited for the zones goes on.
        look();
      },
    };
    for (const el of boundaries) fills(el, el, el);
    for (const zone of zones) {
      const page = pageFor(zone);
      // Rows land beside a stream, and a refresh lets it go on until its own answer.
      if (rank >= 0 && kind !== "page")
        for (const one of [
          ...holders(zone, page),
          ...(kind === "ask" ? holders(zone, page, true) : []),
        ])
          if (one.kind !== "page") one.lose(zone);
      fills(zone, pages.zone(zone, page, true), page, kind === "quiet");
    }
    flights.add(own);
    return own;
  }

  const exposed = {
    open,
    place,
    abort(queue) {
      for (const one of flights) if (one.queue === queue) one.lose();
    },
    sweep(root) {
      for (const one of flights) {
        // For a layer the page of a zone counts, as a patch may have replaced the zone of
        // another one. An action has no signal and goes on.
        const places = [...one.held.values()].flatMap(
          ({ el, page }) => (root ? page : el) ?? [],
        );
        if (
          one.signal &&
          places[0] &&
          places.every((el) => !el.isConnected || root?.contains(el))
        )
          one.lose();
      }
    },
    taken: (zone, kind = "quiet") =>
      holdersOf(zone).some((one) => one.rank >= rankOf(kind)),
    close(zones) {
      const ended = zones.filter((zone) => holdersOf(zone).length);
      const moment = step();
      for (const zone of zones) markOf(zone).page = moment;
      review();
      return ended;
    },
    pay(zone, at) {
      if ((shows(zone) ?? NEVER) < at) markOf(zone).asked = at;
    },
    shows,
    written,
  } satisfies Omit<Order, "_reset"> as Order;

  TEST: exposed._reset = () => {
    for (const one of flights) one.lose();
  };

  return exposed;
}
