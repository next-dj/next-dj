import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createZones } from "./zones";
import type { ZonesFactory } from "./zones";
import { CHUNK_ATTEMPTS, CHUNK_TIMEOUT } from "./chunks";
import { createMore } from "./more";
import {
  HTML,
  VISIBLE,
  batchOps,
  chunkModules,
  closePage,
  feedPage,
  filterHtml,
  flush,
  listHtml,
  listOps,
  manualPollClock,
  manualVisibility,
  moreHtml,
  resolved,
  submit,
  triggersOf,
  unloaded,
  virtualClock,
  zoneHtml,
  zoneOp,
} from "./test-doubles";
import type { LivePage } from "./test-doubles";
import { createForms } from "./forms";
import type { FormsFactory } from "./forms";
import { createDiagnostics } from "./diagnostics";
import { markBusy } from "./state";
import type { IntersectionAdapter, TriggerDeps, Triggers } from "./triggers";
import type { Clock, Outcome } from "./wire";

// The captured request is exactly the shape the triggers hand their fetch seam.
type Request = Parameters<TriggerDeps["fetch"]>[0];
type End = Pick<Outcome, "status">;

const LATE =
  '<div href="/late/" data-next-merge="append" data-next-target="late" ' +
  'data-next-defer="visible"';

function manualClock(): Clock & { run(): void } {
  let pending: (() => void) | null = null;
  return {
    now: () => 0,
    setTimeout: (handler) => {
      pending = handler;
      return 1;
    },
    clearTimeout: () => {
      pending = null;
    },
    run() {
      const h = pending;
      pending = null;
      h?.();
    },
  };
}

function manualObserver(): IntersectionAdapter & { reveal(): void } {
  let cb: ((visible: boolean) => void) | null = null;
  return {
    observe: (_el, onView) => {
      cb = onView;
      return () => {
        cb = null;
      };
    },
    reveal() {
      cb?.(true);
    },
  };
}

function viewObserver(): IntersectionAdapter & {
  show(): void;
  hide(): void;
  live(): boolean;
  margins: string[];
} {
  const margins: string[] = [];
  let cb: ((visible: boolean) => void) | null = null;
  return {
    margins,
    observe: (_el, onView, margin) => {
      margins.push(margin);
      cb = onView;
      return () => {
        cb = null;
      };
    },
    show() {
      cb?.(true);
    },
    hide() {
      cb?.(false);
    },
    live: () => cb !== null,
  };
}

function makeTriggers(over: Partial<Parameters<typeof triggersOf>[0]> = {}): {
  triggers: Triggers;
  requests: Request[];
  aborted: (string | Element)[];
} {
  const requests: Request[] = [];
  const aborted: (string | Element)[] = [];
  const triggers = triggersOf({
    fetch: (request) => void requests.push(request),
    abort: (queue) => aborted.push(queue),
    document,
    clock: manualClock(),
    observer: manualObserver(),
    confirm: () => true,
    zones: chunkModules.zones,
    forms: chunkModules.forms,
    ...over,
  });
  return { triggers, requests, aborted };
}

