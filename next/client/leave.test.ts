import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createLeaves } from "./leave";
import type { Act, Leaves, LeavesDeps, SessionStore } from "./leave";
import { ATTR_NAVIGATING, REQUEST_TIMEOUT_MS } from "./protocol";
import { fillingSession, leavesOf, memorySession } from "./test-doubles";

const LEFT = "next:left";
const RELOAD = "reload";

interface Destination {
  url?: string;
  sameDocument?: boolean;
  downloadRequest?: string | null;
}

const owners: Leaves[] = [];

beforeEach(() => {
  vi.useFakeTimers({
    toFake: ["Date", "performance", "setTimeout", "clearTimeout"],
  });
});

afterEach(() => {
  for (const owner of owners.splice(0)) owner._reset();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.documentElement.removeAttribute(ATTR_NAVIGATING);
});

const pass = (ms: number): void => void vi.advanceTimersByTime(ms);

const waiting = (): boolean => document.documentElement.hasAttribute(ATTR_NAVIGATING);

const MINUTE = 60 * 1000;
// The pause of a test, a minute times the attempt the guard counts.
const minutes = (attempt: number): number => (attempt - 6) * MINUTE;

// What a page hands on, the length of the chain, the count of its later loads and the
// causes of the others.
const handed = (hops: number, count: number, ...causes: string[]): string =>
  [hops, count, ...causes].join("\n");

// The page of one owner over a browser that reports each document load it starts.
function made({
  timeout = REQUEST_TIMEOUT_MS,
  api = true,
  left = "",
  session = memorySession(),
  unsaved = () => false,
}: Partial<Pick<LeavesDeps, "session" | "unsaved">> & {
  timeout?: number;
  api?: boolean;
  left?: string;
} = {}) {
  const loads: string[] = [];
  if (left) session.set(LEFT, left);
  const backoff = vi.fn(minutes);
  const navigation = new EventTarget();
  if (api) vi.stubGlobal("navigation", navigation);
  const seen = ({
    url = "https://x.test/report/",
    sameDocument = false,
    downloadRequest = null,
  }: Destination = {}): void =>
    void navigation.dispatchEvent(
      Object.assign(new Event("navigate"), {
        destination: { url, sameDocument },
        downloadRequest,
      }),
    );
  const load = (name: string): void => {
    loads.push(name);
    seen();
  };
  const owner = createLeaves({
    navigate: load,
    reload: () => load(RELOAD),
    session,
    timeout: () => timeout,
    backoff,
    unsaved,
  });
  owners.push(owner);
  const restored = (persisted: boolean): void =>
    void window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted }));
  return { ...owner, loads, seen, session, restored, backoff };
}

