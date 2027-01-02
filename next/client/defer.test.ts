import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defaultClock } from "./adapters";
import type { BeforeApply, Landed } from "./apply";
import { createDefer } from "./defer";
import type { DeferHost } from "./defer";
import type { Handlers } from "./kernel";
import type { SessionStore } from "./leave";
import type { Diagnostics } from "./protocol";
import { matching, put, verdictOf } from "./protocol";
import { now } from "./state";
import { createReload } from "./reload";
import { createRouter } from "./router";
import type { Router } from "./router";
import {
  HTML,
  applierOf,
  chunkModules,
  flush,
  leavesOf,
  livePage,
  memorySession,
  orderOf,
  pagesOf,
  playedTransport,
  resolved,
  restoreTimers,
  triggersOf,
  zoneHtml,
  zoneOp,
} from "./test-doubles";
import type { HeldRequest, LivePage } from "./test-doubles";
import { traverse } from "./testing/session";
import type { Sent, Triggers, Watch } from "./triggers";
import { waitOut } from "./wire";
import type { Outcome, WireRequest } from "./wire";

const OK: Outcome = { status: "ok", applied: true };
const DROPPED: Outcome = { status: "dropped", applied: false };
const NETWORK: Outcome = {
  status: "error",
  applied: false,
  error: { kind: "network", error: new Error("offline") },
};
const LEFT = "next:left";
const LOAD = 'data-next-defer="load"';
const MANUAL = 'data-next-defer="manual"';
const FETCH = "<button data-next-fetch>Load</button>";
const RETRY = "<button data-next-retry>Retry</button>";
const OTHER = '<input id="other">';

function failure(status: number): Outcome {
  return { status: "error", applied: false, error: { kind: "http", status, body: "" } };
}

let controller: AbortController;
// The overload window the wire reports open, in ms, and the backoff of a retry.
let overload: number;
const RETRY_MS = 1000;
const heldBack = (attempt = 0): number => Math.max(overload, attempt * RETRY_MS);

beforeEach(() => {
  controller = new AbortController();
  overload = 0;
  vi.useFakeTimers();
  sessionStorage.clear();
  history.replaceState(null, "", "/list/?q=1");
  document.head.innerHTML = "";
  document.body.innerHTML = "";
});

afterEach(() => {
  controller.abort();
  restoreTimers();
});

async function drain(): Promise<void> {
  for (let i = 0; i < 10; i++) await Promise.resolve();
}

function settle(zones: string[], status = "ok"): void {
  document.dispatchEvent(
    new CustomEvent("partial:settled", { detail: { zones, boundaries: [], status } }),
  );
}

function byId(id: string): HTMLElement {
  return document.getElementById(id)!;
}

function wrapper(
  id: string,
  attrs = "",
  body = `<p>loading ${id}</p>`,
  state = "idle",
): string {
  return (
    `<div id="${id}" data-next-boundary="${id}" data-next-boundary-key="k-${id}" ` +
    `data-next-token="tok-${id}" data-next-state="${state}" ${attrs}>${body}</div>`
  );
}

function ready(id: string, attrs = "", body = "<p>content</p> tail"): string {
  return (
    `<div id="${id}" data-next-boundary="${id}" data-next-boundary-key="k-${id}" ` +
    `data-next-state="ready" ${attrs}>${body}</div>`
  );
}

function incomplete(id: string, token?: string): string {
  const carried = token === undefined ? "" : `data-next-token="${token}"`;
  return (
    `<div id="${id}" data-next-boundary="${id}" ${carried} ` +
    'data-next-state="error" data-next-error="incomplete"></div>'
  );
}

// A harness is one page, and a second one over the same session is the page after it.
function harness(
  answer: (request: WireRequest) => Outcome = () => OK,
  diagnostics?: Diagnostics,
  session: SessionStore = memorySession(),
  watch?: Watch,
) {
  const requests: WireRequest[] = [];
  const aborted: string[] = [];
  const watched: [Element, () => Sent][] = [];
  const mounts: [string, (el: Element) => void][] = [];
  const reload = vi.fn();
  const served: Partial<Handlers> = {};
  const hooks = {
    before: [] as ((detail: BeforeApply) => void)[],
    ops: [] as ((targets: readonly Element[], page: boolean) => Landed | void)[],
    applied: [],
  };
  const partial = {
    fetch: (request: WireRequest) => {
      requests.push(request);
      return Promise.resolve(answer(request));
    },
    onMount: (selector: string, callback: (el: Element) => void) => {
      mounts.push([selector, callback]);
      return () => undefined;
    },
  } as unknown as DeferHost["partial"];
  const leaves = leavesOf({ reload, session });
  const order = orderOf();
  const left = createDefer(
    {
      pages: pagesOf(),
      partial,
      serve: (name, handler) => void Object.assign(served, { [name]: handler }),
      hook: (phase, _order, run) => void (hooks[phase] as unknown[]).push(run),
      watch: watch ?? ((target, send) => void watched.push([target, send])),
      diagnostics: () => diagnostics,
      abort: (key) => void aborted.push(key),
      leave: (href) => leaves.leave(href),
      once: (...load) => leaves.once(...load),
      calm: (...wait) => waitOut(defaultClock(), heldBack, ...wait),
      now,
      order: () => order,
      verdict: verdictOf,
    },
    { signal: controller.signal },
  );
  const applier = applierOf({ hooks });
  return {
    left,
    partial,
    requests,
    aborted,
    watched,
    reload,
    applier,
    fetch: (target: Element | WireRequest) =>
      target instanceof Element ? served.fetch!(target) : partial.fetch(target),
    scan: (root: ParentNode = document) => {
      for (const [selector, callback] of mounts)
        for (const el of matching(root, selector)) callback(el);
    },
  };
}