describe("trigger delegation", () => {
  let detach: () => void;

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  afterEach(() => {
    detach?.();
    window.history.replaceState(null, "", "/");
  });

  it("fires nothing for a zone carrying a hand-written defer attribute", () => {
    const observer = manualObserver();
    document.body.innerHTML =
      '<div data-next-zone="a" data-next-defer="load"></div>' +
      '<div data-next-zone="b" data-next-defer="visible"></div>';
    const { triggers, requests } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.reveal();
    expect(requests).toHaveLength(0);
  });

  it("does not re-arm a sentinel re-scanned by a parent morph", () => {
    const observer = viewObserver();
    document.body.innerHTML =
      '<a href="/p2/" data-next-merge="append" data-next-target="list" ' +
      'data-next-defer="visible">more</a>';
    const { triggers } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    triggers.scan(document.body);
    expect(observer.margins).toHaveLength(1);
  });

  it("debounces a filter auto-submit per element", () => {
    const clock = manualClock();
    document.body.innerHTML =
      '<form action="/c/" data-next-target="results">' +
      '<input name="q" data-next-trigger="input" data-next-debounce="300">' +
      "</form>";
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    const input = document.querySelector("input")!;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests).toHaveLength(0);
    clock.run();
    expect(requests).toHaveLength(1);
    expect(requests[0]!.zone).toBe("results");
  });

  it("reveals through the observer adapter", () => {
    const observer = manualObserver();
    document.body.innerHTML =
      '<div href="/p2/" data-next-merge="append" data-next-target="late" ' +
      'data-next-defer="visible"></div>';
    const { triggers, requests } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(requests).toHaveLength(0);
    observer.reveal();
    expect(requests).toHaveLength(1);
    expect(requests[0]!.zone).toBe("late");
  });

  it("blocks a request when confirm is cancelled", () => {
    document.body.innerHTML =
      '<a href="/p2/" data-next-merge="append" data-next-target="list" ' +
      'data-next-confirm="sure?">more</a>';
    const { triggers, requests } = makeTriggers({ confirm: () => false });
    detach = triggers.install(document);
    document
      .querySelector("a")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(requests).toHaveLength(0);
  });

  it("paginates with a merge header on a click", () => {
    document.body.innerHTML =
      '<a href="/p2/" data-next-merge="append" data-next-target="list">more</a>';
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("a")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(requests).toHaveLength(1);
    expect(requests[0]!.headers?.["X-Next-Merge"]).toBe("append");
  });

  it("hands the request of a pagination link to the pager it is given", () => {
    document.body.innerHTML =
      '<a href="/p2/" data-next-merge="prepend" data-next-target="list">more</a>';
    const page = vi.fn();
    const { triggers, requests } = makeTriggers({ page });
    detach = triggers.install(document);
    const link = document.querySelector("a")!;
    link.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(requests).toHaveLength(0);
    const request = {
      url: resolved("/p2/"),
      zone: "list",
      from: link,
      headers: { "X-Next-Merge": "prepend" },
      turn: "zone",
    };
    const errand = { still: expect.any(Function) as unknown };
    expect(page).toHaveBeenCalledWith(link, request, errand);
  });

  it("tells whether the page still asks for the rows of a pagination link", () => {
    const more = (href: string, target = "list"): string =>
      `<a href="${href}" data-next-merge="append" data-next-target="${target}">more</a>`;
    document.body.innerHTML = `<div data-next-zone="list-more">${more("/p2/")}</div>`;
    const page = vi.fn<TriggerDeps["page"]>();
    const { triggers } = makeTriggers({ page });
    detach = triggers.install(document);
    document
      .querySelector("a")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    const { still } = page.mock.calls[0]![2];
    const links = document.querySelector("div")!;
    const asked = ["/p2/", "/p3/"].map((href) => {
      links.innerHTML = more(href);
      return still!();
    });
    expect(asked).toEqual([true, false]);
    links.innerHTML = more("/p2/", "other");
    expect(still!()).toBe(false);
    links.innerHTML = `<dialog data-next-dialog="layer:1">${more("/p2/")}</dialog>`;
    expect(still!()).toBe(false);
  });

  it("validates on blur with a field header and no file fields", () => {
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-validate="blur" data-next-action="u">' +
      '<input name="email" value="a@b.c">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    const input = document.querySelector("input")!;
    input.dispatchEvent(new FocusEvent("blur"));
    expect(requests).toHaveLength(1);
    expect(requests[0]!.method).toBe("POST");
    expect(requests[0]!.headers?.["X-Next-Validate"]).toBe("email");
    expect(requests[0]!.queue).toBe(document.querySelector("form"));
    expect(requests[0]!.from).toBe(document.querySelector("form"));
    expect(requests[0]!.zone).toBeUndefined();
    expect(requests[0]!.abortable).toBe(true);
  });

  it("carries the form's transport marker on a submit and a validation", () => {
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-validate="blur" data-next-action="u"' +
      ' data-next-transport="any"><input name="email" value="a@b.c"></form>';
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document.querySelector("input")!.dispatchEvent(new FocusEvent("blur"));
    document
      .querySelector("form")!
      .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    expect(requests.map((request) => request.transport)).toEqual(["any", "any"]);
  });

  it("sends the form's declared zone on a validate post, not the queue key", () => {
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-validate="blur" data-next-action="u"' +
      ' data-next-target="wizard">' +
      '<input name="email" value="a@b.c">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document.querySelector("input")!.dispatchEvent(new FocusEvent("blur"));
    expect(requests[0]!.zone).toBe("wizard");
    expect(requests[0]!.queue).toBe(document.querySelector("form"));
  });

  it("aborts the in-flight validation when the form submits", () => {
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-validate="blur" data-next-action="u">' +
      '<input name="email" value="a@b.c">' +
      "</form>";
    const { triggers, aborted } = makeTriggers();
    detach = triggers.install(document);
    const form = document.querySelector("form")!;
    document.querySelector("input")!.dispatchEvent(new FocusEvent("blur"));
    form.dispatchEvent(new Event("submit", { bubbles: true }));
    expect(aborted).toHaveLength(1);
    expect(aborted[0]).toBe(form);
  });

  it("cancels a debounced validation that has not fired when the form submits", () => {
    const clock = manualClock();
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-validate="blur" data-next-action="u"' +
      ' data-next-debounce="300">' +
      '<input name="email" value="a@b.c">' +
      "</form>";
    const { triggers, requests, aborted } = makeTriggers({ clock });
    detach = triggers.install(document);
    document.querySelector("input")!.dispatchEvent(new FocusEvent("blur"));
    document
      .querySelector("form")!
      .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    // The blur timer would land here, after the mutation it must not outlive.
    clock.run();
    expect(aborted).toHaveLength(1);
    expect(aborted[0]).toBe(document.querySelector("form"));
    expect(requests).toHaveLength(1);
    expect(requests[0]!.uid).toBe("u");
  });

  it("supersedes a pending validation when another field blurs", () => {
    const clock = manualClock();
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-validate="blur" data-next-action="u"' +
      ' data-next-debounce="300">' +
      '<input name="email" value="a@b.c">' +
      '<input name="name" value="ann">' +
      "</form>";
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    document
      .querySelector('input[name="email"]')!
      .dispatchEvent(new FocusEvent("blur"));
    document.querySelector('input[name="name"]')!.dispatchEvent(new FocusEvent("blur"));
    clock.run();
    expect(requests).toHaveLength(1);
    expect(requests[0]!.headers?.["X-Next-Validate"]).toBe("name");
  });

  it("intercepts a next-action submit as a partial post carrying the zone", () => {
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-action="u" data-next-target="wizard">' +
      '<input name="email" value="a@b.c">' +
      '<button type="submit" name="advance" value="next">Continue</button>' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    const form = document.querySelector("form")!;
    expect(submit(form, form.querySelector("button"))).toBe(true);
    expect(requests).toHaveLength(1);
    expect(requests[0]!.method).toBe("POST");
    expect(requests[0]!.uid).toBe("u");
    expect(requests[0]!.zone).toBe("wizard");
    const body = requests[0]!.body as FormData;
    expect(body.get("email")).toBe("a@b.c");
    expect(body.get("advance")).toBe("next");
  });

  it("carries the form's data-next-key so the response morphs that instance", () => {
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-action="u" data-next-key="row-7">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("form")!
      .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    expect(requests[0]!.key).toBe("row-7");
  });

  it("sends each submit from its own form and leaves the headers to the wire", () => {
    const form = '<form action="/_next/form/u/" data-next-action="u"></form>';
    document.body.innerHTML = `${form}<dialog data-next-dialog="layer:1">${form}</dialog>`;
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    const forms = document.querySelectorAll("form");
    for (const el of forms)
      el.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    expect(requests).toHaveLength(2);
    expect(requests[0]!.from).toBe(forms[0]);
    expect(requests[1]!.from).toBe(forms[1]);
    expect(requests.map(({ headers }) => headers)).toEqual([undefined, undefined]);
  });

  it("sends the page of a revealed sentinel from the sentinel itself", () => {
    const observer = manualObserver();
    document.body.innerHTML = `${LATE}></div>`;
    const { triggers, requests } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.reveal();
    expect(requests).toHaveLength(1);
    expect(requests[0]!.from).toBe(document.body.firstElementChild);
  });

  it.each([
    ["its action uid", 'data-next-action="u"', "u"],
    ["the page it posts to without a uid", "", "/save/?tab=1"],
  ])("locks a submission by %s", (_name, attrs, uid) => {
    document.body.innerHTML = `<form action="/save/?tab=1" ${attrs}></form>`;
    const { triggers } = makeTriggers();
    expect(triggers.submission(document.querySelector("form")!).uid).toBe(uid);
  });

  it("omits the key for a form without one", () => {
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-action="u"></form>';
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("form")!
      .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    expect(requests).toHaveLength(1);
    expect(requests[0]!.key).toBeNull();
  });

  it("leaves a form without a next action to submit natively", () => {
    document.body.innerHTML = '<form action="/x/"><input name="q"></form>';
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    const event = new Event("submit", { bubbles: true, cancelable: true });
    document.querySelector("form")!.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(false);
    expect(requests).toHaveLength(0);
  });

  it("arms an infinite-scroll sentinel observer", () => {
    const observer = manualObserver();
    document.body.innerHTML =
      '<a href="/p2/" data-next-merge="append" data-next-target="list" ' +
      'data-next-defer="visible">sentinel</a>';
    const { triggers, requests } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(requests).toHaveLength(0);
    observer.reveal();
    expect(requests).toHaveLength(1);
    expect(requests[0]!.headers?.["X-Next-Merge"]).toBe("append");
  });

  it("ignores an input event whose trigger names a different type", () => {
    document.body.innerHTML =
      '<form action="/c/" data-next-target="r">' +
      '<input name="q" data-next-trigger="change">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests).toHaveLength(0);
  });

  it("ignores a filter trigger with no target zone", () => {
    document.body.innerHTML =
      '<form action="/c/"><input name="q" data-next-trigger="input"></form>';
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests).toHaveLength(0);
  });

  it("submits a filter immediately when no debounce is set", () => {
    document.body.innerHTML =
      '<form action="/c/" data-next-target="r">' +
      '<input name="q" value="x" data-next-trigger="input">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests).toHaveLength(1);
    expect(requests[0]!.url).toBe(resolved("/c/?q=x"));
  });

  it("syncs the address bar with replaceState, not a history entry", () => {
    window.history.replaceState(null, "", "/c/");
    document.body.innerHTML =
      '<form action="/c/" data-next-target="r">' +
      '<input name="q" value="x" data-next-trigger="input">' +
      "</form>";
    const replaceState = vi.spyOn(window.history, "replaceState");
    const pushState = vi.spyOn(window.history, "pushState");
    const { triggers } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(replaceState).toHaveBeenCalledWith(null, "", `${location.origin}/c/?q=x`);
    expect(pushState).not.toHaveBeenCalled();
    replaceState.mockRestore();
    pushState.mockRestore();
  });

  it("replaces the query of an action that already carries one", () => {
    window.history.replaceState(null, "", "/search/");
    document.body.innerHTML =
      '<form action="/search/?tab=all" data-next-target="r">' +
      '<input name="q" value="x" data-next-trigger="input">' +
      "</form>";
    const replaced: string[] = [];
    const { triggers, requests } = makeTriggers({
      history: { push: () => undefined, replace: (href) => replaced.push(href) },
    });
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests[0]!.url).toBe(resolved("/search/?q=x"));
    expect(replaced).toEqual([resolved("/search/?q=x")]);
  });

  it("leaves the bar still when the page a filter sits on is not the one it shows", () => {
    window.history.replaceState(null, "", "/c/");
    document.body.innerHTML =
      '<form action="/c/" data-next-target="r">' +
      '<input name="q" value="x" data-next-trigger="input">' +
      "</form>";
    const replaced: string[] = [];
    const rewritten: [Element, string][] = [];
    const { triggers, requests } = makeTriggers({
      history: { push: () => undefined, replace: (href) => replaced.push(href) },
      rewrite: (el, href) => rewritten.push([el, href]) === 0,
    });
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(rewritten).toEqual([[document.querySelector("form"), resolved("/c/?q=x")]]);
    expect(replaced).toEqual([]);
    expect(requests[0]!.url).toBe(resolved("/c/?q=x"));
  });

  it("drops the query of an action when the filter form is empty", () => {
    document.body.innerHTML =
      '<form action="/search/?tab=all" data-next-target="r">' +
      '<input data-next-trigger="input">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests[0]!.url).toBe(resolved("/search/"));
  });

  it("syncs the bar through the injected history seam, not window.history", () => {
    window.history.replaceState(null, "", "/c/");
    document.body.innerHTML =
      '<form action="/c/" data-next-target="r">' +
      '<input name="q" value="x" data-next-trigger="input">' +
      "</form>";
    const replaceState = vi.spyOn(window.history, "replaceState");
    const calls: string[] = [];
    const { triggers } = makeTriggers({
      history: { push: () => undefined, replace: (href) => calls.push(href) },
    });
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(calls).toEqual([resolved("/c/?q=x")]);
    expect(replaceState).not.toHaveBeenCalled();
    replaceState.mockRestore();
  });

  it("falls back to the current path when a filter form has no action", () => {
    window.history.replaceState(null, "", "/catalog/?old=1");
    document.body.innerHTML =
      '<form data-next-target="r">' +
      '<input name="q" value="z" data-next-trigger="input">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests[0]!.url).toBe(resolved("/catalog/?q=z"));
  });

  it("skips a blur with no field name", () => {
    document.body.innerHTML =
      '<form action="/f/" data-next-validate="blur" data-next-action="u">' +
      "<input>" +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document.querySelector("input")!.dispatchEvent(new FocusEvent("blur"));
    expect(requests).toHaveLength(0);
  });

  it("strips file fields from the validate body", () => {
    document.body.innerHTML =
      '<form action="/f/" data-next-validate="blur" data-next-action="u">' +
      '<input name="doc" type="file">' +
      '<input name="email" value="a@b.c">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector('input[name="email"]')!
      .dispatchEvent(new FocusEvent("blur"));
    const body = requests[0]!.body as FormData;
    expect(body.has("doc")).toBe(false);
    expect(body.get("email")).toBe("a@b.c");
  });

  it("does not paginate a link with an empty href", () => {
    document.body.innerHTML =
      '<a href="" data-next-merge="append" data-next-target="list">more</a>';
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("a")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(requests).toHaveLength(0);
  });

  it("paginates after an accepted confirm", () => {
    document.body.innerHTML =
      '<a href="/p2/" data-next-merge="append" data-next-target="list" ' +
      'data-next-confirm="ok?">more</a>';
    const { triggers, requests } = makeTriggers({ confirm: () => true });
    detach = triggers.install(document);
    document
      .querySelector("a")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(requests).toHaveLength(1);
  });

  it("handles a submit of a form that never validated", () => {
    document.body.innerHTML =
      '<form data-next-validate="blur" data-next-action="u"></form>';
    const { triggers } = makeTriggers();
    detach = triggers.install(document);
    const form = document.querySelector("form")!;
    expect(() =>
      form.dispatchEvent(new Event("submit", { bubbles: true })),
    ).not.toThrow();
  });

  it("clears the pending timer when a fresh event arrives mid-debounce", () => {
    const clock = manualClock();
    document.body.innerHTML =
      '<form action="/c/" data-next-target="r">' +
      '<input name="q" data-next-trigger="input" data-next-debounce="300">' +
      "</form>";
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    const input = document.querySelector("input")!;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("input", { bubbles: true }));
    clock.run();
    expect(requests).toHaveLength(1);
  });

  it("does not arm a plain pagination link as a sentinel on scan", () => {
    document.body.innerHTML =
      '<a href="/p2/" data-next-merge="append" data-next-target="list">more</a>';
    const observer = manualObserver();
    const { triggers, requests } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.reveal();
    expect(requests).toHaveLength(0);
  });

  it("ignores delegated events whose target is not an element", () => {
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document.dispatchEvent(new Event("input", { bubbles: true }));
    document.dispatchEvent(new FocusEvent("blur"));
    document.dispatchEvent(new Event("submit", { bubbles: true }));
    document.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(requests).toHaveLength(0);
  });

  it("ignores an input event on an element outside any trigger", () => {
    document.body.innerHTML = "<div><span>plain</span></div>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("span")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests).toHaveLength(0);
  });

  it("ignores a filter trigger that sits outside a form", () => {
    document.body.innerHTML =
      '<div data-next-target="r"><input data-next-trigger="input"></div>';
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests).toHaveLength(0);
  });

  it("ignores a blur on an element outside any validate form", () => {
    document.body.innerHTML = '<form action="/x/"><input name="q"></form>';
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document.querySelector("input")!.dispatchEvent(new FocusEvent("blur"));
    expect(requests).toHaveLength(0);
  });

  it("queues the validation of a form without an action uid by the form as well", () => {
    document.body.innerHTML =
      '<form action="/f/" data-next-validate="blur">' +
      '<input name="email" value="a@b.c">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document.querySelector("input")!.dispatchEvent(new FocusEvent("blur"));
    expect(requests[0]!.queue).toBe(document.querySelector("form"));
  });

  it("falls back to the current path when a validate form has no action", () => {
    window.history.replaceState(null, "", "/here/");
    document.body.innerHTML =
      '<form data-next-validate="blur" data-next-action="u">' +
      '<input name="email" value="a@b.c">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document.querySelector("input")!.dispatchEvent(new FocusEvent("blur"));
    expect(requests[0]!.url).toBe(resolved("/here/"));
  });

  it("submits a filter to the bare action when the query is empty", () => {
    document.body.innerHTML =
      '<form action="/c/" data-next-target="r">' +
      '<input data-next-trigger="input">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests[0]!.url).toBe(resolved("/c/"));
  });

  it("appends an empty submitter value when the pressed button has none", () => {
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-action="u">' +
      '<button type="submit" name="advance">Go</button>' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    const form = document.querySelector("form")!;
    submit(form, form.querySelector("button"));
    const body = requests[0]!.body as FormData;
    expect(body.get("advance")).toBe("");
  });

  it("drops a file field from a filter auto-submit query", () => {
    document.body.innerHTML =
      '<form action="/c/" data-next-target="r">' +
      '<input name="doc" type="file" data-next-trigger="input">' +
      "</form>";
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests[0]!.url).toBe(resolved("/c/"));
  });

  it("skips a pagination link whose target zone is empty", () => {
    document.body.innerHTML =
      '<a href="/p2/" data-next-merge="append" data-next-target="">more</a>';
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    document
      .querySelector("a")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(requests).toHaveLength(0);
  });

  it("arms no sentinel for a visible element without a zone, merge, or target", () => {
    const observer = manualObserver();
    document.body.innerHTML =
      '<div data-next-defer="visible"></div>' +
      '<div data-next-defer="visible" data-next-merge="append"></div>';
    const { triggers, requests } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.reveal();
    expect(requests).toHaveLength(0);
  });

  it("sends nothing from a revealed sentinel without an href", () => {
    const observer = viewObserver();
    document.body.innerHTML =
      '<div data-next-merge="append" data-next-target="list" ' +
      'data-next-defer="visible"></div>';
    const { triggers, requests } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.show();
    expect(requests).toHaveLength(0);
    expect(observer.live()).toBe(false);
  });

  it("re-installs cleanly by detaching the previous binding first", () => {
    document.body.innerHTML =
      '<a href="/p2/" data-next-merge="append" data-next-target="list">more</a>';
    const { triggers, requests } = makeTriggers();
    const first = triggers.install(document);
    detach = triggers.install(document);
    document
      .querySelector("a")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(requests).toHaveLength(1);
    first();
  });

  it("_reset stops outstanding observers", () => {
    const observer = manualObserver();
    document.body.innerHTML = `${LATE}></div>`;
    const { triggers, requests } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    triggers._reset();
    observer.reveal();
    expect(requests).toHaveLength(0);
  });

  it("drops the teardown of a settled reveal, so a long scroll keeps none", () => {
    let stopped = 0;
    let reveal = (): void => undefined;
    const observer: IntersectionAdapter = {
      observe: (_el, onView) => {
        reveal = () => onView(true);
        return () => {
          stopped += 1;
        };
      },
    };
    document.body.innerHTML = `${LATE}></div>`;
    const { triggers, requests } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    reveal();
    triggers._reset();
    expect(requests).toHaveLength(1);
    expect(stopped).toBe(1);
  });
});