describe("the order of the actions", () => {
  it.each([
    ["the older answer comes first", [0, 1]],
    ["the newer answer comes first", [1, 0]],
  ])("lets the later action lead when %s", (_name, order) => {
    const page = made();
    const acts = [page.act(), page.act()];
    for (const at of order) {
      acts[at]!.leave(["/a/", "/b/"][at]);
      acts[at]!.end();
    }
    expect(page.loads).toEqual(["/b/"]);
    expect(waiting()).toBe(false);
  });

  it("waits only for the later actions open as the leave was asked for", () => {
    const page = made();
    const [older, newer] = [page.act(), page.act()];
    older.leave("/a/");
    older.end();
    expect([page.loads, waiting()]).toEqual([[], true]);
    const last = page.act();
    newer.end();
    expect([page.loads, waiting()]).toEqual([["/a/"], false]);
    last.end();
    expect(page.loads).toEqual(["/a/"]);
  });

  it("keeps the page marked as on its way over a visit that took its mark off", () => {
    const page = made();
    const [older, visit, newer] = [page.act(), page.act(), page.act()];
    older.leave("/a/");
    document.documentElement.removeAttribute(ATTR_NAVIGATING);
    visit.end();
    expect([page.loads, waiting()]).toEqual([[], true]);
    newer.end();
    expect([page.loads, waiting()]).toEqual([["/a/"], false]);
  });

  it("waits for no later action once its answer ended the session", () => {
    const page = made();
    const [out] = [page.act(), page.act()];
    out.over = true;
    out.leave("/login/");
    expect(page.loads).toEqual(["/login/"]);
  });

  it("loads the page again for a session that ended after a later action moved it", () => {
    const page = made();
    const [out, moved] = [page.act(), page.act()];
    moved.land();
    out.over = true;
    out.leave("/login/");
    out.end();
    expect(page.loads).toEqual([]);
    moved.end();
    expect(page.loads).toEqual([RELOAD]);
  });

  it.each([
    ["moves the page", true, [RELOAD]],
    ["stays", false, ["/b/"]],
  ])(
    "gives way to the leave that waits, as the last action %s",
    (_name, moves, loads) => {
      const page = made();
      const [out, newer, last] = [page.act(), page.act(), page.act()];
      newer.leave("/b/");
      newer.end();
      out.over = true;
      out.leave("/login/");
      out.end();
      expect(page.loads).toEqual([]);
      if (moves) last.land();
      last.end();
      expect(page.loads).toEqual(loads);
    },
  );

  it.each<[string, (page: ReturnType<typeof made>, later: Act) => void]>([
    ["a later action moving the page again", (_page, later) => later.land()],
    ["a cause of the page's own", (page) => page.once("x", "/x/")],
    ["a visit of a stream", (page) => page.once("", "/screen/")],
  ])("loads that page again whatever follows, as %s", (_name, follow) => {
    const page = made();
    const [out, moved, later] = [page.act(), page.act(), page.act()];
    moved.land();
    moved.end();
    out.over = true;
    out.end();
    follow(page, later);
    later.end();
    expect(page.loads).toEqual([RELOAD]);
  });

  it("drops the older leaves and the load owed once an action moved the page", () => {
    const page = made();
    const [older, newer] = [page.act(), page.act()];
    expect(page.once("x", "/x/")).toBe(false);
    older.leave("/a/");
    expect(waiting()).toBe(true);
    newer.land();
    expect([older.leads(), newer.leads(), waiting()]).toEqual([false, true, false]);
    older.leave("/a/");
    older.end();
    newer.end();
    expect(page.loads).toEqual([]);
  });

  it("keeps the leave of an action newer than the one that moved the page", () => {
    const page = made();
    const [older, newer, last] = [page.act(), page.act(), page.act()];
    newer.leave("/b/");
    older.land();
    last.end();
    expect(page.loads).toEqual(["/b/"]);
  });

  it("never lowers the lead for an older action that moves the page late", () => {
    const page = made();
    const [older, newer] = [page.act(), page.act()];
    newer.land();
    older.land();
    expect(older.leads()).toBe(false);
  });

  it("marks the action whose answer asked to leave, even once it lost", () => {
    const page = made();
    const [older, newer] = [page.act(), page.act()];
    newer.land();
    expect(older.left).toBeUndefined();
    older.leave("/a/");
    expect(older.left).toBe(true);
    expect(page.loads).toEqual([]);
  });

  it("lets a newer action leave over the leave under way of an older one", () => {
    const page = made();
    const older = page.act();
    older.leave("/a/");
    older.end();
    const newer = page.act();
    newer.leave("/b/");
    expect(page.loads).toEqual(["/a/", "/b/"]);
  });

  it("waits for no one when it leaves for a new action, over as it leaves", () => {
    const page = made();
    page.act();
    page.leave();
    page.leave("/a/");
    expect(page.loads).toEqual([RELOAD, "/a/"]);
  });
});

