// Who takes the page away. Every action of the visitor takes a turn, and the latest one
// that moved the page leads it. A load the page owes on its own account waits for them.

import { ATTR_NAVIGATING, REQUEST_TIMEOUT_MS } from "./protocol";
import { defaultClock } from "./adapters";
import type { Clock, Navigate } from "./wire";

const LEFT = "next:left";
const MAX_HOPS = 2;
// The attempt of the backoff a first later load takes, half a minute to a minute, and the
// longest pause, as a stale cache may serve the old page for hours.
const LATER_ATTEMPT = 7;
const LATER_CAP_MS = 30 * 60 * 1000;

/**
 * The minimal session store the loop guard needs.
 *
 * Injected so the guard survives environments where sessionStorage throws
 * (private mode, disabled storage) and the harness can drive the store.
 */
export interface SessionStore {
  get(key: string): string | null;
  set(key: string, value: string): void;
}

/** One action of the visitor, open until its answer is in. */
export interface Act {
  /** Whether its answer asked to leave the page. */
  left?: boolean;
  /** Whether its answer ended the session, so its leave waits for no other action. */
  over?: boolean;
  /** Whether no later action has moved the page. */
  leads: () => boolean;
  /**
   * Whether the page is on its way for it, the leave waiting or its load begun, or is back
   * from there out of the browser cache.
   */
  going: () => boolean;
  /** Take the page as moved in place, dropping older leaves and the load owed. */
  land(): void;
  /**
   * Leave for href, the page itself without one, after the later actions open now.
   *
   * False where a later action leads the page already.
   */
  leave(href?: string): boolean;
  /**
   * Load what the server answered in place of the action, once per cause as in once.
   *
   * It yields to what may have caused it, the actions open and the leave of a session
   * that ended, and to what came later, an action that moved the page or a native leave.
   * False where the page is known to stay, for a later action or by the loop guard.
   */
  refuse: (...load: Load) => boolean;
  /** Close it, the page loading again if its answer ended the session and lost. */
  end(): void;
}

/** The one place the runtime leaves the page from. */
export interface Leaves {
  act(): Act;
  /** Leave for a new action, over as it leaves. */
  leave(href?: string): void;
  /** Whether a document may still be on its way, as nothing reports a download. */
  leaving(): boolean;
  /**
   * Load a document on the page's own account, once per cause, false while it waits.
   *
   * looped is called in place of a load that would loop. An empty cause never loops, and
   * the last of several with an address leads, as a stream moves its screen at will.
   */
  once(...load: Load): boolean;
  /** Whether the loop guard keeps the page where a load for this cause comes due. */
  keeps(cause: string): boolean;
  /**
   * Load the page again after a pause that grows with each such load in a row, past the
   * guard, and only where that takes nothing from the visitor.
   *
   * One timer serves the page and goes on until the page is gone, so nothing drops it.
   * True where this call started it.
   */
  later: () => boolean;
  /** Take a cause as over, so the page may load for it again. */
  heal(cause: string): void;
  /** Harness seam, absent from the shipped bundles: forget every leave that waits. */
  _reset(): void;
}

type Load = [
  cause: string,
  href?: string | undefined,
  looped?: (() => void) | undefined,
];

// One load, and whether it is over a session that ended. Such a load stays owed whatever
// moves the page, as what is on screen was served in the session.
type Debt = [...Load, over?: boolean | undefined];

export interface LeavesDeps {
  navigate: Navigate;
  reload: () => void;
  session: SessionStore;
  /** The deadline of a request in ms, zero for none. */
  timeout: () => number;
  /** The jittered pause in ms ahead of an attempt, no longer than cap. */
  backoff: (attempt: number, cap: number) => number;
  /** Whether a field holds what a load would lose. */
  unsaved: () => boolean;
  clock?: Clock;
}

/**
 * Build the owner, its loop guard read once as the page boots.
 *
 * A load the page owed hands its cause and the length of the chain of loads to the next
 * page, where the same cause again or a chain of MAX_HOPS stays put.
 */