describe("reveal retries and margins", () => {
  const ZONE = LATE;
  const SENTINEL =
    '<a href="/p2/" data-next-merge="append" data-next-target="list" ' +
    'data-next-defer="visible"';
  let detach: () => void;

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  afterEach(() => {
    detach?.();
  });

  function answering(statuses: End["status"][]): {
    sent: Request[];
    fetch: (request: Request) => Promise<End>;
  } {
    const sent: Request[] = [];
    return {
      sent,
      fetch: async (request) => {
        sent.push(request);
        return { status: statuses.shift() ?? "ok" };
      },
    };
  }

  function deferred(): {
    fetch: (request: Request) => Promise<End>;
    sent: Request[];
    answer: (status: End["status"]) => Promise<void>;
  } {
    const sent: Request[] = [];
    let resolve: (outcome: End) => void = () => undefined;
    return {
      sent,
      fetch: (request) => {
        sent.push(request);
        return new Promise<End>((done) => {
          resolve = done;
        });
      },
      answer: async (status) => {
        resolve({ status });
        await flush();
      },
    };
  }

  it.each<[string, () => Promise<End>]>([
    ["fails", async () => ({ status: "error" })],
    ["is dropped", async () => ({ status: "dropped" })],
    ["rejects", () => Promise.reject(new Error("offline"))],
  ])("goes again over one observer while its request %s", async (_name, end) => {
    const observer = viewObserver();
    const clock = virtualClock();
    document.body.innerHTML = `${ZONE} data-next-margin="100px 0px"></div>`;
    const sent: Request[] = [];
    const { triggers } = makeTriggers({
      observer,
      clock,
      backoff: (attempt) => (attempt ?? 0) * 1000,
      fetch: (request) => {
        sent.push(request);
        return sent.length < 3 ? end() : Promise.resolve({ status: "ok" });
      },
    });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.show();
    await flush();
    await clock.advance(999);
    observer.show();
    expect(sent).toHaveLength(1);
    await clock.advance(1);
    expect(sent).toHaveLength(2);
    observer.hide();
    await flush();
    await clock.advance(5000);
    expect(sent).toHaveLength(2);
    observer.show();
    await flush();
    expect(sent).toHaveLength(3);
    expect(sent[2]!.zone).toBe("late");
    expect(observer.margins).toEqual(["100px 0px"]);
    expect(observer.live()).toBe(false);
  });

  it("sends nothing on a repeated entry report while a request is in flight", () => {
    const observer = viewObserver();
    document.body.innerHTML = `${ZONE}></div>`;
    const { sent, fetch } = deferred();
    const { triggers } = makeTriggers({ observer, fetch });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.show();
    observer.show();
    observer.hide();
    observer.show();
    expect(sent).toHaveLength(1);
  });

  it("stops watching an element removed while idle after a failure", async () => {
    const observer = viewObserver();
    document.body.innerHTML = `${ZONE}></div>`;
    const { fetch, answer } = deferred();
    const { triggers } = makeTriggers({ observer, fetch });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.show();
    await answer("error");
    document.body.innerHTML = "";
    observer.hide();
    expect(observer.live()).toBe(false);
  });

  it("frees an element removed out of view after a failure on teardown", async () => {
    const observer = viewObserver();
    document.body.innerHTML = `${ZONE}></div>`;
    const { sent, fetch, answer } = deferred();
    const { triggers } = makeTriggers({ observer, fetch });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.show();
    observer.hide();
    await answer("error");
    document.body.innerHTML = "";
    expect(observer.live()).toBe(true);
    triggers._reset();
    expect(observer.live()).toBe(false);
    expect(sent).toHaveLength(1);
  });

  it("stops an element an adapter reveals inside observe once it is answered", () => {
    let stopped = 0;
    const observer: IntersectionAdapter = {
      observe: (_el, onView) => {
        onView(true);
        return () => {
          stopped += 1;
        };
      },
    };
    document.body.innerHTML = `${ZONE}></div>`;
    const { triggers, requests } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(requests).toHaveLength(1);
    expect(stopped).toBe(1);
    triggers._reset();
    expect(stopped).toBe(1);
  });

  it("stops a sentinel an envelope answered, whatever it says of a form", async () => {
    const observer = viewObserver();
    document.body.innerHTML = `${SENTINEL}>more</a>`;
    const { sent, fetch } = answering(["invalid"]);
    const { triggers } = makeTriggers({ observer, fetch });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.show();
    await flush();
    expect(sent[0]!.headers?.["X-Next-Merge"]).toBe("append");
    expect(observer.live()).toBe(false);
  });

  it("stops watching an element removed while in flight", async () => {
    const observer = viewObserver();
    document.body.innerHTML = `${ZONE}></div>`;
    const { fetch } = answering(["error"]);
    const { triggers } = makeTriggers({ observer, fetch });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.show();
    document.body.innerHTML = "";
    await flush();
    expect(observer.live()).toBe(false);
  });

  it("arms nothing for an instance reset while in flight", async () => {
    const observer = viewObserver();
    document.body.innerHTML = `${ZONE}></div>`;
    const { sent, fetch, answer } = deferred();
    const { triggers } = makeTriggers({ observer, fetch });
    detach = triggers.install(document);
    triggers.scan(document.body);
    observer.show();
    triggers._reset();
    await answer("error");
    observer.hide();
    observer.show();
    expect(sent).toHaveLength(1);
    expect(observer.margins).toHaveLength(1);
  });

  it("hands each element its own margin and the default an empty one", () => {
    const observer = viewObserver();
    document.body.innerHTML =
      `${ZONE} data-next-margin="200px"></div>` +
      `${SENTINEL} data-next-margin="50%">more</a>` +
      `${ZONE}></div>`;
    const { triggers } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(observer.margins).toEqual(["200px", "50%", ""]);
  });
});