describe("the load the page owes", () => {
  it("waits for every action open", () => {
    const page = made();
    const act = page.act();
    expect(page.once("x", "/x/")).toBe(false);
    act.end();
    expect(page.loads).toEqual(["/x/"]);
  });

  it("goes at once with no action open, a reload without an address", () => {
    const page = made();
    expect(page.once("x")).toBe(true);
    expect(page.loads).toEqual([RELOAD]);
  });

  it("keeps the last of two causes that waited", () => {
    const page = made();
    const act = page.act();
    page.once("x", "/x/");
    page.once("y", "/y/");
    act.end();
    expect(page.loads).toEqual(["/y/"]);
  });

  it("outlives a native leave and an action that stayed, until the deadline", () => {
    const page = made();
    page.seen();
    expect(page.once("x", "/x/")).toBe(false);
    page.act().end();
    pass(REQUEST_TIMEOUT_MS - 1);
    page.act().end();
    expect(page.loads).toEqual([]);
    pass(1);
    page.act().end();
    expect(page.loads).toEqual(["/x/"]);
  });

  it.each([1500, 0])(
    "goes by itself once the leave under way outlived a request, %i ms",
    (timeout) => {
      const page = made({ timeout });
      const deadline = timeout || REQUEST_TIMEOUT_MS;
      page.leave("/file/");
      expect(page.once("x", "/x/")).toBe(false);
      pass(deadline - 1);
      expect(page.loads).toEqual(["/file/"]);
      pass(1);
      expect(page.loads).toEqual(["/file/", "/x/"]);
      pass(2 * deadline);
      expect(page.loads).toHaveLength(2);
    },
  );

  it("waits out one deadline however often it is asked for", () => {
    const page = made();
    page.leave("/file/");
    for (const href of ["/x/", "/y/", "/z/"]) {
      page.once(href, href);
      pass(1000);
    }
    expect(vi.getTimerCount()).toBe(1);
    pass(REQUEST_TIMEOUT_MS - 3000);
    expect(page.loads).toEqual(["/file/", "/z/"]);
  });

  it("waits longer for a native leave that began meanwhile", () => {
    const page = made();
    page.leave("/file/");
    page.once("x", "/x/");
    pass(1000);
    page.seen();
    pass(REQUEST_TIMEOUT_MS - 1000);
    expect(page.loads).toEqual(["/file/"]);
    pass(1000);
    expect(page.loads).toEqual(["/file/", "/x/"]);
  });

  it("waits for an action that opened by the deadline, then goes", () => {
    const page = made();
    page.leave("/file/");
    page.once("x", "/x/");
    const act = page.act();
    pass(REQUEST_TIMEOUT_MS);
    expect(page.loads).toEqual(["/file/"]);
    act.end();
    expect(page.loads).toEqual(["/file/", "/x/"]);
  });

  it("arms nothing while no debt waits, nor for one an action or a reset took", () => {
    const page = made();
    page.leave("/file/");
    expect(vi.getTimerCount()).toBe(0);
    page.once("x", "/x/");
    expect(vi.getTimerCount()).toBe(1);
    const act = page.act();
    act.land();
    act.end();
    expect(vi.getTimerCount()).toBe(0);
    page.once("x", "/x/");
    page._reset();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("counts by a clock no one sets back", () => {
    const page = made();
    page.leave("/file/");
    page.once("x", "/x/");
    vi.setSystemTime(Date.now() - 24 * 60 * 60 * 1000);
    pass(REQUEST_TIMEOUT_MS);
    expect(page.loads).toEqual(["/file/", "/x/"]);
  });

  it("counts the time the device slept, which its own timer does not", () => {
    const page = made();
    page.leave("/file/");
    vi.setSystemTime(Date.now() + REQUEST_TIMEOUT_MS);
    expect(page.leaving()).toBe(false);
    expect(page.once("x", "/x/")).toBe(true);
    expect(page.loads).toEqual(["/file/", "/x/"]);
  });

  it("lets the last visit of a stream lead over the one under way", () => {
    const page = made();
    expect(page.once("", "/a/")).toBe(true);
    expect(page.once("", "/b/")).toBe(true);
    expect(page.loads).toEqual(["/a/", "/b/"]);
  });

  it.each<[string, (page: ReturnType<typeof made>) => void]>([
    ["of an action", (page) => page.leave("/a/")],
    ["the browser made", (page) => page.seen()],
  ])("holds a visit of a stream back for a leave %s", (_name, start) => {
    const page = made();
    page.once("", "/first/");
    start(page);
    const before = page.loads.length;
    expect(page.once("", "/b/")).toBe(false);
    expect(page.loads).toHaveLength(before);
  });

  it("tells that a document is on its way until the deadline", () => {
    const page = made();
    expect(page.leaving()).toBe(false);
    page.leave("/file/");
    pass(REQUEST_TIMEOUT_MS - 1);
    expect(page.leaving()).toBe(true);
    pass(1);
    expect(page.leaving()).toBe(false);
  });

  it("never overtakes the leave of an action", () => {
    const page = made();
    const [out, saved] = [page.act(), page.act()];
    out.leave("/login/");
    page.once("/login/?next=/", "/login/?next=/");
    saved.end();
    out.end();
    expect(page.loads).toEqual(["/login/"]);
  });
});

describe("an action the server refused", () => {
  const LOGIN = "/login/?next=/";
  type Page = ReturnType<typeof made>;

  function refused(page: Page, looped = vi.fn()): () => void {
    const act = page.act();
    act.refuse(LOGIN, LOGIN, looped);
    expect(act.left).toBe(true);
    return () => act.end();
  }

  // The sign out whose leave is under way.
  function signedOut(page: Page): void {
    const out = page.act();
    out.over = true;
    out.leave("/login/");
    out.end();
  }

  it("leaves once every action open is over", () => {
    const page = made();
    const other = page.act();
    refused(page)();
    expect(page.loads).toEqual([]);
    other.end();
    expect(page.loads).toEqual([LOGIN]);
  });

  it.each<[string, (page: Page) => void, string[]]>([
    ["a native leave or a download", (page) => page.seen(), []],
    ["a leave of an action", (page) => page.leave("/file/"), ["/file/"]],
    ["a load the page owed", (page) => page.once("x", "/x/"), ["/x/"]],
  ])("goes at once over %s", (_name, start, before) => {
    const page = made();
    start(page);
    refused(page)();
    expect(page.loads).toEqual([...before, LOGIN]);
  });

  it("yields to the leave of the session that ended, until the deadline", () => {
    const page = made();
    signedOut(page);
    refused(page)();
    pass(REQUEST_TIMEOUT_MS - 1);
    page.act().end();
    expect(page.loads).toEqual(["/login/"]);
    pass(1);
    page.act().end();
    expect(page.loads).toEqual(["/login/", LOGIN]);
  });

  it("yields to a native leave that began after it, until the deadline", () => {
    const page = made();
    const act = page.act();
    pass(1);
    page.seen();
    act.refuse(LOGIN, LOGIN);
    act.end();
    expect(page.loads).toEqual([]);
    pass(REQUEST_TIMEOUT_MS);
    expect(page.loads).toEqual([LOGIN]);
  });

  it("goes at once over the leave of an older action that began after it", () => {
    const page = made();
    const [older, act] = [page.act(), page.act()];
    older.leave("/done/");
    older.end();
    pass(1);
    act.refuse(LOGIN, LOGIN);
    act.end();
    expect(page.loads).toEqual(["/done/", LOGIN]);
  });

  it("yields to the reload of a page moved in the session that ended", () => {
    const page = made();
    const [out, moved] = [page.act(), page.act()];
    moved.land();
    moved.end();
    out.over = true;
    out.end();
    refused(page)();
    expect(page.loads).toEqual([RELOAD]);
  });

  it("answered before the sign out that caused it, lets the sign out lead", () => {
    const page = made();
    const out = page.act();
    refused(page)();
    out.over = true;
    out.leave("/login/");
    out.end();
    expect(page.loads).toEqual(["/login/"]);
  });

  it("leaves when the session ended by an answer that went nowhere", () => {
    const page = made();
    const out = page.act();
    refused(page)();
    out.over = true;
    out.end();
    expect(page.loads).toEqual([LOGIN]);
  });

  it.each([
    ["moved the page after it", true, false],
    ["moved the page before it", false, false],
    ["left the page after it", true, true],
    ["left the page before it", false, true],
  ])("is dropped for a later action that %s", (_name, first, leaves) => {
    const page = made();
    const [act, later] = [page.act(), page.act()];
    if (first) act.refuse(LOGIN, LOGIN, vi.fn());
    if (leaves) later.leave("/b/");
    else later.land();
    later.end();
    if (!first) act.refuse(LOGIN, LOGIN, vi.fn());
    act.end();
    expect(page.loads).toEqual(leaves ? ["/b/"] : []);
  });

  it("outlives an older action that moves the page and an older refusal", () => {
    const page = made();
    const [older, moving] = [page.act(), page.act()];
    refused(page)();
    moving.land();
    moving.end();
    older.refuse("/old/", "/old/");
    older.end();
    expect(page.loads).toEqual([LOGIN]);
  });

  it.each([
    ["the cause came first", true],
    ["the refusal came first", false],
  ])("shares no place with the load the page owes when %s", (_name, owedFirst) => {
    const page = made();
    page.seen();
    const act = page.act();
    if (owedFirst) page.once("x", "/x/");
    act.refuse(LOGIN, LOGIN, vi.fn());
    if (!owedFirst) page.once("x", "/x/");
    act.end();
    expect(page.loads).toEqual([LOGIN]);
    pass(REQUEST_TIMEOUT_MS);
    page.act().end();
    expect(page.loads).toEqual([LOGIN, "/x/"]);
  });

  it("stays put on the page an earlier refusal led to, the load it owes going on", () => {
    const page = made({ left: handed(1, 0, LOGIN) });
    const looped = vi.fn();
    const other = page.act();
    page.once("x", "/x/");
    refused(page, looped)();
    expect(looped).not.toHaveBeenCalled();
    other.end();
    expect(looped).toHaveBeenCalledTimes(1);
    expect(page.loads).toEqual(["/x/"]);
  });

  it("lets an action its report opened go before the load the page owes", () => {
    const page = made({ left: handed(1, 0, LOGIN) });
    let opened: Act | undefined;
    const other = page.act();
    page.once("x", "/x/");
    refused(
      page,
      vi.fn(() => (opened = page.act())),
    )();
    other.end();
    expect(page.loads).toEqual([]);
    opened!.leave("/done/");
    opened!.end();
    expect(page.loads).toEqual(["/done/"]);
  });

  it("leaves by itself once the leave of the ended session outlived a request", () => {
    const page = made();
    signedOut(page);
    refused(page)();
    pass(REQUEST_TIMEOUT_MS);
    expect(page.loads).toEqual(["/login/", LOGIN]);
  });

  it("loads the page again when the back-forward cache brings it back waiting", () => {
    const page = made();
    signedOut(page);
    refused(page)();
    page.restored(true);
    expect(page.loads).toEqual(["/login/", RELOAD]);
    expect(vi.getTimerCount()).toBe(0);
    refused(page)();
    expect(page.loads.at(-1)).toBe(LOGIN);
  });
});

describe("a native leave", () => {
  it("drops no leave of an action", () => {
    const page = made();
    const act = page.act();
    page.seen();
    act.leave("/a/");
    expect(page.loads).toEqual(["/a/"]);
  });

  it.each<[string, Destination]>([
    ["moves inside the document", { sameDocument: true }],
    ["downloads a file", { downloadRequest: "report.csv" }],
    ["opens another scheme", { url: "mailto:a@x.test" }],
  ])("holds nothing back when it %s", (_name, destination) => {
    const page = made();
    page.seen(destination);
    expect(page.once("x", "/x/")).toBe(true);
  });

  it("goes unseen without the Navigation API, the page's own leaves still held", () => {
    const page = made({ api: false });
    page.seen();
    page.leave("/a/");
    expect(page.once("x", "/x/")).toBe(false);
    expect(page.loads).toEqual(["/a/"]);
  });
});

describe("an action the page is on its way for", () => {
  const left = (page: ReturnType<typeof made>): Act => {
    const act = page.act();
    act.leave("/file/");
    act.end();
    return act;
  };

  it("is so until its own load had its time, whatever leaves later", () => {
    const page = made();
    const act = left(page);
    expect(act.going()).toBe(true);
    pass(REQUEST_TIMEOUT_MS);
    expect(act.going()).toBe(false);
    page.seen();
    expect(act.going()).toBe(false);
  });

  it("is so again once Back brings its page from the cache", () => {
    const page = made();
    const act = left(page);
    pass(REQUEST_TIMEOUT_MS);
    page.restored(true);
    expect(act.going()).toBe(true);
    left(page);
    expect(act.going()).toBe(false);
  });

  it("is not once Back returns from a link followed after its file", () => {
    const page = made();
    const act = left(page);
    pass(REQUEST_TIMEOUT_MS);
    page.seen();
    page.restored(true);
    expect(act.going()).toBe(false);
  });
});

describe("a page restored from the back-forward cache", () => {
  it("forgets the leave that put it there", () => {
    const page = made();
    page.leave("/a/");
    page.restored(false);
    expect(page.once("x", "/x/")).toBe(false);
    const act = page.act();
    act.land();
    act.end();
    page.restored(true);
    expect(page.once("x", "/x/")).toBe(true);
    expect(page.loads).toEqual(["/a/", "/x/"]);
  });

  it.each<[string, (page: ReturnType<typeof made>) => void]>([
    ["a load it owed", (page) => page.once("x", "/x/")],
    [
      "a leave that waited",
      (page) => {
        const older = page.act();
        page.act();
        older.leave("/b/");
      },
    ],
  ])("loads again for %s", (_name, owe) => {
    const page = made();
    page.leave("/a/");
    owe(page);
    page.restored(true);
    expect(page.loads).toEqual(["/a/", RELOAD]);
  });
});

describe("the loop guard", () => {
  // Each owner is a page, the next one over the same session the page it led to.
  function pages() {
    const session = memorySession();
    const go = vi.fn();
    const open = (store: SessionStore = session) => {
      const owner = leavesOf({ reload: go, session: store });
      return {
        ...owner,
        leaves(cause: string): boolean {
          let left = true;
          owner.once(cause, undefined, () => (left = false));
          return left;
        },
      };
    };
    return { session, go, open };
  }

  it("leaves nothing over a store that keeps nothing, as no loop could be stopped", () => {
    const { go, open } = pages();
    const page = open({ get: () => null, set: () => undefined });
    expect(page.leaves("release")).toBe(false);
    expect(page.once("release")).toBe(true);
    expect(go).not.toHaveBeenCalled();
  });

  it("leaves nothing over a store that filled up since the page booted", () => {
    const { go, open } = pages();
    const store = fillingSession();
    const page = open(store);
    expect(page.keeps("release")).toBe(false);
    store.fill();
    expect(page.keeps("release")).toBe(true);
    const act = page.act();
    expect(act.refuse("release", undefined, vi.fn())).toBe(false);
    act.end();
    expect(page.leaves("release")).toBe(false);
    expect(go).not.toHaveBeenCalled();
  });

  it("leaves no trace of a cause it only asked about", () => {
    const { session, open } = pages();
    const page = open();
    expect(page.leaves("a")).toBe(true);
    const kept = session.get(LEFT);
    expect(page.keeps("b")).toBe(false);
    expect(session.get(LEFT)).toBe(kept);
  });

  it("hands every cause of a page on, each refused on the page it produced", () => {
    const { go, open } = pages();
    const first = open();
    expect(first.leaves("a")).toBe(true);
    expect(first.leaves("b")).toBe(true);
    const second = open();
    expect(second.leaves("b")).toBe(false);
    expect(second.leaves("a")).toBe(false);
    expect(second.leaves("c")).toBe(true);
    expect(go).toHaveBeenCalledTimes(3);
  });

  it("stops two pages that send each other away after a bounded chain", () => {
    const { go, open } = pages();
    const left = ["/b/", "/a/", "/b/"].map((cause) => open().leaves(cause));
    expect(left).toEqual([true, true, false]);
    expect(go).toHaveBeenCalledTimes(2);
  });

  it("stops a chain of leaves to an address that changes every time", () => {
    const { open } = pages();
    const left = [1, 2, 3].map((id) => open().leaves(`/challenge?id=${id}`));
    expect(left).toEqual([true, true, false]);
  });

  it("lets every page reached by hand leave once more, the chain starting over", () => {
    const { go, open } = pages();
    open().leaves("/a/");
    open();
    expect(open().leaves("/b/")).toBe(true);
    expect(open().leaves("/c/")).toBe(true);
    expect(go).toHaveBeenCalledTimes(3);
  });

  it("forgets a healed cause, both the one it came from and the one it refused", () => {
    const { session, go, open } = pages();
    open().leaves("a");
    const second = open();
    second.heal("a");
    expect(session.get(LEFT)).toBe("");
    expect(second.leaves("a")).toBe(true);
    session.set(LEFT, handed(0, 0, "a"));
    const third = open();
    expect(third.leaves("a")).toBe(false);
    third.heal("a");
    expect(session.get(LEFT)).toBe(handed(0, 0));
    expect(third.leaves("a")).toBe(true);
    expect(go).toHaveBeenCalledTimes(3);
  });

  it("keeps the chain a healed cause was part of, so a heal reopens no loop", () => {
    const { go, open } = pages();
    open().leaves("a");
    open().leaves("b");
    const third = open();
    third.heal("b");
    expect(third.leaves("b")).toBe(false);
    expect(go).toHaveBeenCalledTimes(2);
  });

  it("refuses a cause that produced the page only as its load comes due", () => {
    const page = made({ left: handed(1, 0, "x") });
    const act = page.act();
    const looped = vi.fn();
    expect(page.once("x", "/x/", looped)).toBe(false);
    expect(looped).not.toHaveBeenCalled();
    act.end();
    expect(looped).toHaveBeenCalledTimes(1);
    expect(page.loads).toEqual([]);
    expect(page.once("y", "/y/")).toBe(true);
    expect(page.session.get(LEFT)).toBe(handed(2, 0, "x", "y"));
  });

  it("never stops a load that names no cause, whatever the chain", () => {
    const page = made({ left: handed(2, 0, "z") });
    const looped = vi.fn();
    page.once("y", "/y/", looped);
    expect(looped).toHaveBeenCalledTimes(1);
    page.once("", "/kiosk/", looped);
    expect(page.loads).toEqual(["/kiosk/"]);
    expect(looped).toHaveBeenCalledTimes(1);
  });
});

describe("the load the page makes later", () => {
  type Page = ReturnType<typeof made>;

  it("goes once after the pause, however often it is asked for", () => {
    const page = made();
    const first = Array.from({ length: 4 }, () => page.later());
    expect(first).toEqual([true, false, false, false]);
    pass(MINUTE - 1);
    expect(page.loads).toEqual([]);
    pass(1);
    expect(page.loads).toEqual([RELOAD]);
    expect(page.backoff.mock.calls[0]).toEqual([7, 30 * MINUTE]);
  });

  it.each([
    [1, 0],
    [1, 3],
    [2, 1],
  ])("counts itself for the next page, %i hops and %i such loads in", (hops, count) => {
    const page = made({ left: handed(hops, count) });
    page.later();
    expect(page.backoff).toHaveBeenCalledWith(7 + count, 30 * MINUTE);
    pass(minutes(7 + count));
    expect(page.loads).toEqual([RELOAD]);
    expect(page.session.get(LEFT)).toBe(handed(hops, count + 1));
  });

  it("keeps its count over what the page asks for as it leaves", () => {
    const page = made({ left: handed(1, 2, "release") });
    page.once("release");
    page.later();
    pass(3 * MINUTE);
    expect(page.keeps("version v3")).toBe(false);
    expect(page.session.get(LEFT)).toBe(handed(1, 3, "release"));
  });

  it("hands on the count of all the loads it saw lead nowhere", () => {
    const page = made();
    page.later();
    pass((1 + 4 + 6) * MINUTE);
    expect(page.loads).toHaveLength(3);
    const next = made({ session: page.session });
    next.later();
    expect(next.backoff).toHaveBeenCalledWith(10, 30 * MINUTE);
  });

  it("hands the count on where the visitor leaves first", () => {
    const page = made({ left: handed(2, 3) });
    page.later();
    page.seen();
    const next = made({ session: page.session });
    next.later();
    expect(next.backoff).toHaveBeenCalledWith(10, 30 * MINUTE);
  });

  it.each<[string, (page: Page) => void]>([
    ["asks for nothing", () => undefined],
    ["asks the guard about a cause", (page) => void page.keeps("/list/")],
    ["stays on a cause", (page) => void page.once("/list/")],
  ])("hands no count on from a page that only %s", (_name, use) => {
    const page = made({ left: handed(2, 3) });
    use(page);
    const next = made({ session: page.session });
    next.later();
    expect(next.backoff).toHaveBeenCalledWith(7, 30 * MINUTE);
  });

  it.each<[string, (ms: number) => void]>([
    ["awake", pass],
    ["asleep", (ms) => void vi.setSystemTime(Date.now() + ms)],
  ])("starts over on a page as old as the longest pause, %s", (_name, live) => {
    pass(60 * MINUTE);
    const young = made({ left: handed(2, 4) });
    live(30 * MINUTE - 1);
    young.later();
    expect(young.backoff).toHaveBeenCalledWith(11, 30 * MINUTE);
    const old = made({ left: handed(2, 4) });
    live(30 * MINUTE);
    old.later();
    expect(old.backoff).toHaveBeenCalledWith(7, 30 * MINUTE);
  });

  it("counts no more past a load that went at once", () => {
    const page = made({ left: handed(1, 4) });
    page.once("version v3");
    expect(page.session.get(LEFT)).toBe(handed(2, 0, "version v3"));
  });

  it.each<[string, (page: Page) => () => void]>([
    [
      "an action is open",
      (page) => {
        const act = page.act();
        return () => act.end();
      },
    ],
    [
      "an action moves the page",
      (page) => {
        const act = page.act();
        return () => {
          act.land();
          act.end();
        };
      },
    ],
    [
      "a visit of a stream is dropped by the page an action brings",
      (page) => {
        const act = page.act();
        page.once("", "/screen/");
        return () => {
          act.land();
          act.end();
        };
      },
    ],
    ["the browser is on its way", (page) => (page.seen(), () => undefined)],
    ["Back brings the page", (page) => (page.seen(), () => page.restored(true))],
  ])("stays while %s, and comes after the next pause", (_name, start) => {
    const page = made();
    page.later();
    pass(MINUTE - 1);
    const end = start(page);
    pass(1);
    expect(page.loads).toEqual([]);
    end();
    pass(MINUTE - 1);
    expect(page.loads).toEqual([]);
    pass(1);
    expect(page.loads).toEqual([RELOAD]);
  });

  it("stays while a field is unsaved, looking after each pause", () => {
    const unsaved = vi.fn(() => true);
    const page = made({ left: handed(1, 1), unsaved });
    page.later();
    pass(4 * 2 * MINUTE);
    expect(unsaved).toHaveBeenCalledTimes(4);
    expect(page.loads).toEqual([]);
    unsaved.mockReturnValue(false);
    pass(2 * MINUTE);
    expect(page.loads).toEqual([RELOAD]);
  });

  it("gives a leave under way a whole pause", () => {
    const page = made();
    page.later();
    pass(1);
    page.leave("/file/");
    pass(2 * MINUTE - 2);
    expect(page.loads).toEqual(["/file/"]);
    pass(1);
    expect(page.loads).toEqual(["/file/", RELOAD]);
  });

  it("goes ever more seldom where it leads nowhere", () => {
    const page = made();
    page.backoff.mockImplementation((attempt) =>
      Math.min(2 ** (attempt - 7) * MINUTE, 29 * MINUTE),
    );
    page.later();
    const times = [1, 1 + 4, 5 + 8, 13 + 16, 29 + 32, 61 + 58, 119 + 58];
    for (const [at, minute] of times.entries()) {
      pass((minute - (times[at - 1] ?? 0)) * MINUTE - 1);
      expect(page.loads).toHaveLength(at);
      pass(1);
      expect(page.loads).toHaveLength(at + 1);
    }
  });

  it("holds back no other load, neither as it waits nor as it goes", () => {
    const page = made();
    page.later();
    expect(page.once("x", "/x/")).toBe(true);
    const next = made();
    next.later();
    pass(MINUTE);
    const act = next.act();
    act.refuse("/list/", "/list/");
    act.end();
    expect(next.loads).toEqual([RELOAD, "/list/"]);
  });

  it("leaves the guard to every cause as it was", () => {
    const page = made({ left: handed(1, 0, "/x/") });
    page.once("/x/", "/x/");
    page.later();
    pass(MINUTE);
    const next = made({ session: page.session });
    expect([next.keeps("/x/"), next.keeps("/y/")]).toEqual([true, false]);
    next.once("/y/", "/y/");
    const last = made({ session: page.session });
    expect(last.keeps("/z/")).toBe(true);
  });

  it("never goes over a store that takes nothing", () => {
    const session = fillingSession();
    const page = made({ session });
    session.fill();
    page.later();
    pass(60 * MINUTE);
    expect(page.loads).toEqual([]);
  });

  it("is forgotten by a reset", () => {
    const page = made();
    page.later();
    page._reset();
    expect(vi.getTimerCount()).toBe(0);
  });
});