describe("client-trip triggers", () => {
  it("fetches each load wrapper in a request of its own once it mounts", async () => {
    document.body.innerHTML = wrapper("b-1", LOAD) + wrapper("b-2", LOAD);
    const h = harness();
    h.scan();
    await drain();
    expect(h.requests).toHaveLength(2);
    expect(h.requests[0]).toEqual({
      url: resolved("/list/?q=1"),
      headers: { "X-Next-Zone": "b-1", "X-Next-Boundary": "tok-b-1" },
      queue: "b-1",
      boundaries: [byId("b-1")],
      from: byId("b-1"),
    });
    expect(h.requests[1]!.boundaries).toEqual([byId("b-2")]);
    expect(h.requests[1]!.from).toBe(byId("b-2"));
    h.scan();
    await drain();
    expect(h.requests).toHaveLength(2);
  });

  it("holds load wrappers until the document is ready", async () => {
    vi.spyOn(document, "readyState", "get").mockReturnValue("loading");
    document.body.innerHTML = wrapper("b-1", LOAD);
    const h = harness();
    h.scan();
    await drain();
    expect(h.requests).toEqual([]);
    document.dispatchEvent(new Event("DOMContentLoaded"));
    await drain();
    expect(h.requests).toHaveLength(1);
  });

  it.each(["documentElement", "body"] as const)(
    "fetches load wrappers at once on a page streamed with the mark on %s",
    async (root) => {
      vi.spyOn(document, "readyState", "get").mockReturnValue("loading");
      document[root].setAttribute("data-next-streamed", "");
      document.body.innerHTML = wrapper("b-1", LOAD);
      const h = harness();
      h.scan();
      await drain();
      document.body.insertAdjacentHTML("beforeend", wrapper("b-2", LOAD));
      h.scan();
      await drain();
      document.documentElement.removeAttribute("data-next-streamed");
      document.body.removeAttribute("data-next-streamed");
      expect(h.requests.map((request) => request.queue)).toEqual(["b-1", "b-2"]);
    },
  );

  it("registers only for idle wrappers, so one in another state is left alone", async () => {
    document.body.innerHTML = wrapper("b-1", LOAD, "", "error");
    const h = harness();
    h.scan();
    await drain();
    expect(h.requests).toEqual([]);
  });

  it("hands a visible wrapper to the observer, one request per send", async () => {
    document.body.innerHTML = wrapper("b-1", 'data-next-defer="visible"');
    const h = harness();
    h.scan();
    expect(h.requests).toEqual([]);
    const [target, send] = h.watched[0]!;
    expect(target).toBe(byId("b-1"));
    await expect(send()).resolves.toEqual(OK);
    expect(h.requests).toHaveLength(1);
  });

  describe("a visible wrapper in view", () => {
    let view: (visible: boolean) => void;
    let triggers: Triggers;

    // The page of one wrapper over the watch of the triggers, each answer as given.
    async function show(answer: () => Outcome): Promise<WireRequest[]> {
      document.body.innerHTML = wrapper("b-1", 'data-next-defer="visible"');
      triggers = triggersOf({
        fetch: () => undefined,
        abort: () => undefined,
        backoff: (attempt) => heldBack(attempt),
        zones: chunkModules.zones,
        observer: {
          observe(_el, onView) {
            view = onView;
            return () => undefined;
          },
        },
      });
      const fail = (): Outcome => {
        put(byId("b-1"), "error", "error");
        return answer();
      };
      const h = harness(fail, undefined, undefined, triggers.watch);
      h.scan();
      view(true);
      await drain();
      return h.requests;
    }

    const pass = async (ms: number): Promise<void> => {
      vi.advanceTimersByTime(ms);
      await drain();
    };

    it.each<[string, Outcome]>([
      ["a 429", failure(429)],
      ["a 500", failure(500)],
      ["a lost connection", NETWORK],
    ])("is fetched again after %s, later each time", async (_name, outcome) => {
      const requests = await show(() => outcome);
      await pass(RETRY_MS - 1);
      view(false);
      view(true);
      expect(requests).toHaveLength(1);
      await pass(1);
      expect(requests).toHaveLength(2);
      await pass(2 * RETRY_MS - 1);
      expect(requests).toHaveLength(2);
      await pass(1);
      expect(requests).toHaveLength(3);
    });

    it("waits out an overload window another answer opened meanwhile", async () => {
      const requests = await show(() => failure(503));
      overload = 3000;
      await pass(RETRY_MS);
      overload = 0;
      await pass(2999);
      expect(requests).toHaveLength(1);
      await pass(1);
      expect(requests).toHaveLength(2);
    });

    it.each([
      ["another request filled it", () => put(byId("b-1"), "ready", null)],
      ["it left the page", () => byId("b-1").remove()],
      ["the runtime reset", () => triggers._reset()],
    ])("is let go once %s", async (_name, end) => {
      const requests = await show(() => failure(503));
      end();
      await pass(100 * RETRY_MS);
      expect(requests).toHaveLength(1);
    });

    const envelope = { version: "", ops: [], assets: [], form: null };
    it.each<[string, Outcome]>([
      ["a refusal", failure(404)],
      ["an envelope of an overload", { ...failure(429), envelope }],
      ["a newer request in its place", DROPPED],
    ])("is let go after %s", async (_name, outcome) => {
      const requests = await show(() => outcome);
      await pass(100 * RETRY_MS);
      expect(requests).toHaveLength(1);
    });
  });

  it("activates a wrapper again once a morph reuses its element for a new token", async () => {
    document.body.innerHTML =
      wrapper("b-1", 'data-next-defer="visible"') + wrapper("b-2", LOAD);
    const h = harness();
    h.scan();
    await drain();
    h.scan();
    await drain();
    expect(h.watched).toHaveLength(1);
    expect(h.requests).toHaveLength(1);
    const [seen, loaded] = [byId("b-1"), byId("b-2")];
    seen.id = "b-3";
    seen.setAttribute("data-next-token", "tok-b-3");
    loaded.setAttribute("data-next-token", "tok-b-4");
    h.scan();
    await drain();
    expect(h.watched.map(([target]) => target)).toEqual([seen, seen]);
    await h.watched[1]![1]();
    expect(h.requests.map((request) => request.headers)).toEqual([
      { "X-Next-Zone": "b-2", "X-Next-Boundary": "tok-b-2" },
      { "X-Next-Zone": "b-2", "X-Next-Boundary": "tok-b-4" },
      { "X-Next-Zone": "b-3", "X-Next-Boundary": "tok-b-3" },
    ]);
  });

  it.each<[string, string[]]>([
    ["once it was answered", []],
    ["over the request of its previous id", ["b-1"]],
  ])("loads a reused wrapper again %s", async (_name, aborted) => {
    document.body.innerHTML = wrapper("b-1", LOAD);
    const h = harness();
    h.scan();
    if (!aborted.length) await drain();
    byId("b-1").id = "b-2";
    h.scan();
    await drain();
    h.scan();
    await drain();
    expect(h.requests.map(({ headers, queue }) => [headers, queue])).toEqual([
      [{ "X-Next-Zone": "b-1", "X-Next-Boundary": "tok-b-1" }, "b-1"],
      [{ "X-Next-Zone": "b-2", "X-Next-Boundary": "tok-b-1" }, "b-2"],
    ]);
    expect(h.aborted).toEqual(aborted);
  });

  it("watches a reused visible wrapper anew under its new id", () => {
    document.body.innerHTML = wrapper("b-1", 'data-next-defer="visible"');
    const h = harness();
    h.scan();
    h.scan();
    expect(h.watched).toHaveLength(1);
    byId("b-1").id = "b-2";
    h.scan();
    expect(h.watched).toHaveLength(2);
  });

  it("loads a manual wrapper from a fetch control inside its loading content", async () => {
    document.body.innerHTML = wrapper(
      "b-1",
      MANUAL,
      '<button data-next-fetch>Load</button><a href="/elsewhere/" data-next-fetch>Load</a>',
    );
    const h = harness();
    h.scan();
    await drain();
    expect(h.requests).toEqual([]);
    const click = new MouseEvent("click", { bubbles: true, cancelable: true });
    document.querySelector("button")!.dispatchEvent(click);
    const follow = new MouseEvent("click", { bubbles: true, cancelable: true });
    document.querySelector("a")!.dispatchEvent(follow);
    await drain();
    expect([click.defaultPrevented, follow.defaultPrevented]).toEqual([true, true]);
    expect(h.requests.map((request) => request.queue)).toEqual(["b-1", "b-1"]);
    expect(h.aborted).toEqual([]);
  });

  it("ignores a fetch control outside a wrapper and clicks on anything else", async () => {
    document.body.innerHTML = "<button data-next-fetch>Load</button><p>text</p>";
    const h = harness();
    const click = new MouseEvent("click", { bubbles: true, cancelable: true });
    document.querySelector("button")!.dispatchEvent(click);
    document.querySelector("p")!.click();
    document.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await drain();
    expect(click.defaultPrevented).toBe(false);
    expect(h.requests).toEqual([]);
  });

  it("ignores a click whose target is a text node", async () => {
    document.body.innerHTML = wrapper("b-1", MANUAL, FETCH);
    const h = harness();
    const click = new MouseEvent("click", { bubbles: true, cancelable: true });
    document.querySelector("button")!.firstChild!.dispatchEvent(click);
    await drain();
    expect(click.defaultPrevented).toBe(false);
    expect(h.requests).toEqual([]);
  });

  it("routes an element passed to fetch and passes a request through", async () => {
    document.body.innerHTML =
      wrapper("b-1", MANUAL) +
      '<section data-next-zone="z"></section><p id="plain"></p>';
    const h = harness();
    await h.fetch(byId("b-1"));
    await h.fetch(document.querySelector("section")!);
    await expect(h.fetch(byId("plain"))).resolves.toEqual(DROPPED);
    await h.fetch({ url: resolved("/other/"), zone: "z" });
    const sent = h.requests.map((r) => [r.url, r.zone, r.queue]);
    expect(sent).toEqual([
      [resolved("/list/?q=1"), undefined, "b-1"],
      [resolved("/list/?q=1"), "z", undefined],
      [resolved("/other/"), "z", undefined],
    ]);
  });
});