describe("a list, its filter and its batches", () => {
  let page: LivePage;

  beforeEach(() => {
    page = feedPage();
  });

  afterEach(() => closePage(page));

  const link = (): HTMLAnchorElement => document.querySelector("a")!;
  const press = async (): Promise<void> => {
    link().click();
    await flush();
  };
  const reveal = (): Promise<void> => page.reveal(link());

  it("drop a press beside a filter, whose list the next one pages", async () => {
    page.show(listHtml("<p>all</p>", moreHtml(2)) + filterHtml());
    await page.filter();
    await press();
    expect(page.gets()).toEqual(["GET /feed/?q=pear feed,feed-more"]);
    expect(page.aborted()).toEqual([false]);
    const next = moreHtml(2, "", "q=pear&");
    await page.answer(page.sent[0]!, ...listOps("<p>pears</p>", next));
    await press();
    expect(page.gets()[1]).toBe("GET /feed/?q=pear&page=2 feed,feed-more");
  });

  it.each(["before", "during"])(
    "page the filtered list by a sentinel met %s the filter",
    async (when) => {
      page.show(listHtml("<p>all</p>", moreHtml(2, VISIBLE)) + filterHtml());
      if (when === "before") await reveal();
      await page.filter();
      if (when === "during") await reveal();
      await page.answer(
        page.last(),
        ...listOps("<p>pears</p>", moreHtml(2, VISIBLE, "q=pear&")),
      );
      await reveal();
      expect(page.gets().at(-1)).toBe("GET /feed/?q=pear&page=2 feed,feed-more");
    },
  );

  it("go on by a sentinel in view once the filter it met fails", async () => {
    page.show(listHtml("<p>all</p>", moreHtml(2, VISIBLE)) + filterHtml());
    await page.filter();
    await reveal();
    expect(page.sent).toHaveLength(1);
    await page.sent[0]!.reply(500, "boom", HTML);
    await page.clock.advance(1_000);
    expect(page.gets().slice(1)).toEqual(["GET /feed/?page=2 feed,feed-more"]);
  });

  it("take the list from a refresh, whose answer brings the link along", async () => {
    page.show(listHtml("<p>1</p>", moreHtml(2)));
    await page.refresh("feed");
    expect(page.gets()).toEqual(["GET /feed/ feed"]);
    await press();
    expect(page.aborted()).toEqual([true, false]);
    await page.answer(page.sent[1]!, ...batchOps("<p>2</p>", moreHtml(3)));
    expect(page.gets()[2]).toBe("GET /feed/ feed");
    await page.answer(page.sent[2]!, ...listOps("<p>1!</p>", moreHtml(2)));
    expect(page.text("feed")).toBe("1!");
    expect(link().getAttribute("href")).toBe("/feed/?page=2");
  });

  it("land a batch whole ahead of the refresh that waits for it", async () => {
    page.show(listHtml("<p>1</p>", moreHtml(2)));
    await press();
    await page.refresh("feed");
    expect(page.sent).toHaveLength(1);
    await page.answer(page.sent[0]!, ...batchOps("<p>2</p>", moreHtml(3)));
    expect(page.text("feed")).toBe("12");
    expect(page.gets()[1]).toBe("GET /feed/ feed");
  });

  it("drop a batch as the list goes back to its first page", async () => {
    page.show(zoneHtml("wall", listHtml("<p>1</p><p>2</p>", moreHtml(3))));
    await press();
    void page.partial.fetch({ url: "/feed/", zone: "wall", background: true });
    await flush();
    await page.answer(page.sent[1]!, zoneOp("wall", listHtml("<p>1</p>", moreHtml(2))));
    await page.answer(page.sent[0]!, ...batchOps("<p>3</p>", moreHtml(4)));
    expect(page.text("feed")).toBe("1");
    expect(link().getAttribute("href")).toBe("/feed/?page=2");
  });

  it("lose a batch whole to a filter of the list alone", async () => {
    page.show(listHtml("<p>1</p>", moreHtml(2)));
    await press();
    void page.partial.fetch({ url: "/feed/?q=x", zone: "feed", turn: "zone" });
    await flush();
    expect(page.aborted()).toEqual([true, false]);
  });

  it.each([
    ["append", "feed"],
    ["prepend", "feed,feed-more"],
  ])("drop a press to %s beside a filter of %s", async (merge, zone) => {
    page.show(listHtml("<p>1</p>", moreHtml(2).replace("append", merge)));
    void page.partial.fetch({ url: "/feed/?q=x", zone, turn: "zone" });
    await flush();
    await press();
    expect(page.gets()).toEqual([`GET /feed/?q=x ${zone}`]);
    expect(page.aborted()).toEqual([false]);
  });

  it("leave a press alone while the sentinel of its link waits to go again", async () => {
    page.show(listHtml("<p>1</p>", moreHtml(2, VISIBLE)));
    await reveal();
    await page.sent[0]!.reply(500, "boom", HTML);
    await press();
    await page.clock.advance(5_000);
    expect(page.sent).toHaveLength(2);
    expect(page.aborted()).toEqual([false, false]);
    await page.answer(page.sent[1]!, ...batchOps("<p>2</p>", moreHtml(3, VISIBLE)));
    await page.clock.advance(5_000);
    expect(page.sent).toHaveLength(2);
    expect(page.text("feed")).toBe("12");
  });

  it("give the visitor who presses the link the place of its sentinel", async () => {
    page.show(listHtml("<p>1</p>", moreHtml(2, VISIBLE)));
    await reveal();
    await press();
    expect(page.aborted()).toEqual([true, false]);
  });

  it("are polled by the name of the list alone, whose answer brings its links", async () => {
    const attrs = 'data-next-poll="5000"';
    page.show(zoneHtml("feed", "<p>1</p>", attrs) + zoneHtml("feed-more", moreHtml(4)));
    await page.clock.advance(5_000);
    expect(page.gets()).toEqual(["GET /feed/ feed"]);
    await page.answer(page.sent[0]!, ...listOps("<p>1!</p>", moreHtml(2), attrs));
    expect(link().getAttribute("href")).toBe("/feed/?page=2");
  });

  it("keep the link of a batch as an older tick of two zones lands", async () => {
    const attrs = 'data-next-poll="5000"';
    page.show(
      zoneHtml("side", "old", attrs) +
        zoneHtml("feed", "<p>1</p>", attrs) +
        zoneHtml("feed-more", moreHtml(2)),
    );
    await page.clock.advance(5_000);
    expect(page.gets()).toEqual(["GET /feed/ side,feed"]);
    await press();
    await page.answer(page.sent[1]!, ...batchOps("<p>2</p>", moreHtml(3)));
    const side = zoneOp("side", "new", attrs);
    await page.answer(page.sent[0]!, side, ...listOps("<p>1</p>", moreHtml(2), attrs));
    expect([page.text("side"), page.text("feed")]).toEqual(["new", "12"]);
    expect(link().getAttribute("href")).toBe("/feed/?page=3");
  });

  describe("with a relative link", () => {
    const relative = (number: number, attrs = ""): string =>
      moreHtml(number, attrs).replace("/feed/", "");
    // Open a layer that puts its own address in the bar.
    const over = async (): Promise<void> => {
      void page.partial.layers.open(null, "/item/5/", "item");
      await flush();
      expect(location.pathname).toBe("/item/5/");
    };
    const rows = [...batchOps("<p>2</p>", relative(3))];

    it.each([
      ["a press", ""],
      ["a sentinel", VISIBLE],
    ])("land a batch of %s under a layer opened meanwhile", async (_name, attrs) => {
      page.show(listHtml("<p>1</p>", relative(2, attrs)));
      await (attrs ? reveal() : press());
      await over();
      await page.answer(page.sent[0]!, ...rows);
      expect(page.text("feed")).toBe("12");
    });

    it("ask again at the address of their page under a layer", async () => {
      page.show(listHtml("<p>1</p>", relative(2, VISIBLE)));
      await reveal();
      await page.sent[0]!.reply(500, "boom", HTML);
      await over();
      await page.clock.advance(5_000);
      expect(page.gets().at(-1)).toBe("GET /feed/?page=2 feed,feed-more");
    });

    it("ask at the base of the document where it names one", async () => {
      document.head.innerHTML = '<base href="/books/">';
      page.show(listHtml("<p>1</p>", relative(2)));
      await press();
      document.head.innerHTML = "";
      expect(page.gets()).toEqual(["GET /books/?page=2 feed,feed-more"]);
    });
  });

  it("leave the page under a layer its link as the list of the layer lands", async () => {
    page.show(listHtml("<p>1</p>", moreHtml(4)));
    const open = { op: "layer.open", zone: "feed", href: "/other/" };
    page.partial.apply({ version: "", ops: [open] });
    await flush();
    await page.answer(page.sent[0]!, ...listOps("<p>other</p>", moreHtml(2)));
    expect(page.gets()).toEqual(["GET /other/ feed"]);
    const under = document.querySelector('body > [data-next-zone="feed-more"] a')!;
    expect(under.getAttribute("href")).toBe("/feed/?page=4");
  });

  it("give a second press the place of the first", async () => {
    page.show(listHtml("<p>1</p>", moreHtml(2)));
    await press();
    await press();
    expect(page.aborted()).toEqual([true, false]);
    await page.answer(page.sent[1]!, ...batchOps("<p>2</p>", moreHtml(3)));
    expect(page.text("feed")).toBe("12");
  });

  describe.each<[string, string]>([
    ["alone", ""],
    ["that writes the address", 'data-next-url="replace"'],
    ["that prunes", 'data-next-prune="20"'],
  ])("a sentinel %s", (_name, attrs) => {
    beforeEach(() => {
      if (attrs) createMore(page.kernel);
      page.show(listHtml("<p>1</p>", moreHtml(2, `${VISIBLE} ${attrs}`)));
    });

    it("goes again after a growing pause while it fails in view", async () => {
      await reveal();
      for (const pause of [1_000, 2_000, 4_000, 8_000, 16_000]) {
        const { length } = page.sent;
        await page.last().reply(503, "boom", HTML);
        await page.clock.advance(pause / 2 - 1);
        expect(page.sent).toHaveLength(length);
        await page.clock.advance(pause / 2 + 1);
        expect(page.sent).toHaveLength(length + 1);
      }
      await page.answer(page.last(), ...batchOps("<p>2</p>", moreHtml(3, attrs)));
      expect(page.text("feed")).toBe("12");
      await page.clock.advance(600_000);
      expect(page.sent).toHaveLength(6);
    });

    it("waits out the pause of its server, also once it comes back", async () => {
      await reveal();
      const view = page.views.get(link())!;
      view(false);
      vi.spyOn(Math, "random").mockReturnValue(0);
      await page.sent[0]!.reply(503, "", { ...HTML, "Retry-After": "10" });
      view(true);
      await page.clock.advance(10_499);
      expect(page.sent).toHaveLength(1);
      await page.clock.advance(1);
      expect(page.sent).toHaveLength(2);
    });

    it("sends nothing out of view until it is seen again", async () => {
      await reveal();
      const view = page.views.get(link())!;
      await page.sent[0]!.reply(500, "boom", HTML);
      view(false);
      await page.clock.advance(5_000);
      expect(page.sent).toHaveLength(1);
      view(true);
      await flush();
      expect(page.sent).toHaveLength(2);
    });

    it("stops at a refusal and leaves the link to a press", async () => {
      await reveal();
      await page.sent[0]!.reply(403, "no", HTML);
      await page.clock.advance(600_000);
      expect(page.sent).toHaveLength(1);
      expect(page.loads).toEqual([]);
      expect(page.views.size).toBe(0);
      await press();
      expect(page.sent).toHaveLength(2);
    });

    it("leaves a failed press to the visitor", async () => {
      await press();
      await page.sent[0]!.reply(500, "boom", HTML);
      await page.clock.advance(600_000);
      expect(page.sent).toHaveLength(1);
    });
  });
});

