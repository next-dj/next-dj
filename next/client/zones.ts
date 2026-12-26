// The zone re-GETs, one batched GET per owning page. A refresh marks names stale, and a
// name whose zone is not on the page waits for it. Zones polled at the same interval
// share one timer chain, and a hidden tab keeps no timers. It ships in
// next.zones.min.js, which the runtime fetches for a refresh, a stream or a poll zone.

import { ATTR_POLL, ATTR_ZONE, matching, pollInterval } from "./protocol";
import type { Diagnostics } from "./protocol";
import type { VisibilityAdapter } from "./sse";
import type { Clock } from "./wire";

// The zones polled at one interval. lastFire is the reference point of a resume, and
// a null handle means the group is paused.
interface PollGroup {
  interval: number;
  handle: number | null;
  lastFire: number;
  elements: Set<Element>;
}

/** The dependencies the triggers pass to the zones. */
export interface ZonesDeps {
  clock: Clock;
  visibility: VisibilityAdapter;
  document: Document;
  // The page a zone is on, the dialog of its layer or the body.
  pageOf: (el: Element) => Element;
  // One GET of the page an element is on, several of its zones joined by commas. A poll
  // tick is background work.
  fetch: (from: Element, zone: string, background: boolean) => unknown;
  diagnostics: () => Diagnostics | undefined;
}

/** The zones handle the triggers drive. */
export interface Zones {
  // Arm one element, or move a polling one whose interval changed to its new group.
  // A no-op for an element without a valid interval or polling at the same one.
  start(el: Element): void;
  // Pause on a hidden tab, resume the due ticks on a visible one.
  wake(): void;
  /**
   * Mark comma-joined names stale and re-GET the ones on the page, once per page.
   *
   * The DOM is read in a microtask, after every op of the envelope that asked. A name
   * with no zone waits, and a call without names looks for the waiting ones again.
   */
  refresh(names?: string): Promise<void>;
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

/** The builder the zones chunk hands the runtime. */
export type ZonesFactory = (deps: ZonesDeps) => Zones;

const nameOf = (el: Element): string => String(el.getAttribute(ATTR_ZONE));

/** Build the zone re-GETs over the given seams. */
export function createZones(deps: ZonesDeps): Zones {
  const { clock, visibility } = deps;
  // Poll groups by interval, so a re-scan starts no second timer.
  const groups = new Map<number, PollGroup>();
  // The group each polling element sits in, held weakly.
  let membership = new WeakMap<Element, PollGroup>();
  // The names a refresh still owes, true once reported as waiting for their zone.
  const stale = new Map<string, boolean>();
  let flushing: Promise<void> | undefined;

  function send(els: Element[], background: boolean): Promise<unknown> {
    // By page and not by address, as a layer may show the very address of another page.
    const pages = new Map<Element, Set<string>>();
    for (const el of els) {
      const page = deps.pageOf(el);
      pages.set(page, (pages.get(page) ?? new Set()).add(nameOf(el)));
    }
    return Promise.all(
      [...pages].map(([page, names]) =>
        deps.fetch(page, [...names].join(), background),
      ),
    );
  }

  async function flush(): Promise<void> {
    await Promise.resolve();
    flushing = undefined;
    const due = matching(deps.document, `[${ATTR_ZONE}]`).filter((el) =>
      stale.has(nameOf(el)),
    );
    for (const el of due) stale.delete(nameOf(el));
    for (const [name, told] of stale) {
      if (!told) deps.diagnostics()?.waits(name);
      stale.set(name, true);
    }
    await send(due, false);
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
    void send(due, true);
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
      for (const [interval, group] of Array.from(groups)) {
        disarm(group);
        if (visibility.hidden()) continue;
        const elapsed = clock.now() - group.lastFire;
        if (elapsed >= interval) pollTick(interval);
        else arm(group, interval - elapsed);
      }
    },
    refresh(names = "") {
      for (const raw of names.split(",")) {
        const name = raw.trim();
        if (name) stale.set(name, stale.get(name) ?? false);
      }
      return stale.size > 0 ? (flushing ??= flush()) : Promise.resolve();
    },
  } satisfies Omit<Zones, "_reset"> as Zones;

  TEST: {
    exposed._reset = () => {
      groups.forEach(disarm);
      groups.clear();
      stale.clear();
      membership = new WeakMap();
    };
  }

  return exposed;
}
