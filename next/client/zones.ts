// The zone re-GETs, one batched GET per owning page. A refresh notes when a name went
// stale, and a zone is owed a GET while the answer it shows was asked for earlier. Zones
// polled at the same interval share one timer chain, and a hidden tab asks for nothing.
// It ships in next.zones.min.js, fetched for a refresh, a stream or a poll zone.

import type { Claims } from "./claims";
import {
  ATTR_POLL,
  ATTR_ZONE,
  LESS_SUFFIX,
  MAX_DURATION_MS,
  MORE_SUFFIX,
  NEVER,
  listed,
  nameOf,
  pollInterval,
  unanswered,
  zonesIn,
} from "./protocol";
import type { Diagnostics, Moment } from "./protocol";
import type { VisibilityAdapter } from "./sse";
import type { Clock, Outcome } from "./wire";

const PAGER = new RegExp(`(${MORE_SUFFIX}|${LESS_SUFFIX})$`);
// The names kept for zones the page lacks, the oldest dropped past this many.
const LACKING = 100;

// The zones polled at one interval. lastFire is the reference point of a resume, and
// a null handle means the group is paused.
interface PollGroup {
  interval: number;
  handle: number | null;
  lastFire: number;
  elements: Set<Element>;
}

// What the refreshes of one name ask for, by the moments that order the requests and by
// the time on the clock.
interface Stale {
  // The moment of the last refresh, and the one the last GET left for with its time.
  told: Moment;
  asked: Moment;
  sent: number;
  // The earliest time of the next GET by the window its refreshes share, and by the pause
  // after so many failures in a row.
  due: number;
  after: number;
  failures: number;
  // Reported as waiting for a zone the page lacks.
  waits: boolean;
}

/** The dependencies the triggers pass to the zones. */
export interface ZonesDeps {
  clock: Clock;
  visibility: VisibilityAdapter;
  document: Document;
  // The page a zone is on, the dialog of its layer or the body.
  pageOf: (el: Element) => Element;
  // One background GET of a page, several of its zones joined by commas, past the streams
  // that still fill them or not.
  fetch: (from: Element, zone: string, past: boolean) => Promise<Outcome> | undefined;
  claims: () => Pick<Claims, "taken" | "shows">;
  // The open overload window in ms, or the pause after so many failures when longer.
  backoff: (failures?: number) => number;
  // The clock of the runtime, whose state a chunk copy of protocol would not share.
  step: () => Moment;
  diagnostics: () => Diagnostics | undefined;
}