describe("default observer", () => {
  class FakeObserver {
    static made: FakeObserver[] = [];
    readonly targets = new Set<Element>();
    readonly report: IntersectionObserverCallback;
    readonly margin: string | undefined;
    constructor(report: IntersectionObserverCallback, init?: IntersectionObserverInit) {
      if (init?.rootMargin === "bad") throw new DOMException("", "SyntaxError");
      this.report = report;
      this.margin = init?.rootMargin;
      FakeObserver.made.push(this);
    }
    observe(el: Element): void {
      this.targets.add(el);
    }
    unobserve(el: Element): void {
      this.targets.delete(el);
    }
    emit(el: Element): void {
      const entry = { target: el, isIntersecting: true } as IntersectionObserverEntry;
      this.report([entry], this as unknown as IntersectionObserver);
    }
  }

  beforeEach(() => {
    FakeObserver.made = [];
    vi.stubGlobal("IntersectionObserver", FakeObserver);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
  });

  it("shares an observer per margin, an invalid one joining the default", () => {
    const watched = (id: string, margin = ""): string =>
      `<div id="${id}" href="/${id}/" data-next-merge="append" ` +
      `data-next-target="${id}" data-next-defer="visible"${margin}></div>`;
    document.body.innerHTML =
      watched("wide", ' data-next-margin="200px"') +
      watched("plain") +
      watched("bad", ' data-next-margin="bad"') +
      '<a id="more" href="/p2/" data-next-merge="append" data-next-target="list" ' +
      'data-next-defer="visible" data-next-margin="200px">more</a>';
    const requests: Request[] = [];
    const triggers = triggersOf({
      fetch: (request) => void requests.push(request),
      abort: () => undefined,
      document,
      zones: chunkModules.zones,
    });
    triggers.scan(document.body);
    const [wide, plain] = FakeObserver.made;
    expect(FakeObserver.made.map((made) => made.margin)).toEqual(["200px", ""]);
    expect(wide!.targets.size).toBe(2);
    expect(plain!.targets.size).toBe(2);
    const bad = document.getElementById("bad")!;
    wide!.emit(document.getElementById("wide")!);
    plain!.emit(bad);
    expect(requests.map((request) => request.zone)).toEqual(["wide", "bad"]);
    expect(wide!.targets.size).toBe(1);
    expect(plain!.targets.has(bad)).toBe(false);
    triggers._reset();
    expect(wide!.targets.size).toBe(0);
    expect(plain!.targets.size).toBe(0);
  });
});

describe("browser defaults the triggers leave alone", () => {
  const PAGER = '<a href="/p2/" data-next-merge="append" data-next-target="list"';
  const FORM =
    '<form action="/_next/form/u/" data-next-action="u">' +
    '<input name="title" value="x"><button type="submit">Save</button></form>';
  let detach: () => void;

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  afterEach(() => {
    detach?.();
  });

  function click(link: Element, init: MouseEventInit = {}): MouseEvent {
    const event = new MouseEvent("click", { bubbles: true, cancelable: true, ...init });
    link.dispatchEvent(event);
    return event;
  }

  it.each([
    { metaKey: true },
    { ctrlKey: true },
    { shiftKey: true },
    { altKey: true },
    { button: 1 },
  ])("leaves a pagination click with %o to the browser", (init) => {
    document.body.innerHTML = `${PAGER}>more</a>`;
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    const event = click(document.querySelector("a")!, init);
    expect(event.defaultPrevented).toBe(false);
    expect(requests).toHaveLength(0);
  });

  it.each([['target="_blank"'], ['target="feed"'], ["download"]])(
    "leaves a pagination link carrying %s to the browser",
    (attr) => {
      document.body.innerHTML = `${PAGER} ${attr}>more</a>`;
      const { triggers, requests } = makeTriggers();
      detach = triggers.install(document);
      expect(click(document.querySelector("a")!).defaultPrevented).toBe(false);
      expect(requests).toHaveLength(0);
    },
  );

  it("paginates a link that names its own browsing context", () => {
    document.body.innerHTML = `${PAGER} target="_SELF">more</a>`;
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    expect(click(document.querySelector("a")!).defaultPrevented).toBe(true);
    expect(requests).toHaveLength(1);
  });

  it("does not paginate a click a handler on the link already cancelled", () => {
    document.body.innerHTML = `${PAGER}>more</a>`;
    const link = document.querySelector("a")!;
    link.addEventListener("click", (e) => e.preventDefault());
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    click(link);
    expect(requests).toHaveLength(0);
  });

  it("does not post a submit a handler on the form cancelled", () => {
    document.body.innerHTML = FORM;
    const form = document.querySelector("form")!;
    form.addEventListener("submit", (e) => e.preventDefault());
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    submit(form);
    expect(requests).toHaveLength(0);
  });

  it("posts to the formaction of the pressed button", () => {
    document.body.innerHTML = FORM;
    const button = document.querySelector("button")!;
    button.setAttribute("formaction", "/_next/form/other/");
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    submit(document.querySelector("form")!, button);
    expect(requests[0]).toMatchObject({
      url: resolved("/_next/form/other/"),
      uid: "u",
    });
  });

  it.each([["get"], ["dialog"], [""]])(
    "leaves a submit whose button asks for formmethod=%j to the browser",
    (method) => {
      document.body.innerHTML = FORM;
      const button = document.querySelector("button")!;
      button.setAttribute("formmethod", method);
      const { triggers, requests } = makeTriggers();
      detach = triggers.install(document);
      expect(submit(document.querySelector("form")!, button)).toBe(false);
      expect(requests).toHaveLength(0);
    },
  );

  it("intercepts a submit whose button asks for formmethod=POST", () => {
    document.body.innerHTML = FORM;
    const button = document.querySelector("button")!;
    button.setAttribute("formmethod", "POST");
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    expect(submit(document.querySelector("form")!, button)).toBe(true);
    expect(requests).toHaveLength(1);
  });

  it("leaves a submit aimed at another browsing context to the browser", () => {
    document.body.innerHTML = FORM;
    const form = document.querySelector("form")!;
    const button = document.querySelector("button")!;
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    button.setAttribute("formtarget", "_blank");
    expect(submit(form, button)).toBe(false);
    button.removeAttribute("formtarget");
    form.setAttribute("target", "_blank");
    expect(submit(form, button)).toBe(false);
    expect(requests).toHaveLength(0);
  });

  it("a button's formtarget=_self keeps a form aimed elsewhere in the page", () => {
    document.body.innerHTML = FORM;
    const form = document.querySelector("form")!;
    form.setAttribute("target", "_blank");
    const button = document.querySelector("button")!;
    button.setAttribute("formtarget", "_self");
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    submit(form, button);
    expect(requests).toHaveLength(1);
  });

  it("intercepts a formnovalidate submit, which the browser let through unchecked", () => {
    document.body.innerHTML = FORM;
    const button = document.querySelector("button")!;
    button.setAttribute("formnovalidate", "");
    const { triggers, requests } = makeTriggers();
    detach = triggers.install(document);
    submit(document.querySelector("form")!, button);
    expect(requests).toHaveLength(1);
  });

  it.each(["action", "formaction"])(
    "leaves a submit whose %s parses as no URL to the browser",
    (attribute) => {
      document.body.innerHTML = FORM;
      const form = document.querySelector("form")!;
      const button = document.querySelector("button")!;
      (attribute === "action" ? form : button).setAttribute(attribute, "https://[::1");
      const { triggers, requests } = makeTriggers();
      detach = triggers.install(document);
      expect(submit(form, button)).toBe(false);
      expect(requests).toHaveLength(0);
      expect(form.hasAttribute("data-next-pending")).toBe(false);
    },
  );

  it.each(["https://[::1", "http://exa mple.com/"])(
    "sends no page for a pagination link to %j, which parses as no URL",
    (href) => {
      document.body.innerHTML = `<a href="${href}" data-next-merge="append" data-next-target="list">x</a>`;
      const page = vi.fn();
      const { triggers, requests } = makeTriggers({ page });
      detach = triggers.install(document);
      click(document.querySelector("a")!);
      expect(page).not.toHaveBeenCalled();
      expect(requests).toHaveLength(0);
    },
  );
});