describe("boundary tokens", () => {
  it.each(["body:_nb", "body"])("posts the token of a %s carrier", async (place) => {
    document.body.innerHTML = wrapper("b-1", `data-next-carrier="${place}"`);
    const h = harness();
    await h.fetch(byId("b-1"));
    const [sent] = h.requests;
    expect(sent).toMatchObject({
      url: resolved("/list/?q=1"),
      method: "POST",
      abortable: true,
    });
    expect(sent!.headers).toEqual({ "X-Next-Zone": "b-1" });
    expect((sent!.body as URLSearchParams).toString()).toBe("_nb=tok-b-1");
  });

  it("reloads nothing on an expired token when the session store keeps nothing", async () => {
    document.body.innerHTML = wrapper("b-1");
    const h = harness(() => failure(409), undefined, {
      get: () => null,
      set: () => undefined,
    });
    await h.fetch(byId("b-1"));
    expect(h.reload).not.toHaveBeenCalled();
    expect(h.requests).toHaveLength(1);
  });

  it.each([
    ["a posted token", "body:_nb"],
    ["a header token", "header:X-Next-Boundary"],
  ])("reloads the page itself once on a 409 to %s", async (_name, carrier) => {
    document.body.innerHTML = wrapper("b-1", `data-next-carrier="${carrier}"`);
    const session = memorySession();
    const h = harness(() => failure(409), undefined, session);
    await h.fetch(byId("b-1"));
    expect(h.requests[0]!.url).toBe(resolved("/list/?q=1"));
    expect(h.reload).toHaveBeenCalledTimes(1);
    expect(session.get(LEFT)).toBe(`1\n0\n${location.href}`);
    const reloaded = harness(() => failure(409), undefined, session);
    await reloaded.fetch(byId("b-1"));
    expect(reloaded.reload).not.toHaveBeenCalled();
    expect(location.pathname + location.search).toBe("/list/?q=1");
  });

  it("loads the document of a layer once, as the next one is at its address", async () => {
    vi.useRealTimers();
    const session = memorySession();
    // The boundary refused on a page that loaded at the address of the bar.
    const refused = async (layered: boolean): Promise<string[]> => {
      const page = livePage({ session });
      createDefer(page.kernel, { signal: controller.signal });
      page.show(layered ? "" : wrapper("b-1"));
      if (layered) {
        void page.partial.layers.open(null, "/item/", "sheet");
        await flush();
        await page.last().answer(zoneOp("sheet", wrapper("b-1")));
      }
      void page.partial.fetch(byId("b-1"));
      await flush();
      await page.last().reply(409, "", HTML);
      page.partial._reset();
      return page.loads;
    };
    expect(await refused(true)).toEqual(["reload"]);
    history.replaceState(null, "", "/item/");
    expect(await refused(false)).toEqual([]);
  });

  it("marks a refused boundary forbidden and leaves other failures to the core", async () => {
    document.body.innerHTML = wrapper("b-1") + wrapper("b-2");
    const outcomes = [failure(403), failure(500)];
    const h = harness(() => outcomes.shift()!);
    await h.fetch(byId("b-1"));
    await h.fetch(byId("b-2"));
    expect(byId("b-1").getAttribute("data-next-error")).toBe("forbidden");
    expect(byId("b-2").hasAttribute("data-next-error")).toBe(false);
    expect(h.reload).not.toHaveBeenCalled();
  });

  it.each([403, 409])("keeps what the envelope of a %i brought", async (status) => {
    document.body.innerHTML = wrapper("b-1", LOAD);
    const envelope = { version: "v1", ops: [], assets: [], form: null };
    const h = harness(() => ({ ...failure(status), applied: true, envelope }));
    h.scan();
    await drain();
    expect(h.requests).toHaveLength(1);
    expect(h.reload).not.toHaveBeenCalled();
    expect(byId("b-1").hasAttribute("data-next-error")).toBe(false);
  });

  it("reloads the page once for a refused automatic load, then shows the refusal", async () => {
    const page = wrapper("b-1", LOAD) + wrapper("b-2", 'data-next-defer="visible"');
    document.body.innerHTML = page;
    const session = memorySession();
    const h = harness(() => failure(403), undefined, session);
    h.scan();
    await drain();
    expect(h.reload).toHaveBeenCalledTimes(1);
    expect(byId("b-1").hasAttribute("data-next-error")).toBe(false);
    document.body.innerHTML = page;
    const reloaded = harness(() => failure(403), undefined, session);
    reloaded.scan();
    await drain();
    await reloaded.watched[0]![1]();
    expect(reloaded.reload).not.toHaveBeenCalled();
    for (const id of ["b-1", "b-2"])
      expect(byId(id).getAttribute("data-next-error")).toBe("forbidden");
  });

  it("reloads for a refused automatic load on a page another address produced", async () => {
    document.body.innerHTML = wrapper("b-1", LOAD);
    const session = memorySession();
    session.set(LEFT, `1\n0\n${location.origin}/login/`);
    const h = harness(() => failure(403), undefined, session);
    h.scan();
    await drain();
    expect(h.reload).toHaveBeenCalledTimes(1);
    expect(byId("b-1").hasAttribute("data-next-error")).toBe(false);
  });

  it("shows a refused manual load or retry without reloading the page", async () => {
    document.body.innerHTML =
      wrapper("b-1", MANUAL, FETCH) + wrapper("b-2", "", RETRY, "error");
    const h = harness(() => failure(403));
    h.scan();
    document.querySelector<HTMLElement>("[data-next-fetch]")!.click();
    document.querySelector<HTMLElement>("[data-next-retry]")!.click();
    await drain();
    expect(h.requests).toHaveLength(2);
    expect(h.reload).not.toHaveBeenCalled();
    for (const id of ["b-1", "b-2"])
      expect(byId(id).getAttribute("data-next-error")).toBe("forbidden");
  });

  it("stores the kind and the retry token an applied op carries on its wrapper", () => {
    document.body.innerHTML = wrapper("b-1") + wrapper("b-2") + wrapper("b-3");
    const h = harness();
    const b1 = { boundary: "b-1" };
    h.applier.apply({
      version: "",
      ops: [
        { op: "morph", target: b1, s: "error", k: "timeout", token: "n1" },
        { op: "morph", target: { boundary: "b-2" }, s: "error", token: "n2" },
        { op: "morph", target: { boundary: "b-3" }, s: "ready" },
        { op: "morph", target: { zone: "z" } },
        { op: "morph", target: { boundary: "gone" }, token: "x" },
        { op: "event", name: "told" },
      ],
    });
    const read = (id: string) =>
      ["data-next-error", "data-next-token"].map((name) => byId(id).getAttribute(name));
    expect(read("b-1")).toEqual(["timeout", "n1"]);
    expect(read("b-2")).toEqual(["error", "n2"]);
    expect(read("b-3")).toEqual([null, "tok-b-3"]);
  });

  it("marks the wrapper a reload morphed ready or failed by the state its op carries", () => {
    document.body.innerHTML = wrapper("b-1") + wrapper("b-2") + wrapper("b-3");
    const { applier } = harness();
    applier.apply({
      version: "",
      ops: [
        { op: "morph", target: { boundary: "b-1" }, html: "<p>one</p>", s: "ready" },
        {
          op: "morph",
          target: { boundary: "b-2" },
          html: "<p>failed</p>",
          s: "error",
          k: "timeout",
          token: "n2",
        },
        { op: "morph", target: { boundary: "b-3" }, html: "<p>three</p>" },
      ],
    });
    const read = (id: string) =>
      ["data-next-state", "data-next-error", "data-next-token"].map((name) =>
        byId(id).getAttribute(name),
      );
    expect(byId("b-1").innerHTML).toBe("<p>one</p>");
    expect(read("b-1")).toEqual(["ready", null, "tok-b-1"]);
    expect(read("b-2")).toEqual(["error", "timeout", "n2"]);
    expect(read("b-3")).toEqual(["idle", null, "tok-b-3"]);
  });

  it("finds an adopted root by its id once a reload changed its tag", () => {
    document.body.innerHTML =
      '<div id="b-1" data-next-boundary="b-1" data-next-adopted data-next-token="t" ' +
      'data-next-state="loading"><i>wait</i></div>';
    const { applier } = harness();
    applier.apply({
      version: "",
      ops: [
        {
          op: "morph",
          target: { boundary: "b-1" },
          html: '<article class="card">done</article>',
          s: "ready",
          token: "n1",
        },
      ],
    });
    const root = byId("b-1");
    expect(root.tagName).toBe("ARTICLE");
    expect(root.getAttribute("class")).toBe("card");
    expect(root.getAttribute("data-next-state")).toBe("ready");
    expect(root.getAttribute("data-next-token")).toBe("n1");
    expect(root.hasAttribute("data-next-adopted")).toBe(true);
  });

  it("hands the adopted root over parsed once, a leading newline kept", () => {
    document.body.innerHTML =
      '<div id="b-1" data-next-boundary="b-1" data-next-adopted data-next-token="t" ' +
      'data-next-state="loading"><i>wait</i></div>';
    const { applier } = harness();
    applier.apply({
      version: "",
      ops: [
        {
          op: "morph",
          target: { boundary: "b-1" },
          html: "<section><textarea>\n\nfoo</textarea></section>",
          s: "ready",
        },
      ],
    });
    expect(byId("b-1").tagName).toBe("SECTION");
    expect(byId("b-1").querySelector("textarea")!.value).toBe("\nfoo");
  });

  it("carries the boundary attributes onto a morph alone, and only an element", () => {
    document.body.innerHTML =
      '<div id="b-1" data-next-boundary="b-1" data-next-adopted><i>wait</i></div>' +
      '<div id="b-2" data-next-boundary="b-2" data-next-adopted><i>wait</i></div>' +
      '<div id="b-3" class="kept" data-next-boundary="b-3" data-next-adopted></div>';
    const { applier } = harness();
    applier.apply({
      version: "",
      ops: [
        { op: "morph", target: { boundary: "b-1" }, html: "text only" },
        { op: "replace", target: { boundary: "b-2" }, html: "<p>swapped</p>" },
        { op: "morph", target: { boundary: "b-3" }, html: '<div class="own">x</div>' },
      ],
    });
    expect(byId("b-1").innerHTML).toBe("<i>wait</i>");
    expect(document.getElementById("b-2")).toBeNull();
    expect(document.querySelector("p")!.attributes).toHaveLength(0);
    expect(byId("b-3").getAttribute("class")).toBe("own");
  });

  it("keeps a boundary attribute the root names itself and passes a bare morph by", () => {
    document.body.innerHTML =
      '<div id="b-1" data-next-boundary="b-1" data-next-adopted data-next-state="loading">' +
      "<i>wait</i></div>" +
      '<div id="b-2" data-next-boundary="b-2" data-next-adopted><i>wait</i></div>';
    const { applier } = harness();
    applier.apply({
      version: "",
      ops: [
        {
          op: "morph",
          target: { boundary: "b-1" },
          html: '<div data-next-state="error">failed</div>',
        },
        { op: "morph", target: { boundary: "b-2" } },
      ],
    });
    expect(byId("b-1").getAttribute("data-next-state")).toBe("error");
    expect(byId("b-1").getAttribute("data-next-boundary")).toBe("b-1");
    expect(byId("b-2").innerHTML).toBe("<i>wait</i>");
  });
});