export function createLeaves({
  navigate,
  reload,
  session,
  timeout,
  backoff,
  unsaved,
  clock = defaultClock(),
}: LeavesDeps): Leaves {
  const [chain, loads, ...causes] = session.get(LEFT)?.split("\n") ?? [];
  const hops = Number(chain) | 0;
  const landed = new Set(causes);
  const fired = new Set<string>();
  const open = new Set<number>();
  let next = 0;
  let last = 0;
  let won = 0;
  // When the load of the last turn that won began, on its way for good once the browser
  // cache brought back the page it left, which a later native leave took over.
  let went = -Infinity;
  // When the leave under way began, a native one included, by a clock no one sets back.
  let began = -Infinity;
  // When the last leave an ended session caused began.
  let ended = -Infinity;
  // When the last leave the browser made by itself began.
  let native = -Infinity;
  // Whether the leave under way is one of a stream, which its next one takes over.
  let streamed = false;
  // Wakes a debt that waits for nothing but the time the leave under way is given.
  let timer = 0;
  // The leave of an action, waiting for the open turns between its own and until.
  let held: [turn: number, until: number, due: Debt] | undefined;
  let refused: [turn: number, since: number, due: Debt] | undefined;
  let owed: Debt | undefined;
  // When the page began, or its last later load that led nowhere.
  let born = clock.now();
  // The later loads in a row that led here or nowhere, and the timer of the next.
  let count = Number(loads) | 0;
  let pause = 0;

  // A page that asked for no later load is over with those before it, so it hands on none.
  const write = (state = [next, pause && count, ...fired].join("\n")): boolean => {
    session.set(LEFT, state);
    return session.get(LEFT) === state;
  };
  write("");
  // A store that takes no cause could stop no loop, so nothing leaves over it. It may fill
  // up at any time, so it is tried as the answer is asked for.
  const keeps = (cause: string): boolean => {
    const fits = write([next, pause && count, ...fired, cause].join("\n"));
    write();
    return !fits || hops >= MAX_HOPS || landed.has(cause);
  };

  // Note the start of a leave, a native one included.
  const start = (): void => {
    began = clock.now();
    streamed = false;
  };

  // The rest of the time of a request that a leave begun at since is given, as no event
  // tells a download from a slow page.
  const rest = (since: number): number =>
    since + (timeout() || REQUEST_TIMEOUT_MS) - clock.now();

  const load = (...[cause, href, looped, over]: Debt): void => {
    if (cause) {
      const stays = keeps(cause);
      fired.add(cause);
      if (!stays) {
        next = hops + 1;
        count = 0;
      }
      if (!write() || stays) return looped?.();
    }
    start();
    if (over) ended = began;
    // The browser reports this load as it starts, just as it does a native one.
    const seen = native;
    if (href === undefined) reload();
    else navigate(href);
    native = seen;
  };

  // The page shows it is on its way while the leave of an action waits.
  const hold = (leave?: typeof held): void => {
    document.documentElement.toggleAttribute(ATTR_NAVIGATING, !!leave);
    held = leave;
  };

  // Carry out what no longer waits, one leave at a time, as each may open an action.
  const settle = (): void => {
    clock.clearTimeout(timer);
    if (held) {
      const [turn, until, due] = held;
      // Held again for its mark, which a visit that ended took off with its own.
      if ([...open].some((other) => other > turn && other <= until)) return hold(held);
      hold();
      won = turn;
      load(...due);
      went = began;
    }
    if (refused && refused[0] < won) refused = undefined;
    const due = refused?.[2] ?? owed;
    if (!due || open.size > 0) return;
    let since = began;
    if (refused) since = native > refused[1] ? Math.max(native, ended) : ended;
    // Every refusal names a cause and a reload no address, so this is a visit of a stream.
    const screen = !due[0] && due[1] !== undefined;
    const wait = screen && streamed ? 0 : rest(since);
    if (wait > 0) {
      timer = clock.setTimeout(settle, wait);
      return;
    }
    if (refused) refused = undefined;
    else owed = undefined;
    load(...due);
    streamed = screen;
    settle();
  };

  const later = (): boolean => {
    if (pause) return false;
    const now = clock.now();
    // A page that lived as long as the longest pause is over with the loads before it.
    if (now - born >= LATER_CAP_MS) count = 0;
    pause = clock.setTimeout(
      () => {
        // Nothing tells how long a leave takes, so one that began in the pause has another.
        if (!(open.size || began >= now || unsaved())) {
          // The chain goes on as it was, so the next page leaves at once no more often.
          next = hops;
          count += 1;
          if (write()) load("");
          born = began;
        }
        pause = 0;
        later();
      },
      backoff(LATER_ATTEMPT + count, LATER_CAP_MS),
    );
    // The visitor may leave ahead of the timer, and the next page counts on.
    write();
    return true;
  };

  // The turn no older action leaves over, of the last move or of the leave that waits.
  const lead = (): number => Math.max(won, held?.[0] ?? 0);

  const act = (): Act => {
    const turn = ++last;
    const since = clock.now();
    open.add(turn);
    const own: Act = {
      leads: () => turn >= won,
      going: () =>
        !!own.left && (held?.[0] === turn || (won === turn && rest(went) > 0)),
      land() {
        won = Math.max(won, turn);
        if (held && held[0] < won) hold();
        if (!owed?.[3]) owed = undefined;
      },
      leave(href) {
        own.left = true;
        if (turn < lead()) return false;
        hold([turn, own.over ? turn : last, ["", href, undefined, own.over]]);
        settle();
        return true;
      },
      refuse(...due) {
        own.left = true;
        if (turn < Math.max(won, refused?.[0] ?? 0)) return false;
        refused = [turn, since, due];
        settle();
        return !keeps(due[0]);
      },
      end() {
        open.delete(turn);
        if (own.over && turn < lead()) owed = ["", undefined, undefined, true];
        settle();
      },
    };
    return own;
  };

  // Absent in a browser older than the Navigation API, which sees no native leave.
  (window as Partial<Window>).navigation?.addEventListener(
    "navigate",
    ({ destination, downloadRequest }) => {
      if (
        !destination.sameDocument &&
        downloadRequest === null &&
        destination.url.startsWith("http")
      ) {
        start();
        native = began;
      }
    },
  );
  addEventListener("pageshow", ({ persisted }) => {
    if (!persisted) return;
    clock.clearTimeout(timer);
    went = native > went ? -Infinity : Infinity;
    began = ended = native = -Infinity;
    if (held ?? refused ?? owed) reload();
  });

  const exposed = {
    act,
    leave(href) {
      const own = act();
      own.leave(href);
      own.end();
    },
    leaving: () => rest(began) > 0,
    keeps,
    once(...load) {
      if (!owed?.[3]) owed = load;
      settle();
      return !owed;
    },
    later,
    heal(cause) {
      landed.delete(cause);
      if (fired.delete(cause)) write();
    },
  } satisfies Omit<Leaves, "_reset"> as Leaves;

  TEST: exposed._reset = () => {
    clock.clearTimeout(timer);
    clock.clearTimeout(pause);
    held = refused = owed = undefined;
    began = ended = native = -Infinity;
    open.clear();
  };

  return exposed;
}