describe("zone polling", () => {
  let detach: () => void;

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  afterEach(() => {
    detach?.();
  });

  it.each(["https://[::1", "http://exa mple.com/"])(
    "sends no tick for a zone whose page %j parses as no URL",
    (page) => {
      const clock = manualPollClock();
      document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
      const { triggers, requests } = makeTriggers({ clock, pageUrl: () => page });
      detach = triggers.install(document);
      triggers.scan(document.body);
      clock.tick();
      expect(requests).toHaveLength(0);
    },
  );

  it("re-GETs a polling zone on each tick", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(requests).toHaveLength(0);
    clock.tick();
    expect(requests).toHaveLength(1);
    expect(requests[0]!.zone).toBe("t");
    expect(requests[0]!.headers).toBeUndefined();
    expect(requests[0]!.background).toBe(true);
    clock.tick();
    expect(requests).toHaveLength(2);
  });

  it("fetches the zones chunk only once a scan finds a poll zone, then arms it", () => {
    const clock = manualPollClock();
    const zones = unloaded<ZonesFactory>("zones");
    document.head.innerHTML = "";
    const { triggers, requests } = makeTriggers({ clock, zones });
    detach = triggers.install(document);
    document.body.innerHTML = '<div data-next-zone="t"></div>';
    triggers.scan(document.body);
    expect(zones.tags()).toBe(0);
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    triggers.scan(document.body);
    expect(zones.tags()).toBe(1);
    expect(clock.pending()).toBe(0);
    zones.land(createZones);
    expect(clock.pending()).toBe(1);
    clock.tick();
    expect(requests.map((r) => r.zone)).toEqual(["t"]);
  });

  it("a zones chunk landing after its timeout still arms the zones", () => {
    vi.useFakeTimers();
    try {
      const clock = manualPollClock();
      const zones = unloaded<ZonesFactory>("zones");
      document.head.innerHTML = "";
      const { triggers, requests } = makeTriggers({ clock, zones });
      detach = triggers.install(document);
      document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
      triggers.scan(document.body);
      vi.advanceTimersByTime(CHUNK_TIMEOUT);
      expect(zones.tags()).toBe(0);
      // The stalled file evaluates late, with no retry fetched in between.
      zones.land(createZones);
      expect(clock.pending()).toBe(1);
      clock.tick();
      expect(requests.map((r) => r.zone)).toEqual(["t"]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("sends the GET of a refresh whose chunk failed on a later landing", async () => {
    document.body.innerHTML = '<div data-next-zone="t"></div>';
    document.head.innerHTML = "";
    const zones = unloaded<ZonesFactory>("zones");
    const { triggers, requests } = makeTriggers({ zones });
    for (let attempt = 0; attempt < CHUNK_ATTEMPTS; attempt += 1) {
      triggers.refresh("t");
      document.head.querySelector("script")!.dispatchEvent(new Event("error"));
      await flush();
    }
    triggers.refresh("t");
    expect(zones.tags()).toBe(0);
    expect(requests).toEqual([]);
    zones.land(createZones);
    await flush();
    expect(requests.map((r) => r.zone)).toEqual(["t"]);
  });

  it("a zones chunk landing after a reset starts no poller for the dead instance", () => {
    const clock = manualPollClock();
    const zones = unloaded<ZonesFactory>("zones");
    const { triggers } = makeTriggers({ clock, zones });
    detach = triggers.install(document);
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    triggers.scan(document.body);
    triggers._reset();
    zones.land(createZones);
    expect(clock.pending()).toBe(0);
  });

  it("batches same-interval zones into one comma-joined GET per tick", () => {
    const clock = manualPollClock();
    document.body.innerHTML =
      '<div data-next-zone="a" data-next-poll="5000"></div>' +
      '<div data-next-zone="b" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(clock.pending()).toBe(1);
    clock.tick();
    expect(requests).toHaveLength(1);
    expect(requests[0]!.zone).toBe("a,b");
    clock.tick();
    expect(requests).toHaveLength(2);
  });

  it("a same-interval batch still GETs one request per owning page", () => {
    const clock = manualPollClock();
    document.body.innerHTML =
      '<div data-next-zone="a" data-next-poll="5000"></div>' +
      '<dialog data-next-dialog="layer:1">' +
      '<div data-next-zone="b" data-next-poll="5000"></div></dialog>';
    const { triggers, requests } = makeTriggers({
      clock,
      pageUrl: (el) => (el.closest("dialog") ? "/layer/" : "/host/"),
    });
    detach = triggers.install(document);
    triggers.scan(document.body);
    clock.tick();
    expect(requests).toHaveLength(2);
    expect(requests[0]).toMatchObject({ url: resolved("/host/"), zone: "a" });
    expect(requests[0]!.from).toBe(document.body);
    expect(requests[1]).toMatchObject({ url: resolved("/layer/"), zone: "b" });
    expect(requests[1]!.from).toBe(document.querySelector("dialog"));
  });

  it("a poller armed on a hidden tab sleeps and resumes as a single chain", () => {
    const clock = manualPollClock();
    const visibility = manualVisibility();
    // Hidden before install, so no visibilitychange ever clears a pending timer.
    visibility.setHidden(true);
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, visibility });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(clock.pending()).toBe(0);
    clock.tick();
    expect(requests).toHaveLength(0);
    clock.setNow(6000);
    visibility.setHidden(false);
    expect(requests).toHaveLength(1);
    expect(clock.pending()).toBe(1);
    clock.tick();
    expect(requests).toHaveLength(2);
    expect(clock.pending()).toBe(1);
  });

  it("a poller armed hidden and revealed early re-arms with the remaining time", () => {
    const clock = manualPollClock();
    const visibility = manualVisibility();
    visibility.setHidden(true);
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, visibility });
    detach = triggers.install(document);
    triggers.scan(document.body);
    clock.setNow(3000);
    visibility.setHidden(false);
    expect(requests).toHaveLength(0);
    expect(clock.pending()).toBe(1);
    expect(clock.intervals).toEqual([2000]);
    clock.tick();
    expect(requests).toHaveLength(1);
  });

  it("a tick landing on a hidden tab puts the poller to sleep", () => {
    const clock = manualPollClock();
    const visibility = manualVisibility();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, visibility });
    // No install, so hiding delivers no visibilitychange and the safety net fires.
    triggers.scan(document.body);
    visibility.setHidden(true);
    clock.tick();
    expect(requests).toHaveLength(0);
    expect(clock.pending()).toBe(0);
  });

  it("a repeated hidden flip tolerates a poller already sleeping", () => {
    const clock = manualPollClock();
    const visibility = manualVisibility();
    visibility.setHidden(true);
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, visibility });
    detach = triggers.install(document);
    triggers.scan(document.body);
    visibility.setHidden(true);
    expect(clock.pending()).toBe(0);
    clock.setNow(6000);
    visibility.setHidden(false);
    expect(requests).toHaveLength(1);
    expect(clock.pending()).toBe(1);
  });

  it("a hidden flip silences the pending poll timer", () => {
    const clock = manualPollClock();
    const visibility = manualVisibility();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, visibility });
    detach = triggers.install(document);
    triggers.scan(document.body);
    visibility.setHidden(true);
    clock.tick();
    expect(requests).toHaveLength(0);
    clock.tick();
    expect(requests).toHaveLength(0);
  });

  it("a long hide runs the poller tick immediately on the visible flip", () => {
    const clock = manualPollClock();
    const visibility = manualVisibility();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, visibility });
    detach = triggers.install(document);
    triggers.scan(document.body);
    clock.tick();
    expect(requests).toHaveLength(1);
    visibility.setHidden(true);
    clock.setNow(6000);
    visibility.setHidden(false);
    expect(requests).toHaveLength(2);
    expect(clock.pending()).toBe(1);
    clock.tick();
    expect(requests).toHaveLength(3);
  });

  it("a brief flicker re-arms the timers without an immediate fetch", () => {
    const clock = manualPollClock();
    const visibility = manualVisibility();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, visibility });
    detach = triggers.install(document);
    triggers.scan(document.body);
    clock.tick();
    expect(requests).toHaveLength(1);
    visibility.setHidden(true);
    clock.setNow(1000);
    visibility.setHidden(false);
    // The countdown resumes with the time left, so switching cannot postpone a tick.
    expect(requests).toHaveLength(1);
    expect(clock.pending()).toBe(1);
    expect(clock.intervals).toEqual([5000, 5000, 4000]);
    clock.tick();
    expect(requests).toHaveLength(2);
  });

  it("a repeated visible event does not fork a second timer chain", () => {
    const clock = manualPollClock();
    const visibility = manualVisibility();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, visibility });
    detach = triggers.install(document);
    triggers.scan(document.body);
    // A repeated visible event clears the handle before re-arming, so no chain forks.
    visibility.setHidden(false);
    visibility.setHidden(false);
    expect(clock.pending()).toBe(1);
    clock.tick();
    expect(requests).toHaveLength(1);
    expect(clock.pending()).toBe(1);
  });

  it("resume tears down a poller whose zone vanished while hidden", () => {
    const clock = manualPollClock();
    const visibility = manualVisibility();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, visibility });
    detach = triggers.install(document);
    triggers.scan(document.body);
    visibility.setHidden(true);
    document.querySelector("div")!.removeAttribute("data-next-poll");
    visibility.setHidden(false);
    expect(requests).toHaveLength(0);
    clock.tick();
    expect(requests).toHaveLength(0);
  });

  it("stops the timer when the zone leaves the DOM", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const el = document.querySelector("div")!;
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    el.remove();
    clock.tick();
    expect(requests).toHaveLength(0);
    clock.tick();
    expect(requests).toHaveLength(0);
  });

  it("stops the poller when the poll attribute is removed, a restore re-arms it", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const el = document.querySelector("div")!;
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    el.removeAttribute("data-next-poll");
    clock.tick();
    expect(requests).toHaveLength(0);
    expect(clock.pending()).toBe(0);
    el.setAttribute("data-next-poll", "5000");
    triggers.scan(document.body);
    expect(clock.pending()).toBe(1);
    expect(clock.intervals).toEqual([5000, 5000]);
    clock.tick();
    expect(requests.map((r) => r.zone)).toEqual(["t"]);
  });

  it("stops the poller when the zone attribute is removed between ticks", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    document.querySelector("div")!.removeAttribute("data-next-zone");
    clock.tick();
    expect(requests).toHaveLength(0);
    clock.tick();
    expect(requests).toHaveLength(0);
  });

  it("a tick reschedules with the interval re-read from the live element", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(clock.intervals).toEqual([5000]);
    document.querySelector("div")!.setAttribute("data-next-poll", "9000");
    clock.tick();
    expect(requests).toHaveLength(1);
    expect(clock.intervals).toEqual([5000, 9000]);
    // The tick filed the element under its new group, so a re-scan arms nothing.
    triggers.scan(document.body);
    expect(clock.pending()).toBe(1);
    clock.tick();
    expect(requests).toHaveLength(2);
  });

  it("moves a re-scanned zone whose interval changed into its new group at once", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    document.querySelector("div")!.setAttribute("data-next-poll", "9000");
    triggers.scan(document.body);
    expect(clock.pending()).toBe(1);
    expect(clock.intervals).toEqual([5000, 9000]);
    clock.tick();
    expect(requests.map((r) => r.zone)).toEqual(["t"]);
    expect(clock.intervals).toEqual([5000, 9000, 9000]);
  });

  it("a regroup keeps the old group ticking for its remaining zones", () => {
    const clock = manualPollClock();
    document.body.innerHTML =
      '<div data-next-zone="a" data-next-poll="5000"></div>' +
      '<div id="b" data-next-zone="b" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    document.querySelector("#b")!.setAttribute("data-next-poll", "9000");
    triggers.scan(document.body);
    expect(clock.pending()).toBe(2);
    expect(clock.intervals).toEqual([5000, 9000]);
    clock.tick();
    expect(requests.map((r) => r.zone)).toEqual(["a", "b"]);
    expect(clock.intervals).toEqual([5000, 9000, 5000, 9000]);
  });

  it("a regroup on a hidden tab drops the sleeping group and wakes only the new one", () => {
    const clock = manualPollClock();
    const visibility = manualVisibility();
    visibility.setHidden(true);
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, visibility });
    detach = triggers.install(document);
    triggers.scan(document.body);
    document.querySelector("div")!.setAttribute("data-next-poll", "9000");
    triggers.scan(document.body);
    expect(clock.pending()).toBe(0);
    clock.setNow(10000);
    visibility.setHidden(false);
    expect(requests.map((r) => r.zone)).toEqual(["t"]);
    expect(clock.intervals).toEqual([9000]);
  });

  it("arms a poller when the scan root itself is the poll wrapper", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const el = document.querySelector("div")!;
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(el);
    clock.tick();
    expect(requests).toHaveLength(1);
    expect(requests[0]!.zone).toBe("t");
  });

  it("arms a sentinel when the scan root itself is the sentinel", () => {
    const observer = manualObserver();
    document.body.innerHTML = `${LATE}></div>`;
    const el = document.querySelector("div")!;
    const { triggers, requests } = makeTriggers({ observer });
    detach = triggers.install(document);
    triggers.scan(el);
    observer.reveal();
    expect(requests).toHaveLength(1);
    expect(requests[0]!.zone).toBe("late");
  });

  it("polls the URL answered by the pageUrl dep, not the address bar", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, pageUrl: () => "/host/" });
    detach = triggers.install(document);
    triggers.scan(document.body);
    clock.tick();
    expect(requests[0]!.url).toBe(resolved("/host/"));
  });

  it("ignores a hand-written duration literal under the strict grammar", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5s"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    clock.tick();
    expect(requests).toHaveLength(0);
  });

  it("does not arm a second timer on re-scan", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    triggers.scan(document.body);
    expect(clock.pending()).toBe(1);
    expect(clock.intervals).toEqual([5000]);
    clock.tick();
    expect(requests).toHaveLength(1);
    expect(clock.pending()).toBe(1);
  });

  it("_reset stops outstanding pollers", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    triggers._reset();
    clock.tick();
    expect(requests).toHaveLength(0);
  });

  it("_reset drops a sleeping poller that holds no timer to clear", () => {
    const clock = manualPollClock();
    const visibility = manualVisibility();
    visibility.setHidden(true);
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock, visibility });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(clock.pending()).toBe(0);
    triggers._reset();
    clock.setNow(6000);
    visibility.setHidden(false);
    expect(requests).toHaveLength(0);
    expect(clock.pending()).toBe(0);
  });

  it("a tick that outlived _reset returns without re-inserting its group", () => {
    // A no-op clearTimeout models a callback the browser already dequeued, so the
    // orphan tick must find its group gone and die silently.
    const handlers: (() => void)[] = [];
    const clock: Clock = {
      now: () => 0,
      setTimeout: (handler) => handlers.push(handler),
      clearTimeout: () => undefined,
    };
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    triggers._reset();
    handlers[0]!();
    expect(requests).toHaveLength(0);
    expect(handlers).toHaveLength(1);
  });

  it("ignores a zone with a non-positive interval", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="0"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    clock.tick();
    expect(requests).toHaveLength(0);
  });

  it("ignores a sub-second interval under the tag's floor", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="500"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(clock.pending()).toBe(0);
    clock.tick();
    expect(requests).toHaveLength(0);
  });

  it("ignores a non-numeric interval", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="soon"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    clock.tick();
    expect(requests).toHaveLength(0);
  });

  it("ignores an interval above the one-day ceiling", () => {
    const clock = manualPollClock();
    document.body.innerHTML =
      '<div data-next-zone="t" data-next-poll="86400001"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(clock.pending()).toBe(0);
    clock.tick();
    expect(requests).toHaveLength(0);
  });

  it("ignores a polling element without a zone name", () => {
    const clock = manualPollClock();
    document.body.innerHTML = '<div data-next-poll="5000"></div>';
    const { triggers, requests } = makeTriggers({ clock });
    detach = triggers.install(document);
    triggers.scan(document.body);
    clock.tick();
    expect(requests).toHaveLength(0);
  });
});