describe("a refused token", () => {
  const refused = (status: number, body: string) => (): Outcome => ({
    status: "error",
    applied: false,
    error: { kind: "http", status, body },
  });

  it("hands the reason a DEBUG server gives to the dev diagnostics", async () => {
    document.body.innerHTML = wrapper("b-1", MANUAL) + wrapper("b-2", MANUAL);
    const rejected = vi.fn<Diagnostics["rejected"]>();
    const dev = { rejected } as unknown as Diagnostics;
    const h = harness(refused(403, "refused\nthe token expired\n"), dev);
    await h.fetch(byId("b-1"));
    expect(rejected).toHaveBeenCalledWith(byId("b-1"), "refused\nthe token expired");
    const quiet = harness(refused(409, ""), dev);
    await quiet.fetch(byId("b-2"));
    expect(rejected).toHaveBeenCalledTimes(1);
  });

  it("explains nothing outside the dev channel", async () => {
    document.body.innerHTML = wrapper("b-1", MANUAL);
    const h = harness(refused(403, "refused\n"));
    await expect(h.fetch(byId("b-1"))).resolves.toMatchObject({ status: "error" });
    expect(byId("b-1").hasAttribute("data-next-error-detail")).toBe(false);
  });
});

describe("retry", () => {
  it("reloads the enclosing wrapper that carries a token", async () => {
    document.body.innerHTML =
      '<div data-next-zone="z">' + wrapper("b-1", "", RETRY, "error") + "</div>";
    const h = harness();
    const click = new MouseEvent("click", { bubbles: true, cancelable: true });
    document.querySelector("button")!.dispatchEvent(click);
    await drain();
    expect(click.defaultPrevented).toBe(true);
    expect(h.requests.map((request) => request.boundaries)).toEqual([[byId("b-1")]]);
  });

  it("reloads the outer wrapper when only that one carries a token", async () => {
    document.body.innerHTML = wrapper("b-1", "", ready("b-2", "", RETRY));
    const h = harness();
    document.querySelector("button")!.click();
    await drain();
    expect(h.requests.map((request) => request.boundaries)).toEqual([[byId("b-1")]]);
    expect(h.reload).not.toHaveBeenCalled();
  });

  it("reloads a zone inside the outer wrapper before the wrapper itself", async () => {
    const zone = `<div data-next-zone="z">${ready("b-2", "", RETRY)}</div>`;
    document.body.innerHTML = wrapper("b-1", "", zone);
    const h = harness();
    document.querySelector("button")!.click();
    await drain();
    expect(h.requests.map((request) => request.zone)).toEqual(["z"]);
  });

  it("reloads the nearest zone when the wrapper has no token", async () => {
    const retrying = ready("b-1", "", RETRY);
    document.body.innerHTML = `<div data-next-zone="z">${retrying}</div>`;
    const h = harness();
    document.querySelector("button")!.click();
    await drain();
    const zone = document.querySelector("[data-next-zone]")!;
    expect(h.requests).toEqual([
      { url: resolved("/list/?q=1"), zone: "z", turn: "zone", from: zone },
    ]);
    expect(h.requests[0]!.from).toBe(zone);
  });

  it("reloads the page when nothing smaller can be addressed", async () => {
    document.body.innerHTML =
      ready("b-1", "", RETRY) + '<a href="/elsewhere/" data-next-retry>Retry</a>';
    const h = harness();
    document.querySelector("button")!.click();
    document.querySelector("a")!.click();
    await drain();
    expect(h.reload).toHaveBeenCalledTimes(2);
    expect(h.requests).toEqual([]);
  });
});

describe("focus after a swap", () => {
  it("moves focus to the wrapper when the reply removed the focused control", async () => {
    document.body.innerHTML = wrapper("b-1", MANUAL, FETCH) + OTHER;
    const h = harness(() => {
      byId("b-1").innerHTML = "<p>done</p>";
      return OK;
    });
    const button = document.querySelector("button")!;
    button.focus();
    button.click();
    await drain();
    expect(h.requests).toHaveLength(1);
    expect(document.activeElement).toBe(byId("b-1"));
    expect(byId("b-1").getAttribute("tabindex")).toBe("-1");
    byId("other").focus();
    expect(byId("b-1").hasAttribute("tabindex")).toBe(false);
  });

  it("keeps a tabindex the wrapper already had", async () => {
    document.body.innerHTML = wrapper("b-1", 'tabindex="0"', FETCH) + OTHER;
    harness(() => {
      byId("b-1").innerHTML = "<p>done</p>";
      return OK;
    });
    const button = document.querySelector("button")!;
    button.focus();
    button.click();
    await drain();
    expect(document.activeElement).toBe(byId("b-1"));
    byId("other").focus();
    expect(byId("b-1").getAttribute("tabindex")).toBe("0");
  });

  it("moves focus to a zone without an id", async () => {
    document.body.innerHTML = `<section data-next-zone="z">${RETRY}</section>`;
    const zone = document.querySelector("section")!;
    harness(() => {
      zone.innerHTML = "<p>done</p>";
      return OK;
    });
    const button = document.querySelector("button")!;
    button.focus();
    button.click();
    await drain();
    expect(document.activeElement).toBe(zone);
  });

  it("leaves focus that was outside the swapped element alone", async () => {
    document.body.innerHTML = wrapper("b-1", "", FETCH) + OTHER;
    harness(() => {
      byId("b-1").innerHTML = "<p>done</p>";
      return OK;
    });
    byId("other").focus();
    document.querySelector("button")!.click();
    await drain();
    expect(document.activeElement).toBe(byId("other"));
    expect(byId("b-1").hasAttribute("tabindex")).toBe(false);
  });
});

describe("incomplete boundaries", () => {
  it("re-requests each incomplete boundary once after the backoff of the wire", async () => {
    document.body.innerHTML =
      incomplete("b-1", "t1") +
      '<section data-next-zone="z">' +
      incomplete("b-2") +
      incomplete("b-3") +
      "</section>" +
      incomplete("b-4");
    const h = harness();
    vi.advanceTimersByTime(999);
    expect(h.requests).toEqual([]);
    vi.advanceTimersByTime(1);
    await drain();
    expect(h.requests.map((request) => request.queue ?? request.zone)).toEqual([
      "b-1",
      "z",
    ]);
    settle([]);
    window.dispatchEvent(new Event("load"));
    vi.advanceTimersByTime(2000);
    expect(h.requests).toHaveLength(2);
  });

  it("fetches the outer boundary once for the ones in it that carry no token", async () => {
    document.body.innerHTML = wrapper("b-1", "", incomplete("b-2") + incomplete("b-3"));
    const h = harness();
    vi.advanceTimersByTime(RETRY_MS);
    await drain();
    expect(h.requests.map((request) => request.queue)).toEqual(["b-1"]);
  });

  it("retries a boundary the drain reports incomplete once, and scans no page for more", async () => {
    const h = harness();
    document.body.innerHTML = incomplete("b-1", "t1") + incomplete("b-2", "t2");
    window.dispatchEvent(new Event("load"));
    settle(["z"]);
    vi.advanceTimersByTime(1);
    await drain();
    expect(h.requests).toEqual([]);
    h.left(byId("b-1"));
    h.left(byId("b-1"));
    vi.advanceTimersByTime(RETRY_MS);
    await drain();
    expect(h.requests.map((request) => request.queue)).toEqual(["b-1"]);
  });

  it("retries a boundary whose own trip the stream left incomplete", async () => {
    document.body.innerHTML = wrapper("b-1", LOAD);
    const h = harness();
    h.scan();
    await drain();
    expect(h.requests).toHaveLength(1);
    byId("b-1").setAttribute("data-next-error", "incomplete");
    h.left(byId("b-1"));
    vi.advanceTimersByTime(RETRY_MS);
    await drain();
    expect(h.requests.map((request) => request.queue)).toEqual(["b-1", "b-1"]);
  });

  it.each([
    ["an answer has filled", () => byId("b-1").removeAttribute("data-next-error")],
    ["left the page", () => byId("b-1").remove()],
  ])("retries none that %s in the meantime", async (_name, change) => {
    const h = harness();
    document.body.innerHTML = zoneHtml("a", incomplete("b-1"));
    h.left(byId("b-1"));
    change();
    vi.advanceTimersByTime(RETRY_MS);
    await drain();
    expect(h.requests).toEqual([]);
  });

  it("starts no retry for a node outside every boundary and zone", () => {
    const h = harness();
    document.body.innerHTML = '<p id="bare"></p>';
    h.left(byId("bare"));
    vi.advanceTimersByTime(2000);
    expect(h.requests).toEqual([]);
  });

  it("holds a re-request back while the overload window of the origin is open", async () => {
    document.body.innerHTML = incomplete("b-1", "t1");
    const h = harness(() => failure(503));
    overload = 3000;
    vi.advanceTimersByTime(RETRY_MS);
    expect(h.requests).toEqual([]);
    overload = 0;
    vi.advanceTimersByTime(2999);
    expect(h.requests).toEqual([]);
    vi.advanceTimersByTime(1);
    await drain();
    expect(h.requests).toHaveLength(1);
  });

  it("re-requests every incomplete boundary whatever an earlier answer was", async () => {
    document.body.innerHTML = incomplete("b-1", "t1") + incomplete("b-2", "t2");
    const h = harness(() => failure(503));
    vi.advanceTimersByTime(RETRY_MS);
    await drain();
    expect(h.requests).toHaveLength(2);
  });

  it.each([
    [0, 0],
    [3000, RETRY_MS],
  ])("sends no pending re-request once the runtime resets", async (open, before) => {
    overload = open;
    document.body.innerHTML = incomplete("b-1", "t1");
    const h = harness();
    await vi.advanceTimersByTimeAsync(before);
    controller.abort();
    await vi.advanceTimersByTimeAsync(5000);
    await drain();
    expect(h.requests).toEqual([]);
  });
});

