import { describe, expect, it } from "vitest";
import { ATTR_BUSY, put } from "./protocol";
import { isBusy, markBusy, now, rebase, step } from "./state";

describe("the clock of the moments", () => {
  it("moves on with each step and stands still while it is read", () => {
    const first = step();
    expect([now(), step(), now()]).toEqual([first, first + 1, first + 1]);
  });
});

describe("markBusy", () => {
  const busy = (el: Element): boolean =>
    el.hasAttribute(ATTR_BUSY) && el.getAttribute("aria-busy") === "true";

  it("marks each element and skips an unresolved one", () => {
    const zone = document.createElement("div");
    const release = markBusy([zone, null]);
    expect(busy(zone)).toBe(true);
    release();
    expect(zone.hasAttribute(ATTR_BUSY)).toBe(false);
    expect(zone.hasAttribute("aria-busy")).toBe(false);
  });

  it("keeps the mark until the last overlapping hold is released", () => {
    const zone = document.createElement("div");
    const first = markBusy([zone]);
    const second = markBusy([zone]);
    first();
    expect(busy(zone)).toBe(true);
    second();
    expect(busy(zone)).toBe(false);
  });

  it("leaves aria-busy alone for a quiet hold", () => {
    const zone = document.createElement("div");
    const release = markBusy([zone], true);
    expect(zone.hasAttribute(ATTR_BUSY)).toBe(true);
    expect(zone.hasAttribute("aria-busy")).toBe(false);
    release();
    expect(zone.hasAttribute(ATTR_BUSY)).toBe(false);
  });

  it("releases a hold once however often its releaser runs", () => {
    const zone = document.createElement("div");
    const first = markBusy([zone]);
    const second = markBusy([zone]);
    first();
    first();
    expect(busy(zone)).toBe(true);
    expect(isBusy(zone)).toBe(true);
    second();
    expect(busy(zone)).toBe(false);
    expect(isBusy(zone)).toBe(false);
  });
});

describe("markBusy state", () => {
  const marks = (el: Element): (string | null)[] => [
    el.getAttribute("data-next-state"),
    el.getAttribute("data-next-error"),
  ];

  function element([state, error]: (string | null)[]): Element {
    const el = document.createElement("div");
    if (state) el.setAttribute("data-next-state", state);
    if (error) el.setAttribute("data-next-error", error);
    return el;
  }

  it.each([
    {
      found: ["idle", null],
      during: ["loading", null],
      fault: null,
      after: ["ready", null],
    },
    {
      found: [null, null],
      during: [null, null],
      fault: null,
      after: ["ready", null],
    },
    {
      found: ["ready", null],
      during: ["ready", null],
      fault: null,
      after: ["ready", null],
    },
    {
      found: ["ready", null],
      during: ["ready", null],
      fault: "network",
      after: ["error", "network"],
    },
    {
      found: ["error", "timeout"],
      during: ["loading", null],
      fault: null,
      after: ["ready", null],
    },
    {
      found: ["error", "timeout"],
      during: ["loading", null],
      fault: undefined,
      after: ["error", "timeout"],
    },
    {
      found: ["idle", null],
      during: ["loading", null],
      fault: undefined,
      after: ["idle", null],
    },
    {
      found: [null, null],
      during: [null, null],
      fault: undefined,
      after: [null, null],
    },
  ])("walks $found to $after on $fault", ({ found, during, fault, after }) => {
    const el = element(found);
    const release = markBusy([el]);
    expect(marks(el)).toEqual(during);
    release(fault);
    expect(marks(el)).toEqual(after);
  });

  it("keeps an error kind the reply wrote while the hold was open", () => {
    const el = element(["idle", null]);
    const release = markBusy([el]);
    el.setAttribute("data-next-error", "forbidden");
    release(null);
    expect(marks(el)).toEqual(["error", "forbidden"]);
  });

  it("writes on the last release, against the state the first hold found", () => {
    const el = element(["idle", null]);
    const first = markBusy([el]);
    const second = markBusy([el]);
    first("network");
    expect(marks(el)).toEqual(["loading", null]);
    second();
    expect(marks(el)).toEqual(["idle", null]);
  });

  it("clears a server-sent aria-busy once its loading element settles", () => {
    const el = element(["loading", null]);
    el.setAttribute("aria-busy", "true");
    markBusy([el])(null);
    expect(el.hasAttribute("aria-busy")).toBe(false);
    expect(marks(el)).toEqual(["ready", null]);
  });

  it.each<[name: string, state: string, error: string | null, after: unknown[]]>([
    ["goes back to what a render drew meanwhile", "error", "stale", ["error", "stale"]],
    ["takes its own loading state for no render", "loading", null, ["idle", null]],
  ])("%s", (_name, state, error, after) => {
    const el = element(["idle", null]);
    const release = markBusy([el]);
    put(el, state, error);
    rebase(el);
    release();
    expect(marks(el)).toEqual(after);
  });

  it("leaves an element no request holds as a render drew it", () => {
    const el = element(["ready", null]);
    rebase(el);
    expect(marks(el)).toEqual(["ready", null]);
  });
});