// The dev chunk's diagnostics, as the triggers read them once the chunk loads.
const DEV = createDiagnostics();

describe("dev attribute validation", () => {
  let detach: () => void;

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  afterEach(() => {
    detach?.();
  });

  it("warns on an out-of-set data-next-defer value in dev", () => {
    document.body.innerHTML = '<div data-next-zone="z" data-next-defer="loaded"></div>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { triggers } = makeTriggers({ diagnostics: () => DEV });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn.mock.calls[0]![0]).toContain('data-next-defer="loaded"');
    expect(warn.mock.calls[0]![0]).toContain("load, visible, manual");
    warn.mockRestore();
  });

  it("warns on an out-of-set data-next-merge value in dev", () => {
    document.body.innerHTML =
      '<a href="/p2/" data-next-merge="add" data-next-target="list">more</a>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { triggers } = makeTriggers({ diagnostics: () => DEV });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn.mock.calls[0]![0]).toContain('data-next-merge="add"');
    expect(warn.mock.calls[0]![0]).toContain("append, prepend");
    warn.mockRestore();
  });

  it("warns on a malformed data-next-poll value in dev", () => {
    document.body.innerHTML = '<div data-next-zone="z" data-next-poll="5s"></div>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { triggers } = makeTriggers({ diagnostics: () => DEV });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn.mock.calls[0]![0]).toContain('data-next-poll="5s"');
    expect(warn.mock.calls[0]![0]).toContain("whole number of milliseconds");
    warn.mockRestore();
  });

  it("warns on a poll interval above the one-day ceiling in dev", () => {
    document.body.innerHTML =
      '<div data-next-zone="z" data-next-poll="86400001"></div>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { triggers } = makeTriggers({ diagnostics: () => DEV });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn.mock.calls[0]![0]).toContain('data-next-poll="86400001"');
    expect(warn.mock.calls[0]![0]).toContain("between 1000 and 86400000");
    warn.mockRestore();
  });

  it("warns on a sub-second poll interval in dev, naming the floor", () => {
    document.body.innerHTML = '<div data-next-zone="z" data-next-poll="500"></div>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { triggers } = makeTriggers({ diagnostics: () => DEV });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn.mock.calls[0]![0]).toContain('data-next-poll="500"');
    expect(warn.mock.calls[0]![0]).toContain("between 1000 and 86400000");
    warn.mockRestore();
  });

  it("warns on a valid poll interval whose element names no zone in dev", () => {
    document.body.innerHTML = '<div data-next-poll="5000"></div>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { triggers } = makeTriggers({ diagnostics: () => DEV });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn.mock.calls[0]![0]).toContain('data-next-poll="5000"');
    expect(warn.mock.calls[0]![0]).toContain("without data-next-zone");
    warn.mockRestore();
  });

  it("warns on a data-next-close value that is not JSON in dev", () => {
    document.body.innerHTML = '<div data-next-zone="z" data-next-close="{done"></div>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { triggers } = makeTriggers({ diagnostics: () => DEV });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn.mock.calls[0]![0]).toContain('data-next-close="{done"');
    expect(warn.mock.calls[0]![0]).toContain("is not JSON");
    warn.mockRestore();
  });

  it("warns when the scan root itself carries the malformed attribute", () => {
    document.body.innerHTML = '<div data-next-zone="z" data-next-defer="loaded"></div>';
    const el = document.querySelector("div")!;
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { triggers } = makeTriggers({ diagnostics: () => DEV });
    detach = triggers.install(document);
    // A replace patch scans the new wrapper element itself, not only descendants.
    triggers.scan(el);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn.mock.calls[0]![0]).toContain('data-next-defer="loaded"');
    warn.mockRestore();
  });

  it("stays silent on recognised values in dev", () => {
    document.body.innerHTML =
      '<div data-next-zone="z" data-next-defer="load"></div>' +
      '<div data-next-zone="v" data-next-defer="visible"></div>' +
      '<div data-next-zone="m" data-next-defer="manual"></div>' +
      '<a href="/p2/" data-next-merge="append" data-next-target="list">more</a>' +
      '<div data-next-zone="p" data-next-poll="5000"></div>' +
      `<div data-next-zone="c" data-next-close='{"id":1}'></div>`;
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { triggers } = makeTriggers({ diagnostics: () => DEV });
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(warn).not.toHaveBeenCalled();
    warn.mockRestore();
  });

  it("stays silent on an out-of-set value when dev is off", () => {
    document.body.innerHTML =
      '<div data-next-zone="z" data-next-defer="loaded"></div>' +
      '<a href="/p2/" data-next-merge="add" data-next-target="list">more</a>' +
      '<div data-next-zone="p" data-next-poll="5s"></div>' +
      '<div data-next-poll="5000"></div>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { triggers } = makeTriggers();
    detach = triggers.install(document);
    triggers.scan(document.body);
    expect(warn).not.toHaveBeenCalled();
    warn.mockRestore();
  });
});