describe("a boundary over the live runtime", () => {
  let page: LivePage;
  let hello: (data: string) => void;

  beforeEach(() => {
    restoreTimers();
    vi.stubGlobal("scrollTo", () => undefined);
    history.replaceState(null, "", "/feed/");
    const { adapter, opened } = playedTransport();
    page = livePage({ transports: [adapter] });
    hello = (data) => opened[0]!.control("next-hello", data);
    createDefer(page.kernel, { signal: controller.signal });
  });

  afterEach(() => {
    page.partial._reset();
    vi.unstubAllGlobals();
    document.head.innerHTML = "";
    history.replaceState(null, "", "/");
  });

  const zone = (body: string, attrs = ""): string => zoneHtml("feed", body, attrs);
  const morph = (body: string, attrs = "") => zoneOp("feed", body, attrs);
  const fill = (id: string, html: string) => ({
    op: "morph",
    target: { boundary: id },
    html,
    s: "ready",
  });
  // The wrapper of a manual call, its id new in every render, its key that of the call and
  // its question the digest of the call with the props and the URL.
  const manual = (id: string, key = "k", asks = key): string =>
    `<div id="${id}" data-next-boundary="${id}" data-next-boundary-key="${key}" ` +
    `data-next-asks="${asks}" data-next-token="tok-${id}" data-next-state="idle" ` +
    `${MANUAL}>${FETCH}</div>`;
  const show = async (html: string): Promise<void> => {
    page.show(html);
    await flush();
  };
  const refresh = async (): Promise<HeldRequest> => {
    await page.refresh("feed");
    return page.last();
  };
  const press = async (id: string): Promise<HeldRequest> => {
    byId(id).querySelector("button")!.click();
    await flush();
    return page.last();
  };
  const text = (): string => document.querySelector("[data-next-zone]")!.textContent;

  it.each<[string, () => Promise<unknown>]>([
    ["a poll", () => page.clock.advance(5_000)],
    ["a refresh", refresh],
    ["the reply of a form", async () => page.send()],
    [
      "the first hello of a topic with a history",
      async () =>
        hello('{"protocol":2,"topics":{"room":{"epoch":"e","seq":5}},"replay":null}'),
    ],
  ])("fills a load boundary that %s brought into its zone", async (_name, ask) => {
    await show(
      zone("old", 'data-next-poll="5000"') + '<i data-next-stream="/stream/"></i>',
    );
    await ask();
    await flush();
    await page.sent[0]!.answer(morph(wrapper("b-1", LOAD), 'data-next-poll="5000"'));
    expect(page.gets().slice(1)).toEqual(["GET /feed/ b-1"]);
    await page.sent[1]!.answer(fill("b-1", "42 books"));
    expect(text()).toBe("42 books");
  });

  it.each([
    ["it lands ahead of the zone", [0, 1]],
    ["the zone lands first", [1, 0]],
  ])("keeps a press inside a kept node when %s", async (_name, order) => {
    const kept = (id: string): string =>
      `<div id="hint" data-next-keep>${manual(id)}</div>`;
    await show(zone(`<p>0</p>${kept("b-1")}`));
    await press("b-1");
    await refresh();
    const ops = [fill("b-1", "a horse"), morph(`<p>1</p>${kept("b-2")}`)];
    for (const index of order) await page.sent[index]!.answer(ops[index]);
    expect(text()).toBe("1a horse");
    expect(page.sent).toHaveLength(2);
  });

  it("keeps a press inside a kept node made while the zone is on its way", async () => {
    const kept = (id: string): string =>
      `<div id="hint" data-next-keep>${manual(id)}</div>`;
    await show(zone(`<p>0</p>${kept("b-1")}`));
    const asked = await refresh();
    const pressed = await press("b-1");
    await asked.answer(morph(`<p>1</p>${kept("b-2")}`));
    await pressed.answer(fill("b-1", "a horse"));
    expect(text()).toBe("1a horse");
    expect(page.sent).toHaveLength(2);
  });

  it.each<[string, () => Promise<unknown>]>([
    ["a refresh", refresh],
    ["a form", async () => page.send()],
  ])("keeps a press beside %s that fails", async (_name, ask) => {
    await show(zone(manual("b-1")));
    const pressed = await press("b-1");
    await ask();
    await flush();
    await page.sent[1]!.reply(500, "boom", HTML);
    await pressed.answer(fill("b-1", "a horse"));
    expect(text()).toBe("a horse");
  });

  it.each<[string, "leaves" | "stays", string[]]>([
    ["leaves for", "leaves", ["reload"]],
    ["stays on, as that load led to it", "stays", []],
  ])("asks once for a page its redirect %s", async (_name, guard, loads) => {
    page.partial._reset();
    const session = memorySession();
    if (guard === "stays") session.set(LEFT, `1\n0\n${document.URL}`);
    let asked = 0;
    page = livePage({
      session,
      fetch: () => {
        asked += 1;
        const away = new Response(null);
        Object.defineProperties(away, {
          type: { value: "opaqueredirect" },
          status: { value: 0 },
        });
        return Promise.resolve(away);
      },
    });
    createDefer(page.kernel, { signal: controller.signal });
    await show(wrapper("b-1", 'data-next-defer="visible"'));
    await page.reveal(byId("b-1"));
    await page.clock.advance(1_200_000);
    expect(asked).toBe(1);
    expect(page.loads).toEqual(loads);
  });

  // A component of one question, its id and its token new in every render.
  const box = (id: string, mode: string, attrs = ""): string =>
    `<div id="${id}" data-next-boundary="${id}" data-next-asks="k" ${attrs} ` +
    `data-next-token="tok-${id}" data-next-defer="${mode}" data-next-state="idle">` +
    `${FETCH}</div>`;
  const POLL = 'data-next-poll="5000"';
  const getOf = (name: string): string => `GET /feed/ ${name}`;

  it.each<[string, () => Promise<unknown>]>([
    ["load", flush],
    ["manual", () => press("b-1")],
    ["visible", () => page.reveal(byId("b-1"))],
  ])("asks for each render of a %s one in a polled zone", async (mode, start) => {
    await show(zone(box("b-1", mode), POLL));
    await start();
    for (const id of ["b-2", "b-3"]) {
      await page.clock.advance(5_000);
      await page.answer(page.last(), morph(box(id, mode), POLL));
      if (mode === "visible") await page.reveal(byId(id));
    }
    const names = ["b-1", "feed", "b-2", "feed", "b-3"];
    expect(page.gets()).toEqual(names.map(getOf));
    expect(page.aborted()).toEqual([true, false, true, false, false]);
    expect(byId("b-3").getAttribute("data-next-state")).toBe("loading");
    await page.answer(page.last(), fill("b-3", "content"));
    expect(text()).toBe("content");
  });

  it.each(["load", "manual"])(
    "asks for a %s one each push puts in a new element",
    async (mode) => {
      await show(zone(box("b-1", mode)));
      if (mode === "manual") await press("b-1");
      for (const id of ["b-2", "b-3"]) {
        const op = { ...zoneOp("feed", box(id, mode)), op: "replace" };
        page.partial.apply({ version: "", ops: [op] });
      }
      await flush();
      const ids = ["b-1", "b-2", "b-3"];
      expect(page.gets()).toEqual(ids.map(getOf));
      expect(page.aborted()).toEqual([true, true, false]);
      await page.answer(page.last(), fill("b-3", "content"));
      expect(text()).toBe("content");
    },
  );

  it("leaves the request of one in a custom element to it", async () => {
    const tabs = (id: string): string => `<x-tabs>${box(id, "load")}</x-tabs>`;
    await show(zone(tabs("b-1")));
    void page.partial.fetch({ url: "/feed/", zone: "feed" });
    await flush();
    await page.answer(page.last(), morph(tabs("b-2")));
    expect(page.aborted()).toEqual([false, false]);
    await page.answer(page.sent[0]!, fill("b-1", "content"));
    expect(text()).toBe("content");
    expect(page.sent).toHaveLength(2);
  });

  it("asks again for an opened one past an apply a mount callback makes", async () => {
    await show(zone(box("b-1", "manual")) + zoneHtml("note", ""));
    await (await press("b-1")).answer(fill("b-1", "content"));
    const mounted = (): void =>
      void page.partial.apply({ version: "", ops: [zoneOp("note", "seen")] });
    const stop = page.partial.onMount("[data-next-zone=feed]", mounted);
    await (await refresh()).answer(morph(box("b-2", "manual")));
    stop();
    expect(page.text("note")).toBe("seen");
    expect(page.gets().slice(2)).toEqual(["GET /feed/ b-2"]);
  });

  it("leaves one drawn with its content past the answer to its press", async () => {
    await show(zone(box("b-1", "manual")));
    const pressed = await press("b-1");
    const drawn = box("b-1", "manual").replace("idle", "ready");
    await (await refresh()).answer(morph(drawn.replace("Load", "drawn")));
    await page.answer(pressed, fill("b-1", "older"));
    expect(text()).toBe("drawn");
  });

  it.each(["load", "manual", "visible"])(
    "asks for a %s one drawn by ops whose event applies another push",
    async (mode) => {
      const note = (): void =>
        void page.partial.apply({ version: "", ops: [zoneOp("note", "seen")] });
      const at = { signal: controller.signal, once: true };
      const event = { op: "event", name: "saved" };
      for (const order of [1, -1]) {
        page.partial._reset();
        page = livePage();
        createDefer(page.kernel, { signal: controller.signal });
        await show(zone(box("b-1", mode)) + zoneHtml("note", ""));
        if (mode === "manual") await press("b-1");
        if (mode === "visible") await page.reveal(byId("b-1"));
        document.addEventListener("saved", note, at);
        const ops = [morph(box("b-2", mode)), event];
        await (await refresh()).answer(...(order > 0 ? ops : ops.reverse()));
        if (mode === "visible") await page.reveal(byId("b-2"));
        expect(page.text("note")).toBe("seen");
        expect(page.gets().at(-1)).toBe("GET /feed/ b-2");
        await page.answer(page.last(), fill("b-2", "content"));
        expect(text()).toBe("content");
      }
    },
  );

  it.each(["manual", "load"])(
    "asks anew for a %s one drawn while its answer waits for a stylesheet",
    async (mode) => {
      let ready = (): void => undefined;
      page.partial._reset();
      page = livePage({
        loadLink: (_url, _nonce, done) => (ready = () => done(true)),
      });
      createDefer(page.kernel, { signal: controller.signal });
      await show(zone(box("b-1", mode)));
      const older = await refresh();
      const trip = mode === "manual" ? await press("b-1") : page.sent[0]!;
      const css = { kind: "css", url: "/horse.css", load: "link" };
      await trip.reply(200, { ops: [fill("b-1", "horse")], assets: [css] });
      await page.answer(older, morph(box("b-2", mode)));
      expect(page.gets().slice(2)).toEqual(["GET /feed/ b-2"]);
      ready();
      await flush();
      expect(byId("b-2").getAttribute("data-next-state")).toBe("loading");
      await page.answer(page.last(), fill("b-2", "horse"));
      expect(text()).toBe("horse");
      expect(page.sent).toHaveLength(3);
    },
  );

  it.each([
    ["opened", true],
    ["asked for", false],
  ])("opens no twin elsewhere for one %s its zone dropped", async (_name, answers) => {
    await show(zone(box("b-1", "manual")) + zoneHtml("side", box("s-1", "manual")));
    const trip = await press("b-1");
    if (answers) await trip.answer(fill("b-1", "content"));
    await (await refresh()).answer(morph("gone"));
    expect(byId("s-1").getAttribute("data-next-state")).toBe("idle");
    expect(page.gets()).toEqual(["GET /feed/ b-1", "GET /feed/ feed"]);
    expect(page.aborted()).toEqual([!answers, false]);
  });

  it.each(
    ["manual", "load"].flatMap((mode) =>
      ["morph", "replace"].flatMap((op) => [
        [mode, op, 0],
        [mode, op, 1],
      ]),
    ) as [string, string, number][],
  )("fills a %s one drawn again by a %s, %d late", async (mode, op, late) => {
    page.partial._reset();
    page = livePage();
    const again = { ...zoneOp("feed", box("b-3", mode)), op };
    const redraw = (): void =>
      void page.partial.onMount("#b-2", () => {
        page.partial.apply({ version: "", ops: [again] });
      });
    if (!late) redraw();
    createDefer(page.kernel, { signal: controller.signal });
    if (late) redraw();
    await show(zone(box("b-1", mode)));
    if (mode === "manual") await press("b-1");
    await (await refresh()).answer(morph(box("b-2", mode)));
    const asked = page.sent.filter(({ get }) => get.endsWith("b-3"));
    expect(asked).toHaveLength(1);
    await page.answer(asked[0]!, fill("b-3", "content"));
    expect(text()).toBe("content");
    // A callback past its activation finds the request it has sent and stops it.
    expect(page.gets().filter((get) => get.endsWith("b-2"))).toHaveLength(late);
  });

  it("opens again one a mount callback draws anew around a kept one", async () => {
    page.partial._reset();
    page = livePage();
    const wall = (id: string): string =>
      box(id, "manual") + `<div data-next-keep>${manual("k-1", "kept")}</div>`;
    page.partial.onMount("#b-2", () => {
      page.partial.apply({ version: "", ops: [morph(wall("b-3"))] });
    });
    createDefer(page.kernel, { signal: controller.signal });
    await show(zone(wall("b-1")));
    for (const id of ["b-1", "k-1"]) await (await press(id)).answer(fill(id, `${id} `));
    await (await refresh()).answer(morph(wall("b-2")));
    expect(page.gets().slice(3)).toEqual([getOf("b-3")]);
    await page.answer(page.last(), fill("b-3", "content "));
    expect(text()).toBe("content k-1 ");
  });

  it("asks in view for a visible one a push draws past its answer", async () => {
    let ready = (): void => undefined;
    page.partial._reset();
    page = livePage({ loadLink: (_url, _nonce, done) => (ready = () => done(true)) });
    createDefer(page.kernel, { signal: controller.signal });
    await show(zone(box("b-1", "visible")));
    await page.reveal(byId("b-1"));
    const css = { kind: "css", url: "/horse.css", load: "link" };
    await page.last().reply(200, { ops: [fill("b-1", "horse")], assets: [css] });
    page.partial.apply({ version: "", ops: [morph(box("b-2", "visible"))] });
    ready();
    await flush();
    expect(byId("b-2").getAttribute("data-next-state")).toBe("idle");
    await page.reveal(byId("b-2"));
    expect(page.gets()).toEqual(["GET /feed/ b-1", "GET /feed/ b-2"]);
  });

  it("asks once for a visible one pressed ahead of its view", async () => {
    let ready = (): void => undefined;
    page.partial._reset();
    page = livePage({ loadLink: (_url, _nonce, done) => (ready = () => done(true)) });
    createDefer(page.kernel, { signal: controller.signal });
    await show(zone(box("b-1", "visible")));
    const css = { kind: "css", url: "/horse.css", load: "link" };
    const trip = await press("b-1");
    await trip.reply(200, { ops: [fill("b-1", "horse")], assets: [css] });
    await page.reveal(byId("b-1"));
    ready();
    await flush();
    expect(text()).toBe("horse");
    expect(page.sent).toHaveLength(1);
  });

  it("shows one asked for again as loading once a push drew it anew", async () => {
    await show(zone(box("b-1", "manual")));
    await (await press("b-1")).answer(fill("b-1", `${FETCH}content`));
    await press("b-1");
    page.partial.apply({ version: "", ops: [morph(box("b-2", "manual"))] });
    expect(byId("b-2").getAttribute("data-next-state")).toBe("loading");
  });

  it("fills each one of a list that comes back in another order", async () => {
    const card = (id: string, asks: string): string =>
      box(id, "load").replace('asks="k"', `asks="${asks}"`);
    await show(zone(card("b-1", "ann") + card("b-2", "bob")));
    await (await refresh()).answer(morph(card("b-3", "bob") + card("b-4", "ann")));
    const [bob, ann] = page.sent.slice(3);
    await page.answer(ann!, fill("b-4", "ann "));
    await page.answer(bob!, fill("b-3", "bob "));
    expect(text()).toBe("bob ann ");
    expect(page.sent).toHaveLength(5);
  });

  it("leaves an element to what a push draws in it as its last request ends", async () => {
    await show(zone(box("b-1", "visible")));
    await page.reveal(byId("b-1"));
    await page.last().answer(fill("b-1", `${FETCH}content`));
    await press("b-1");
    const other = box("b-2", "visible").replace('asks="k"', 'asks="other"');
    page.partial.apply({ version: "", ops: [morph(other)] });
    await flush();
    expect(byId("b-2").getAttribute("data-next-state")).toBe("idle");
    await page.reveal(byId("b-2"));
    expect(page.gets().at(-1)).toBe("GET /feed/ b-2");
  });

  it("leaves one drawn in place of a zone past the end of the GET of that zone", async () => {
    await show(zone(zoneHtml("in", "0")));
    await page.refresh("in");
    page.partial.apply({ version: "", ops: [morph(box("b-1", "visible"))] });
    await page.answer(page.sent[0]!, zoneOp("in", "1"));
    expect(byId("b-1").getAttribute("data-next-state")).toBe("idle");
    await page.reveal(byId("b-1"));
    expect(page.gets().at(-1)).toBe("GET /feed/ b-1");
  });

  it("leaves the focus where the visitor has moved it past a press", async () => {
    await show(zone(box("b-1", "manual")) + OTHER);
    byId("b-1").querySelector("button")!.focus();
    const pressed = await press("b-1");
    byId("other").focus();
    await page.answer(pressed, fill("b-1", "<input>"));
    expect(document.activeElement).toBe(byId("other"));
  });

  it("shows one drawn in place of a zone on its way as loading", async () => {
    await show(zone(zoneHtml("in", "0")));
    await page.refresh("in");
    page.partial.apply({ version: "", ops: [morph(box("b-1", "load"))] });
    expect(byId("b-1").getAttribute("data-next-state")).toBe("loading");
    await page.answer(page.sent[0]!, zoneOp("in", "1"));
    expect(byId("b-1").getAttribute("data-next-state")).toBe("loading");
    await page.answer(page.last(), fill("b-1", "content"));
    expect(byId("b-1").getAttribute("data-next-state")).toBe("ready");
  });

  it("asks for no `manual` one that took the element of one never seen", async () => {
    await show(zone(box("b-1", "visible")));
    const el = byId("b-1");
    page.partial.apply({ version: "", ops: [morph(box("b-2", "manual"))] });
    await page.reveal(el);
    expect(byId("b-2")).toBe(el);
    expect(page.sent).toHaveLength(0);
  });

  it.each([
    ["s-1", ["side", "feed"], "s-2"],
    ["b-1", ["feed", "side"], "b-2"],
  ])("opens %s again, not its twin of another zone", async (id, names, again) => {
    const drawn = { feed: box("b-2", "manual"), side: box("s-2", "manual") };
    await show(zone(box("b-1", "manual")) + zoneHtml("side", box("s-1", "manual")));
    await (await press(id)).answer(fill(id, "content"));
    await page.refresh(names.join());
    const ops = names.map((name) => zoneOp(name, drawn[name as "feed" | "side"]));
    await page.answer(page.last(), ...ops);
    expect(page.gets().slice(2)).toEqual([`GET /feed/ ${again}`]);
  });

  it("opens no twin as the zone of an opened one drops it beside", async () => {
    await show(zone(box("b-1", "manual")) + zoneHtml("side", box("s-1", "manual")));
    await (await press("b-1")).answer(fill("b-1", "content"));
    await page.refresh("feed,side");
    await page.answer(page.last(), morph("gone"), zoneOp("side", box("s-2", "manual")));
    expect(page.sent).toHaveLength(2);
  });

  it("opens no other call in the place of an opened one without a digest", async () => {
    const keyed = (id: string, key: string): string =>
      manual(id, key).replace(`data-next-asks="${key}" `, "");
    await show(zone(keyed("b-1", "history")));
    await (await press("b-1")).answer(fill("b-1", "opened"));
    await (await refresh()).answer(morph(keyed("b-2", "notes")));
    expect(page.gets()).toEqual(["GET /feed/ b-1", "GET /feed/ feed"]);
  });

  it("stops a press once another question takes the place of its own", async () => {
    await show(zone(manual("b-1", "k", "ann")));
    await press("b-1");
    const op = { ...zoneOp("feed", manual("b-2", "k", "bob")), op: "replace" };
    page.partial.apply({ version: "", ops: [op] });
    await flush();
    expect(page.aborted()).toEqual([true]);
  });

  it("stops the later of two presses as its zone is rendered anew", async () => {
    await show(zone(box("b-1", "manual")));
    await press("b-1");
    await press("b-1");
    await (await refresh()).answer(morph(box("b-2", "manual")));
    expect(page.aborted()).toEqual([true, true, false, false]);
    expect(page.gets().at(-1)).toBe("GET /feed/ b-2");
  });

  it.each([
    ["a header", ""],
    ["a body", 'data-next-carrier="body"'],
  ])("lets no older refresh over its zones, the token in %s", async (_name, by) => {
    await show(box("b-1", "manual", by).replace("</div>", `${zone("0")}</div>`));
    const older = await refresh();
    const content = await press("b-1");
    await page.answer(content, {
      op: "inner",
      target: { boundary: "b-1" },
      html: zone("newer"),
      s: "ready",
    });
    await page.answer(older, morph("older"));
    expect(text()).toBe("newer");
  });

  it.each<[string, () => unknown[], unknown[]]>([
    [
      "wrote over",
      () => [{ op: "inner", target: { css: "#b-1" }, html: "closed" }],
      ["idle", "closed"],
    ],
    ["brought ready", () => [morph(ready("b-1", "", "content"))], ["ready", "content"]],
  ])("keeps the state of one a reply %s meanwhile", async (_name, ops, is) => {
    await show(zone(box("b-1", "manual")));
    const pressed = await press("b-1");
    await page.act(...ops());
    await page.answer(pressed, fill("b-1", "late"));
    const el = byId("b-1");
    expect([el.getAttribute("data-next-state"), el.textContent]).toEqual(is);
    expect(el.hasAttribute("data-next-busy")).toBe(false);
  });

  it("retries an incomplete one by the clock and the window of the wire", async () => {
    await show(zone("old") + wrapper("b-1", "", "", "loading"));
    void page.partial.fetch({ url: "/feed/", zone: "feed" });
    await flush();
    controller.abort();
    controller = new AbortController();
    byId("b-1").setAttribute("data-next-error", "incomplete");
    createDefer(page.kernel, { signal: controller.signal });
    // The least jitter of a first overload, half a second past its Retry-After.
    vi.spyOn(Math, "random").mockReturnValue(0);
    await page.sent[0]!.reply(503, "", { ...HTML, "Retry-After": "10" });
    await page.clock.advance(10_499);
    expect(page.sent).toHaveLength(1);
    await page.clock.advance(1);
    expect(page.gets().slice(1)).toEqual(["GET /feed/ b-1"]);
  });

  describe("that waits for a press", () => {
    const HINT = (id: string): string => `<p>${manual(id)}</p>`;
    // The rows of one loop, whose key counts them while each asks for its own record.
    const list = (rows: string[], render: number): string =>
      rows
        .map((name, index) => {
          const key = index ? `k.${index}` : "k";
          return `<li>${name}${manual(`b-${render}-${index}`, key, name)}</li>`;
        })
        .join("");

    it("asks again for the content the visitor saw once its zone is rendered anew", async () => {
      await show(zone(HINT("b-1")));
      await (await press("b-1")).answer(fill("b-1", "a horse"));
      expect(text()).toBe("a horse");
      await (await refresh()).answer(morph(HINT("b-2")));
      expect(page.gets().slice(2)).toEqual(["GET /feed/ b-2"]);
      await page.sent[2]!.answer(fill("b-2", "two horses"));
      expect(text()).toBe("two horses");
    });

    it("asks for the new render of one whose press is still on its way", async () => {
      await show(zone(HINT("b-1")));
      const pressed = await press("b-1");
      await (await refresh()).answer(morph(HINT("b-2")));
      expect(pressed.signal.aborted).toBe(true);
      expect(byId("b-2").getAttribute("data-next-state")).toBe("loading");
      expect(page.gets().slice(2)).toEqual(["GET /feed/ b-2"]);
      await page.sent[2]!.answer(fill("b-2", "two horses"));
      expect(text()).toBe("two horses");
      expect(page.sent).toHaveLength(3);
    });

    it("stays a button while nobody pressed it", async () => {
      await show(zone(HINT("b-1")));
      await (await refresh()).answer(morph(HINT("b-2")));
      expect(page.gets()).toEqual(["GET /feed/ feed"]);
      expect(byId("b-2").getAttribute("data-next-state")).toBe("idle");
    });

    it("asks once inside a kept node, which the zone passes over", async () => {
      const kept = (id: string): string =>
        `<div id="hint" data-next-keep>${manual(id)}</div>`;
      await show(zone(kept("b-1")));
      await (await press("b-1")).answer(fill("b-1", "a horse"));
      await (await refresh()).answer(morph(kept("b-2")));
      expect(page.gets()).toEqual(["GET /feed/ b-1", "GET /feed/ feed"]);
      expect(text()).toBe("a horse");
    });

    it.each<[string, string[], string[]]>([
      ["a row was inserted above", ["b", "c"], ["a", "b", "c"]],
      ["a row above was removed", ["a", "b", "c"], ["b", "c"]],
    ])("finds the pressed row again once %s", async (_name, before, after) => {
      await show(zone(list(before, 1)));
      const id = `b-1-${before.indexOf("b")}`;
      await (await press(id)).answer(fill(id, "opened"));
      await (await refresh()).answer(morph(list(after, 2)));
      expect(page.gets().slice(2)).toEqual([`GET /feed/ b-2-${after.indexOf("b")}`]);
    });

    it("leaves the row in the place of a pressed one that went a button", async () => {
      await show(zone(list(["a", "b"], 1)));
      await (await press("b-1-0")).answer(fill("b-1-0", "opened"));
      await (await refresh()).answer(morph(list(["new", "b"], 2)));
      expect(page.sent).toHaveLength(2);
    });

    it.each([0, 1])("tells rows of one question by their order, row %i", async (at) => {
      await show(zone(list(["a", "a"], 1)));
      await (await press(`b-1-${at}`)).answer(fill(`b-1-${at}`, "opened"));
      await (await refresh()).answer(morph(list(["a", "a", "a"], 2)));
      expect(page.gets().slice(2)).toEqual([`GET /feed/ b-2-${at}`]);
    });

    it("asks again for one whose request failed", async () => {
      await show(zone(HINT("b-1")));
      await (await press("b-1")).reply(500, "boom", HTML);
      await (await refresh()).answer(morph(HINT("b-2")));
      expect(page.gets().slice(2)).toEqual(["GET /feed/ b-2"]);
    });

    it("asks again as background work, which takes no turn of the visitor", async () => {
      await show(zone(HINT("b-1")));
      await (await press("b-1")).answer(fill("b-1", "a horse"));
      const asked = await refresh();
      const repeated = vi.spyOn(page.partial, "fetch");
      await asked.answer(morph(HINT("b-2")));
      expect(repeated.mock.calls.map(([request]) => request)).toMatchObject([
        { queue: "b-2", turn: undefined },
      ]);
    });

    it("costs an answer that changes nothing it holds no walk of the page", async () => {
      await show(`<p id="t">0</p>${zone(HINT("b-1"))}`);
      await (await press("b-1")).answer(fill("b-1", "a horse"));
      const read = vi.spyOn(Element.prototype, "getAttribute");
      const op = { op: "morph", target: { css: "#t" }, html: '<p id="t">1</p>' };
      page.partial.apply({ version: "", ops: [op] });
      expect(read).not.toHaveBeenCalledWith("data-next-boundary-key");
      page.partial.apply({ version: "", ops: [morph(HINT("b-2"))] });
      expect(read).toHaveBeenCalledWith("data-next-boundary-key");
    });

    it("tells two calls in one element apart", async () => {
      const both = (render: number): string =>
        manual(`b-${render}-0`, "hint") + manual(`b-${render}-1`, "notes");
      await show(zone(both(1)));
      await (await press("b-1-1")).answer(fill("b-1-1", "opened"));
      await (await refresh()).answer(morph(both(2)));
      expect(page.gets().slice(2)).toEqual(["GET /feed/ b-2-1"]);
    });

    it("finds it inside a wrapper, whose id is new in every render", async () => {
      const outer = (id: string, inner: string): string => ready(id, "", manual(inner));
      await show(zone(outer("b-1", "b-2")) + manual("b-3"));
      await (await press("b-2")).answer(fill("b-2", "opened"));
      await (await refresh()).answer(morph(outer("b-4", "b-5")));
      expect(page.gets().slice(2)).toEqual(["GET /feed/ b-5"]);
    });

    it("finds it behind the skeleton its zone showed while it reloaded", async () => {
      createReload(page.kernel, { signal: controller.signal });
      const attrs = 'data-next-reload="loading" data-next-delay="0"';
      const skeleton = '<template data-next-loading="feed">wait</template>';
      await show(zone(HINT("b-1"), attrs) + skeleton);
      await (await press("b-1")).answer(fill("b-1", "a horse"));
      const asked = await refresh();
      await flush();
      expect(text()).toBe("wait");
      await asked.answer(morph(HINT("b-2"), attrs));
      expect(page.gets().slice(2)).toEqual(["GET /feed/ b-2"]);
    });

    it.each<[string, Parameters<typeof manual>, Parameters<typeof manual>]>([
      ["another call", ["b-1", "history"], ["b-2", "notes"]],
      ["another record", ["b-1", "k", "ann"], ["b-2", "k", "bob"]],
    ])("leaves a boundary of %s at the same place a button", async (_name, was, is) => {
      await show(zone(`<p>${manual(...was)}</p>`));
      await (await press("b-1")).answer(fill("b-1", "opened"));
      await (await refresh()).answer(morph(`<p>${manual(...is)}</p>`));
      expect(page.gets()).toHaveLength(2);
    });

    it("stops a press on its way once its zone shows another record", async () => {
      await show(zone(manual("b-1", "k", "ann")));
      const pressed = await press("b-1");
      await (await refresh()).answer(morph(manual("b-2", "k", "bob")));
      expect(pressed.signal.aborted).toBe(true);
      expect(byId("b-2").getAttribute("data-next-state")).toBe("idle");
      expect(page.sent).toHaveLength(2);
    });

    it("tells the boundary of a layer from the same one of the layer above", async () => {
      await show("");
      for (let layer = 0; layer < 2; layer += 1) {
        void page.partial.layers.open(null, undefined, "feed");
        await flush();
      }
      const zones = [...document.querySelectorAll("dialog [data-next-zone]")];
      zones.forEach((el, index) => (el.innerHTML = manual(`b-${index}`)));
      await (await press("b-1")).answer(fill("b-1", "opened"));
      void page.partial.fetch({ url: "/feed/", zone: "feed", from: zones[1]! });
      await flush();
      await page.last().answer(morph(manual("b-9")));
      expect(page.gets().slice(2)).toEqual(["GET /feed/ b-9"]);
    });

    it("tells the boundaries of two zones and of a layer over them apart", async () => {
      const other = (id: string): string =>
        `<div data-next-zone="other">${manual(id)}</div>`;
      await show(zone(manual("b-1")) + other("b-2"));
      await (await press("b-1")).answer(fill("b-1", "opened"));
      void page.partial.layers.open(null, undefined, "feed");
      await flush();
      document.querySelector("dialog [data-next-zone]")!.innerHTML = manual("b-3");
      const asked = await refresh();
      expect(page.gets().slice(1)).toEqual(["GET /feed/ feed", "GET /feed/ feed"]);
      await page.sent[1]!.answer(morph(manual("b-4")));
      await asked.answer(morph(manual("b-5")));
      expect(page.gets().slice(3)).toEqual(["GET /feed/ b-4"]);
    });

    it("shows a refusal of the repeated request without loading the page", async () => {
      await show(zone(HINT("b-1")));
      await (await press("b-1")).answer(fill("b-1", "a horse"));
      await (await refresh()).answer(morph(HINT("b-2")));
      await page.sent[2]!.reply(403, "no", HTML);
      expect(byId("b-2").getAttribute("data-next-error")).toBe("forbidden");
      expect(page.loads).toEqual([]);
    });

    describe("on a page the router shows", () => {
      let router: Router;
      const slot = (body: string): string =>
        `<!--nx:s L1 S1--><main>${body}</main><!--/nx:s L1 S1-->`;

      beforeEach(() => {
        document.head.innerHTML =
          '<script type="application/json" data-next-layouts>[["L1","D1","S1"]]</script>';
        router = createRouter(
          page.kernel,
          {
            listen: () => () => undefined,
            grown: () => undefined,
            jump: () => undefined,
          },
          { signal: controller.signal },
        );
      });

      const visit = async (href: string, body: string): Promise<void> => {
        void router.visit(href);
        await flush();
        await page.last().reply(200, {
          version: "",
          layouts: [["L1", "D1", null]],
          ops: [
            { op: "morph", target: { slot: "L1" }, html: `<main>${body}</main>` },
            { op: "url", action: "push", href },
          ],
        });
        await flush();
      };

      it("presses no button of the next page", async () => {
        await show(slot(zone(manual("b-1"))));
        await (await press("b-1")).answer(fill("b-1", "opened"));
        await visit("/feed/2/", zone(manual("b-2")));
        expect(byId("b-2").getAttribute("data-next-state")).toBe("idle");
        expect(page.gets()).toEqual(["GET /feed/ b-1", "GET /feed/2/"]);
        await (await refresh()).answer(morph(manual("b-3")));
        expect(page.gets().slice(2)).toEqual(["GET /feed/2/ feed"]);
      });

      it("presses no button of a page that replaces the body", async () => {
        await show(zone(manual("b-1")));
        await (await press("b-1")).answer(fill("b-1", "opened"));
        void router.visit("/feed/2/");
        await flush();
        const html = zone(manual("b-2"));
        await page.last().reply(200, {
          version: "",
          layouts: [["L2", "D2", "S2"]],
          ops: [
            { op: "morph", target: { body: true }, html },
            { op: "url", action: "push", href: "/feed/2/" },
          ],
        });
        await flush();
        expect(byId("b-2").getAttribute("data-next-state")).toBe("idle");
        expect(page.gets()).toEqual(["GET /feed/ b-1", "GET /feed/2/"]);
      });

      it("asks for the content Back brought once its zone is rendered anew", async () => {
        await show(slot(zone(manual("b-1"))));
        await (await press("b-1")).answer(fill("b-1", "opened"));
        await visit("/feed/2/", "two");
        await traverse(-1);
        expect(text()).toBe("opened");
        expect(page.gets()).toEqual(["GET /feed/ b-1", "GET /feed/2/"]);
        await (await refresh()).answer(morph(manual("b-3")));
        expect(page.gets().slice(2)).toEqual(["GET /feed/ feed", "GET /feed/ b-3"]);
      });
    });
  });
});