/** The zones handle the triggers drive. */
export interface Zones {
  // Arm one element, or move a polling one whose interval changed to its new group.
  // A no-op for an element without a valid interval or polling at the same one.
  start(el: Element): void;
  // Pause on a hidden tab, resume the due ticks and the owed zones on a visible one.
  wake(): void;
  /**
   * Mark comma-joined names stale and re-GET the ones on the page, once per page.
   *
   * The DOM is read in a microtask, after every op of the envelope that asked. A name is
   * owed until an answer asked for past the told moment lands. The calls inside within, a
   * number of ms, share one GET.
   */
  refresh(names: string, within: unknown, told: Moment): void;
  /** Look again at the owed zones, and at those of root, whose render may be an older one. */
  look(root?: ParentNode): void;
  /** Whether a zone still waits for the answer a refresh asked for. */
  owes(zone: Element): boolean;
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

/** The builder the zones chunk hands the runtime. */
export type ZonesFactory = (deps: ZonesDeps) => Zones;

function groupBy<K>(els: Element[], keyOf: (el: Element) => K): Map<K, Element[]> {
  const groups = new Map<K, Element[]>();
  for (const el of els) {
    const key = keyOf(el);
    const group = groups.get(key);
    if (group) group.push(el);
    else groups.set(key, [el]);
  }
  return groups;
}

/** Build the zone re-GETs over the given seams. */
export function createZones(deps: ZonesDeps): Zones {
  const { clock, visibility } = deps;
  // Poll groups by interval, so a re-scan starts no second timer.
  const groups = new Map<number, PollGroup>();
  // The group each polling element sits in, held weakly.
  let membership = new WeakMap<Element, PollGroup>();
  // Every name refreshed so far, the latest last. One that is paid stays, as its window
  // counts from its last GET and an older render of it may still come.
  const known = new Map<string, Stale>();
  // The names some zone on the page may be owed for, the only ones a landing looks at.
  const owed = new Map<string, Stale>();
  // The moment of the GET each zone waits to settle for. While it has shown nothing, no
  // other one goes ahead of its outcome, however early a listener of the page asks.
  const asking = new WeakMap<Element, Moment>();
  let looking = false;
  let timer = 0;

  const present = (): Element[] => zonesIn(deps.document);
  const shows = (el: Element): Moment => deps.claims().shows(el);
  const owes = (el: Element): boolean =>
    (known.get(nameOf(el))?.told ?? NEVER) > shows(el);

  function send(els: Element[], past: boolean, zones = present()): void {
    const moment = deps.step();
    // By page and not by address, as a layer may show the very address of another page.
    for (const [page, own] of groupBy(els, deps.pageOf)) {
      const names = new Set(own.map(nameOf));
      // A list goes with the links that page it, which name the rows it starts with.
      for (const el of zones)
        if (deps.pageOf(el) === page && names.has(nameOf(el).replace(PAGER, "")))
          names.add(nameOf(el));
      // A tick may yield to the very GET that is asked about, so it leaves the mark alone.
      if (past) for (const el of own) asking.set(el, moment);
      void deps.fetch(page, [...names].join(), past)?.then((outcome) => {
        // A refresh goes past a stream, whose end then says nothing about the newer GET.
        for (const el of own) if (asking.get(el) === moment) asking.delete(el);
        if (unanswered(outcome)) pause(outcome.zones);
        clock.setTimeout(look, 0);
      });
    }
  }

  // Hold the next GET of the zones a failed one still held back by one pause, so they go
  // together again. One another request took stays owed and goes once that one has ended.
  function pause(held: string[] = []): void {
    const failed = held.flatMap((name) => owed.get(name) ?? []);
    const failures = 1 + Math.max(0, ...failed.map((stale) => stale.failures));
    const after = clock.now() + deps.backoff(failures);
    for (const stale of failed) Object.assign(stale, { failures, after });
  }

  function look(): void {
    if (looking || !owed.size) return;
    looking = true;
    void Promise.resolve().then(flush);
  }

  function flush(): void {
    looking = false;
    clock.clearTimeout(timer);
    if (visibility.hidden()) return;
    const time = clock.now();
    const open = time + deps.backoff();
    const zones = present();
    const named = groupBy(zones, nameOf);
    const lacking = [...known.keys()].filter((name) => !named.has(name));
    for (const name of lacking.slice(0, -LACKING)) {
      known.delete(name);
      owed.delete(name);
    }
    const due: Element[] = [];
    let next = Infinity;
    for (const [name, stale] of owed) {
      const own = named.get(name);
      if (!own) {
        if (!stale.waits) deps.diagnostics()?.waits(name);
        stale.waits = true;
        continue;
      }
      const unpaid = own.filter(owes);
      if (!unpaid.length) {
        // Whichever answer paid, its server is back, so the next failure starts anew.
        stale.failures = stale.after = 0;
        owed.delete(name);
      }
      const free = unpaid.filter(
        (el) => !deps.claims().taken(el) && !((asking.get(el) ?? NEVER) > shows(el)),
      );
      if (!free.length) continue;
      const at = Math.max(open, stale.due, stale.after);
      if (at > time) next = Math.min(next, at);
      else {
        stale.asked = stale.told;
        stale.sent = time;
        due.push(...free);
      }
    }
    if (next < Infinity) timer = clock.setTimeout(look, next - time);
    send(due, true, zones);
  }

  function pollMs(el: Element): number | null {
    return pollInterval(el.getAttribute(ATTR_POLL));
  }

  // Chained setTimeout, not setInterval, so tests drive ticks one by one.
  function arm(group: PollGroup, ms: number): void {
    group.handle = clock.setTimeout(() => pollTick(group.interval), ms);
  }

  function disarm(group: PollGroup): void {
    if (group.handle !== null) clock.clearTimeout(group.handle);
    group.handle = null;
  }

  function joinPoll(el: Element, interval: number): void {
    let group = groups.get(interval);
    if (group === undefined) {
      group = { interval, handle: null, lastFire: clock.now(), elements: new Set() };
      if (!visibility.hidden()) arm(group, interval);
      groups.set(interval, group);
    }
    group.elements.add(el);
    membership.set(el, group);
  }

  // Take an element out of its group, clearing the timer of a group it leaves empty.
  function leave(el: Element, group: PollGroup): void {
    group.elements.delete(el);
    if (group.elements.size > 0) return;
    disarm(group);
    groups.delete(group.interval);
  }

  // Re-reads each element. One that left the document or lost either attribute is
  // dropped, one with a changed interval moves group, and a deleted group does nothing.
  function pollTick(interval: number): void {
    const group = groups.get(interval);
    if (group === undefined) return;
    if (visibility.hidden()) {
      // Covers a missed visibilitychange. The next visible change resumes the group.
      group.handle = null;
      return;
    }
    const due: Element[] = [];
    for (const el of Array.from(group.elements)) {
      const ms = pollMs(el);
      if (!el.isConnected || !el.hasAttribute(ATTR_ZONE) || ms === null) {
        group.elements.delete(el);
        membership.delete(el);
        continue;
      }
      due.push(el);
      if (ms !== interval) {
        group.elements.delete(el);
        joinPoll(el, ms);
      }
    }
    send(due, false);
    group.lastFire = clock.now();
    if (group.elements.size > 0) arm(group, interval);
    else groups.delete(interval);
  }

  const exposed = {
    start(el) {
      if (el.getAttribute(ATTR_ZONE) === null) return;
      const ms = pollMs(el);
      if (ms === null) return;
      const current = membership.get(el);
      if (current?.interval === ms) return;
      if (current !== undefined) leave(el, current);
      joinPoll(el, ms);
    },
    // When hidden, clears every timer. When visible, runs each group whose interval
    // has elapsed since lastFire and schedules the others for the remaining time.
    wake() {
      look();
      for (const [interval, group] of Array.from(groups)) {
        disarm(group);
        if (visibility.hidden()) continue;
        const elapsed = clock.now() - group.lastFire;
        if (elapsed >= interval) pollTick(interval);
        else arm(group, interval - elapsed);
      }
    },
    refresh(names, within, told) {
      // The wire is not trusted, and a timer past its ceiling would fire at once.
      const span =
        typeof within === "number" && within > 0
          ? Math.min(within, MAX_DURATION_MS)
          : 0;
      for (const name of listed(names)) {
        const stale = known.get(name) ?? {
          told,
          asked: told,
          sent: -Infinity,
          due: 0,
          after: 0,
          failures: 0,
          waits: false,
        };
        // The end of the window the last GET opened. One still ahead of it goes sooner.
        const due = span && stale.sent + span;
        stale.due = stale.told > stale.asked ? Math.min(stale.due, due) : due;
        stale.told = told;
        known.delete(name);
        known.set(name, stale);
        owed.set(name, stale);
      }
      look();
    },
    look(root) {
      if (root && known.size)
        for (const el of zonesIn(root)) {
          const stale = known.get(nameOf(el));
          if (stale && owes(el)) owed.set(nameOf(el), stale);
        }
      look();
    },
    owes,
  } satisfies Omit<Zones, "_reset"> as Zones;

  TEST: {
    exposed._reset = () => {
      groups.forEach(disarm);
      groups.clear();
      known.clear();
      owed.clear();
      clock.clearTimeout(timer);
      membership = new WeakMap();
    };
  }

  return exposed;
}