describe("the defer chunk", () => {
  const WRAPPER =
    '<div id="b-1" data-next-boundary="b-1" data-next-token="t" data-next-state="idle" ';

  beforeEach(() => {
    document.head.innerHTML = "";
    document.body.innerHTML = "";
  });

  it("hands the boundaries chunk the observer and re-arm of the triggers", () => {
    const observer = manualObserver();
    const { triggers } = makeTriggers({ observer });
    document.body.innerHTML = `${WRAPPER}data-next-defer="visible"></div>`;
    const send = vi.fn(() => Promise.resolve<End>({ status: "ok" }));
    triggers.watch(document.getElementById("b-1")!, send);
    expect(send).not.toHaveBeenCalled();
    observer.reveal();
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("replaces the watch of an element still waiting, so one entry sends once", () => {
    const observer = viewObserver();
    const { triggers } = makeTriggers({ observer });
    document.body.innerHTML = `${WRAPPER}data-next-defer="visible"></div>`;
    const el = document.getElementById("b-1")!;
    const first = vi.fn(() => Promise.resolve<End>({ status: "ok" }));
    const second = vi.fn(() => Promise.resolve<End>({ status: "ok" }));
    triggers.watch(el, first);
    triggers.watch(el, second);
    expect(observer.margins).toHaveLength(2);
    observer.show();
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
  });

  it("keeps the watch of an element past the end of the one it replaced", async () => {
    const observer = viewObserver();
    const { triggers } = makeTriggers({ observer });
    document.body.innerHTML = `${WRAPPER}data-next-defer="visible"></div>`;
    const el = document.getElementById("b-1")!;
    let end: (outcome: End) => void = () => undefined;
    triggers.watch(el, () => new Promise<End>((resolve) => (end = resolve)));
    observer.show();
    triggers.watch(el, () => undefined);
    end({ status: "ok" });
    await flush();
    expect(observer.live()).toBe(true);
    triggers._reset();
    expect(observer.live()).toBe(false);
  });
});

describe("the observer sweep", () => {
  it("stops the observers of elements that left the document and keeps the rest", () => {
    const stops: string[] = [];
    const observer: IntersectionAdapter = {
      observe: (el) => () => stops.push(el.id),
    };
    const { triggers } = makeTriggers({ observer });
    document.body.innerHTML = `${LATE} id="gone"></div>${LATE} id="kept"></div>`;
    triggers.scan(document.body);
    document.getElementById("gone")!.remove();
    triggers.sweep();
    triggers.sweep();
    expect(stops).toEqual(["gone"]);
    triggers._reset();
    expect(stops).toEqual(["gone", "kept"]);
  });
});

describe("the forms chunk", () => {
  let detach: (() => void) | undefined;

  afterEach(() => {
    detach?.();
    document.head.innerHTML = "";
    window.history.replaceState(null, "", "/");
  });

  it.each([
    ["a filter without a trigger", '<form data-next-target="z"></form>', 1],
    ["a field that names a zone", '<form><input data-next-target="z"></form>', 1],
    ["an ancestor that names a zone", '<p data-next-target="z"></p>', 1],
    ["a validated form", "<form data-next-validate></form>", 1],
    ["a trigger without a zone", '<form data-next-trigger="input"></form>', 0],
    ["an action", '<form data-next-action="u" data-next-target="z"></form>', 0],
    ["a pagination link", '<a data-next-target="z" data-next-merge="append"></a>', 0],
  ])("is asked for by %s as the forms need it", (_name, markup, tags) => {
    const forms = unloaded<FormsFactory>("forms");
    document.body.innerHTML = markup;
    makeTriggers({ forms }).triggers.scan(document.body);
    expect(forms.tags()).toBe(tags);
  });

  it("is fetched once a scan finds a filter and listens once it lands", () => {
    const forms = unloaded<FormsFactory>("forms");
    const { triggers, requests } = makeTriggers({ forms, clock: manualPollClock() });
    detach = triggers.install(document);
    document.body.innerHTML = "<p></p>";
    triggers.scan(document.body);
    expect(forms.tags()).toBe(0);
    document.body.innerHTML =
      '<form data-next-target="z"><input name="q" data-next-trigger="input"></form>';
    triggers.scan(document.body);
    expect(forms.tags()).toBe(1);
    forms.land(createForms);
    triggers.scan(document.body);
    expect(forms.tags()).toBe(1);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    expect(requests).toEqual([
      {
        url: resolved("/?q="),
        zone: "z",
        from: document.querySelector("form"),
        turn: "zone",
      },
    ]);
  });

  it("builds no forms for a triggers instance reset before the chunk lands", () => {
    const forms = unloaded<FormsFactory>("forms");
    const { triggers, requests } = makeTriggers({ forms });
    document.body.innerHTML = '<form data-next-validate><input name="q"></form>';
    triggers.scan(document.body);
    triggers._reset();
    forms.land(createForms);
    detach = triggers.install(document);
    document.querySelector("input")!.dispatchEvent(new Event("blur"));
    expect(requests).toEqual([]);
  });
});

describe("the pending marks of an action form submit", () => {
  const FORM =
    '<form action="/_next/form/u/" data-next-action="u">' +
    '<input name="title" value="x"><button type="submit">Save</button>' +
    '<button type="submit" name="draft">Draft</button></form>';
  let detach: () => void;

  beforeEach(() => {
    document.body.innerHTML = FORM;
  });

  afterEach(() => {
    detach?.();
  });

  const press = (button: HTMLElement | null): boolean =>
    submit(document.querySelector("form")!, button);

  // A fetch held open until the case settles it with the outcome it chooses.
  function held(over: Partial<Pick<TriggerDeps, "locked">> = {}) {
    const requests: Request[] = [];
    const settles: ((outcome?: { status: string }) => void)[] = [];
    const bus: { event: string; detail: Record<string, unknown> }[] = [];
    const { triggers } = makeTriggers({
      fetch: (request) => {
        requests.push(request);
        return new Promise((resolve) => settles.push(resolve as never));
      },
      dispatch: (event, detail) => bus.push({ event, detail }),
      ...over,
    });
    detach = triggers.install(document);
    return { requests, settles, bus };
  }

  it("marks the form and the pressed button until the answer lands", async () => {
    const { settles, bus } = held();
    const form = document.querySelector("form")!;
    const [save, draft] = document.querySelectorAll("button");
    const started: Event[] = [];
    document.addEventListener("partial:submit-start", (e) => started.push(e), {
      once: true,
    });
    press(draft!);
    expect(form.hasAttribute("data-next-pending")).toBe(true);
    expect(form.getAttribute("aria-busy")).toBe("true");
    expect(draft!.hasAttribute("data-next-pending")).toBe(true);
    expect(save!.hasAttribute("data-next-pending")).toBe(false);
    expect((started[0] as CustomEvent).detail).toEqual({ form, submitter: draft });
    settles[0]!({ status: "ok" });
    await vi.waitFor(() => expect(bus).toHaveLength(2));
    expect(form.hasAttribute("data-next-pending")).toBe(false);
    expect(form.hasAttribute("aria-busy")).toBe(false);
    expect(draft!.hasAttribute("data-next-pending")).toBe(false);
    expect(bus).toEqual([
      { event: "partial:submit-start", detail: { form, submitter: draft } },
      {
        event: "partial:submit-end",
        detail: { form, submitter: draft, status: "ok", applied: true },
      },
    ]);
  });

  it.each(["error", "invalid", "dropped"])(
    "clears the pending marks of a submit that settles as %s",
    async (status) => {
      const { settles, bus } = held();
      press(null);
      const form = document.querySelector("form")!;
      expect(form.hasAttribute("data-next-pending")).toBe(true);
      settles[0]!({ status });
      await vi.waitFor(() => expect(bus).toHaveLength(2));
      expect(form.hasAttribute("data-next-pending")).toBe(false);
      expect(form.hasAttribute("aria-busy")).toBe(false);
      expect(bus[1]!.detail).toMatchObject({ form, submitter: null, status });
    },
  );

  it("fires the whole outcome beside the form and its button", async () => {
    const { settles, bus } = held();
    const form = document.querySelector("form")!;
    const outcome: Outcome = {
      status: "error",
      applied: true,
      error: { kind: "http", status: 409, body: "{}" },
      envelope: { version: "v1", ops: [], assets: [], form: null },
      location: "/away/",
      boundaries: ["b"],
    };
    press(null);
    settles[0]!(outcome);
    await vi.waitFor(() => expect(bus).toHaveLength(2));
    expect(bus[1]!.detail).toEqual({ ...outcome, form, submitter: null });
  });

  describe("the error marks", () => {
    const { triggers } = makeTriggers();
    const network: Outcome = {
      status: "error",
      applied: false,
      error: { kind: "network", error: undefined },
    };
    const ok: Outcome = { status: "ok", applied: true };
    const dropped: Outcome = { status: "dropped", applied: false };
    const marks = (): (string | null)[] =>
      ["data-next-state", "data-next-error"].map((name) =>
        document.querySelector("form")!.getAttribute(name),
      );
    const send = (outcome: Outcome) =>
      triggers.pending(document.querySelector("form")!, null, async () => outcome);

    it("outlive a send that was dropped", async () => {
      await send(network);
      await send(dropped);
      expect(marks()).toEqual(["error", "network"]);
    });

    it("stay away from a form whose only send was dropped", async () => {
      await send(dropped);
      expect(marks()).toEqual([null, null]);
    });

    it("mark a form whose send threw", async () => {
      const form = document.querySelector("form")!;
      const thrown = triggers.pending(form, null, () => {
        throw new Error("broken");
      });
      await expect(thrown).rejects.toThrow("broken");
      expect(marks()).toEqual(["error", "error"]);
      expect(form.hasAttribute("data-next-pending")).toBe(false);
    });

    it.each([
      ["a failure and a success", [network, ok], ["error", "network"], [null, null]],
      ["a success and a failure", [ok, network], [null, null], ["error", "network"]],
    ])("follow each of overlapping sends, %s", async (_name, ends, mid, last) => {
      const form = document.querySelector("form")!;
      const settles: (() => void)[] = [];
      const [first, second] = ends.map((outcome) =>
        triggers.pending(
          form,
          null,
          () => new Promise<Outcome>((go) => settles.push(() => go(outcome))),
        ),
      );
      settles[0]!();
      await first;
      expect(marks()).toEqual(mid);
      expect(form.hasAttribute("data-next-pending")).toBe(true);
      settles[1]!();
      await second;
      expect(marks()).toEqual(last);
      expect(form.hasAttribute("data-next-pending")).toBe(false);
    });

    it("belong to one form while another is still sending", async () => {
      document.body.insertAdjacentHTML("beforeend", '<form id="b"></form>');
      const one = document.querySelector("form")!;
      const two = document.querySelector<HTMLFormElement>("#b")!;
      const settles: (() => void)[] = [];
      const [first, second] = [one, two].map((form) =>
        triggers.pending(
          form,
          null,
          () => new Promise<Outcome>((go) => settles.push(() => go(ok))),
        ),
      );
      settles[0]!();
      await first;
      expect(one.hasAttribute("data-next-pending")).toBe(false);
      expect(one.hasAttribute("aria-busy")).toBe(false);
      expect(two.hasAttribute("data-next-pending")).toBe(true);
      settles[1]!();
      await second;
      expect(two.hasAttribute("data-next-pending")).toBe(false);
    });

    it("leave the state of a boundary that never failed alone", async () => {
      const form = document.querySelector("form")!;
      form.setAttribute("data-next-boundary", "b");
      form.setAttribute("data-next-state", "pending");
      await send(ok);
      expect(marks()).toEqual(["pending", null]);
    });

    it("give a form that is the root of a boundary its ready state back", async () => {
      const form = document.querySelector("form")!;
      form.setAttribute("data-next-boundary", "b");
      form.setAttribute("data-next-state", "ready");
      await send(ok);
      expect(marks()).toEqual(["ready", null]);
      await send(network);
      expect(marks()).toEqual(["error", "network"]);
      await send(ok);
      expect(marks()).toEqual(["ready", null]);
    });
  });

  it("drops a press while the lock of its request is taken, marking nothing", async () => {
    const taken: Request[] = [];
    let busy = false;
    const { requests, settles, bus } = held({
      locked: (request) => {
        taken.push(request);
        return busy;
      },
    });
    const button = document.querySelector("button")!;
    press(button);
    busy = true;
    press(button);
    expect(requests).toHaveLength(1);
    expect(bus).toHaveLength(1);
    expect(taken).toMatchObject([{ uid: "u" }, { uid: "u" }]);
    busy = false;
    settles[0]!({ status: "ok" });
    await vi.waitFor(() => expect(bus).toHaveLength(2));
    press(button);
    expect(requests).toHaveLength(2);
    expect(button.hasAttribute("data-next-pending")).toBe(true);
  });

  it("sends every press when it is handed no lock to ask", () => {
    const { requests, bus } = held();
    const button = document.querySelector("button")!;
    press(button);
    press(button);
    expect(requests).toHaveLength(2);
    expect(bus).toHaveLength(2);
  });

  it("keeps the form marked until the last of overlapping sends settles", async () => {
    const { triggers } = makeTriggers();
    const form = document.querySelector("form")!;
    const ends: (() => void)[] = [];
    const send = (): Promise<Outcome> =>
      new Promise((resolve) =>
        ends.push(() => resolve({ status: "ok", applied: true })),
      );
    const first = triggers.pending(form, null, send);
    const second = triggers.pending(form, null, send);
    ends[0]!();
    await first;
    expect(form.hasAttribute("data-next-pending")).toBe(true);
    ends[1]!();
    await expect(second).resolves.toEqual({ status: "ok", applied: true });
    expect(form.hasAttribute("data-next-pending")).toBe(false);
  });

  it("leaves aria-busy to a request that still holds the form", async () => {
    const { triggers } = makeTriggers();
    const form = document.querySelector("form")!;
    const release = markBusy([form]);
    await triggers.pending(form, null, async () => ({ status: "ok", applied: true }));
    expect(form.getAttribute("aria-busy")).toBe("true");
    release();
    expect(form.hasAttribute("aria-busy")).toBe(false);
  });

  it("keeps aria-busy on a form a released hold leaves pending", async () => {
    const { triggers } = makeTriggers();
    const form = document.querySelector("form")!;
    let end: () => void = () => undefined;
    const sent = triggers.pending(
      form,
      null,
      () =>
        new Promise(
          (resolve) => (end = () => resolve({ status: "ok", applied: true })),
        ),
    );
    markBusy([form])();
    expect(form.getAttribute("aria-busy")).toBe("true");
    end();
    await sent;
    expect(form.hasAttribute("aria-busy")).toBe(false);
  });

  it("keeps the marks off the bus when no dispatch is wired", async () => {
    const { triggers } = makeTriggers();
    detach = triggers.install(document);
    const ended: Event[] = [];
    document.addEventListener("partial:submit-end", (e) => ended.push(e), {
      once: true,
    });
    press(null);
    await vi.waitFor(() => expect(ended).toHaveLength(1));
    expect(document.querySelector("form")!.hasAttribute("data-next-pending")).toBe(
      false,
    );
  });
});
