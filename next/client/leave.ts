// Who takes the page away. Every action of the visitor takes a turn, and the latest one
// that moved the page leads it. A load the page owes on its own account waits for them.

import { ATTR_NAVIGATING, REQUEST_TIMEOUT_MS } from "./protocol";
import type { Navigate } from "./wire";

const LEFT = "next:left";
const MAX_HOPS = 2;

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

/** One action of the visitor, a mutation or a visit, open until its answer is in. */
export interface Act {
  /** Whether its answer asked to leave the page. */
  left?: boolean;
  /** Whether its answer ended the session, so its leave waits for no other action. */
  over?: boolean;
  /** Whether no later action has moved the page. */
  leads(): boolean;
  /** Take the page as moved in place, dropping older leaves and the load owed. */
  land(): void;
  /** Leave for href, the page itself without one, after the later actions open now. */
  leave(href?: string): void;
  /**
   * Leave for the page the server sent the visitor to instead of running the action.
   *
   * It yields to what may have caused it, the actions open and the leave of a session
   * that ended, and to a later action that moved the page. looped is called as in once.
   */
  refuse(href: string, looped: () => void): void;
  /** Close it, the page loading again if it moved on in a session its answer ended. */
  end(): void;
}

/** The one place the runtime leaves the page from. */
export interface Leaves {
  act(): Act;
  /** Leave for a new action, over as it leaves. */
  leave(href?: string): void;
  /**
   * Load a document on the page's own account, once per cause, false while it waits.
   *
   * looped is called in place of a load that would loop. An empty cause never loops.
   */
  once(cause: string, href?: string, looped?: () => void): boolean;
  /** Take a cause as over, so the page may load for it again. */
  heal(cause: string): void;
  /** Harness seam, absent from the shipped bundles: forget every leave that waits. */
  _reset(): void;
}

// One load as once takes it, and whether it is over a session that ended. Such a load
// stays owed whatever moves the page, as what is on screen was served in the session.
type Debt = [...Parameters<Leaves["once"]>, over?: boolean | undefined];

export interface LeavesDeps {
  navigate: Navigate;
  reload: () => void;
  session: SessionStore;
  /** The deadline of a request in ms, zero for none. */
  timeout: () => number;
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
}: LeavesDeps): Leaves {
  const [chain, ...causes] = session.get(LEFT)?.split("\n") ?? [];
  const hops = Number(chain) | 0;
  const landed = new Set(causes);
  const fired = new Set<string>();
  const open = new Set<number>();
  let next = 0;
  let last = 0;
  let won = 0;
  // When the leave under way began, a native one included, by a clock no one sets back.
  let began = -Infinity;
  // When the last leave an ended session caused began.
  let ended = -Infinity;
  // Wakes a debt that waits for nothing but the time the leave under way is given.
  let timer: ReturnType<typeof setTimeout> | undefined;
  // The leave of an action, waiting for the open turns between its own and until.
  let held: [turn: number, until: number, due: Debt] | undefined;
  let refused: [turn: number, due: Debt] | undefined;
  let owed: Debt | undefined;

  const write = (): string => {
    const state = [next, ...fired].join("\n");
    session.set(LEFT, state);
    return state;
  };
  session.set(LEFT, "");

  const load = (...[cause, href, looped, over]: Debt): void => {
    if (cause) {
      fired.add(cause);
      const ends = hops >= MAX_HOPS || landed.has(cause);
      if (!ends) next = hops + 1;
      const state = write();
      // A store that keeps nothing could stop no loop, so nothing leaves over it.
      if (ends || session.get(LEFT) !== state) return looped?.();
    }
    began = performance.now();
    if (over) ended = began;
    if (href === undefined) reload();
    else navigate(href);
  };

  // The page shows it is on its way while the leave of an action waits.
  const hold = (leave?: typeof held): void => {
    document.documentElement.toggleAttribute(ATTR_NAVIGATING, !!leave);
    held = leave;
  };

  // Carry out what no longer waits, one leave at a time, as each may open an action.
  const settle = (): void => {
    clearTimeout(timer);
    if (held) {
      const [turn, until, due] = held;
      // Held again for its mark, which a visit that ended took off with its own.
      if ([...open].some((other) => other > turn && other <= until)) return hold(held);
      hold();
      won = turn;
      load(...due);
    }
    if (refused && refused[0] < won) refused = undefined;
    const due = refused?.[1] ?? owed;
    if (!due || open.size > 0) return;
    // No event tells a download from a slow page, so a leave has the time of a request.
    const since = refused ? ended : began;
    const rest = since + (timeout() || REQUEST_TIMEOUT_MS) - performance.now();
    if (rest > 0) {
      timer = setTimeout(settle, rest);
      return;
    }
    if (refused) refused = undefined;
    else owed = undefined;
    load(...due);
    settle();
  };

  const act = (): Act => {
    const turn = ++last;
    open.add(turn);
    const own: Act = {
      leads: () => turn >= won,
      land() {
        won = Math.max(won, turn);
        if (held && held[0] < won) hold();
        if (!owed?.[3]) owed = undefined;
      },
      leave(href) {
        own.left = true;
        if (turn < Math.max(won, held?.[0] ?? 0)) return;
        hold([turn, own.over ? turn : last, ["", href, undefined, own.over]]);
        settle();
      },
      refuse(href, looped) {
        own.left = true;
        if (turn < Math.max(won, refused?.[0] ?? 0)) return;
        refused = [turn, [href, href, looped]];
        settle();
      },
      end() {
        open.delete(turn);
        if (own.over && turn < won) owed = ["", undefined, undefined, true];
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
      )
        began = performance.now();
    },
  );
  addEventListener("pageshow", ({ persisted }) => {
    if (!persisted) return;
    clearTimeout(timer);
    began = ended = -Infinity;
    if (held ?? refused ?? owed) reload();
  });

  const exposed = {
    act,
    leave(href) {
      const own = act();
      own.leave(href);
      own.end();
    },
    once(...load) {
      if (!owed?.[3]) owed = load;
      settle();
      return !owed;
    },
    heal(cause) {
      landed.delete(cause);
      if (fired.delete(cause)) write();
    },
  } satisfies Omit<Leaves, "_reset"> as Leaves;

  TEST: exposed._reset = () => {
    clearTimeout(timer);
    held = refused = owed = undefined;
    began = ended = -Infinity;
    open.clear();
  };

  return exposed;
}
