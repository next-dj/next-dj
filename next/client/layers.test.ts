import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { focusIn, nativeDialog } from "./layers";
import type { DialogAdapter, LayerDeps } from "./layers";
import { none } from "./protocol";
import { resolved, screenOf } from "./test-doubles";
import type { Screen } from "./test-doubles";
import { traverse } from "./testing/session";
import type { Outcome } from "./wire";

type Detail = Record<string, unknown>;
type Seams = Parameters<typeof screenOf>[0];

const { body } = document;
const bar = (): string => location.pathname + location.search + location.hash;
const root = (zone: string): Element =>
  document.querySelector(`dialog [data-next-zone="${zone}"]`)!;
const dialogs = (): HTMLDialogElement[] => [...document.querySelectorAll("dialog")];
const click = (el: Element, init: MouseEventInit = {}): MouseEvent => {
  const event = new MouseEvent("click", { bubbles: true, cancelable: true, ...init });
  el.dispatchEvent(event);
  return event;
};

function link(attrs = 'href="/w/" data-next-layer="z"'): HTMLElement {
  body.insertAdjacentHTML("beforeend", `<a ${attrs}>go</a>`);
  return body.lastElementChild as HTMLElement;
}

// A dialog that records how the browser dismisses it, as jsdom has no showModal.
function mockDialog() {
  const gestures: ((reason: string) => void)[] = [];
  const adapter: DialogAdapter = {
    open(dialog, onDismiss) {
      dialog.open = true;
      gestures.push(onDismiss);
      return () => undefined;
    },
  };
  return { adapter, gestures };
}

let ends: (() => void)[];

// A screen over the session history of jsdom, whose events and dismissals are recorded.
function make(seams: Seams = {}) {
  const events: [name: string, detail: Detail][] = [];
  const { adapter, gestures } = mockDialog();
  const screen: Screen = screenOf({
    dispatch: (name, detail) => void events.push([name, detail]),
    dialog: adapter,
    ...seams,
  });
  const detach = screen.install();
  ends.push(() => {
    screen.layers._reset();
    detach();
  });
  const fired = (name: string): Detail[] =>
    events.filter(([event]) => event === name).map(([, detail]) => detail);
  return {
    ...screen,
    gestures,
    fired,
    closes: () =>
      events.flatMap(([name, { result, reason }]) =>
        name === "partial:layer-accepted"
          ? [`accepted ${JSON.stringify(result)}`]
          : name === "partial:layer-dismissed"
            ? [`dismissed ${String(reason)}`]
            : [],
      ),
    navigated: () =>
      fired("next:navigated").map(({ path, action }) => [path, action] as const),
  };
}

type Fetch = LayerDeps["fetch"];
interface Held {
  request: Parameters<Fetch>[0];
  errand: Parameters<Fetch>[1];
  /** Land the body as the applier does, then answer the outcome. */
  land(html?: string): Promise<void>;
  answer(outcome: Outcome): Promise<void>;
  fail(error: Error): void;
}

// A screen whose layer bodies wait for the suite.
function makeHeld(seams: Seams = {}) {
  const held: Held[] = [];
  const settled = (): Promise<void> => new Promise((done) => setTimeout(done));
  const made = make({
    fetch: (request, errand) =>
      new Promise((resolve, reject) => {
        const answer: Held["answer"] = (outcome) => (resolve(outcome), settled());
        held.push({
          request,
          errand,
          answer,
          fail: reject,
          land(html) {
            const end = made.pages.begin();
            errand.land?.();
            if (html !== undefined) root(request.zone).innerHTML = html;
            end();
            return answer({ status: "ok", applied: true, envelope: {} as never });
          },
        });
      }),
    ...seams,
  });
  return { ...made, held };
}

beforeEach(() => {
  ends = [];
  body.innerHTML = "";
  document.head.innerHTML = "<title>Feed</title>";
  history.pushState(null, "", "/feed/");
});

afterEach(() => {
  for (const end of ends) end();
  history.replaceState(null, "", "/");
});

describe("a layer as it opens", () => {
  it("builds its zone ahead of the request and marks the dialog by a name of its own", () => {
    const { layers, held, fired } = makeHeld();
    void layers.open(null, "/a/", "a");
    void layers.open(null, "/b/", "b");
    expect(dialogs().map((el) => el.getAttribute("data-next-dialog"))).toEqual([
      "layer:1",
      "layer:2",
    ]);
    expect(held[0]!.request).toEqual({
      url: resolved("/a/"),
      zone: "a",
      from: dialogs()[0],
      queue: "layer:1",
      turn: undefined,
      send: undefined,
    });
    expect(fired("partial:layer-opened")).toEqual([
      { opener: null, root: root("a") },
      { opener: null, root: root("b") },
    ]);
    expect(layers.size()).toBe(2);
  });

  it("takes its address at once and is announced as its body lands", async () => {
    const { layers, held, navigated } = makeHeld();
    const opening = layers.open(null, "/photo/?size=l#c2", "photo");
    expect(bar()).toBe("/photo/?size=l#c2");
    expect(held[0]!.request.url).toBe(resolved("/photo/?size=l"));
    expect(navigated()).toEqual([]);
    await held[0]!.land();
    await opening;
    expect(navigated()).toEqual([["/photo/?size=l", "push"]]);
  });

  it.each([
    ["ssh/", "/a/1/ssh/"],
    ["../b/", "/a/b/"],
    ["?q=1", "/a/1/?q=1"],
    ["//evil.example/x", "//evil.example/x"],
  ])("resolves the href %j of a call against the page to %j", async (href, page) => {
    history.replaceState(null, "", "/a/1/");
    const { layers } = make();
    await layers.open(null, href, "sheet");
    expect(bar()).toBe(page);
    layers.close({ result: 1 });
    expect(bar()).toBe("/a/1/");
  });

  it.each(["https://elsewhere.example/x/", "\\\\elsewhere.example/x/"])(
    "refuses the foreign href %j ahead of any dialog",
    async (href) => {
      const { layers, fired } = make();
      const opener = link();
      await layers.open(opener, href, "sheet");
      expect([layers.size(), dialogs().length, bar()]).toEqual([0, 0, "/feed/"]);
      expect(opener.hasAttribute("data-next-busy")).toBe(false);
      expect(fired("partial:error")).toEqual([
        { kind: "op", op: "layer.open", error: expect.any(TypeError) },
      ]);
    },
  );

  it.each<[string, string | undefined, string | undefined]>([
    ["a zone alone", undefined, "cart"],
    ["an href alone", "/w/", undefined],
    ["neither", undefined, undefined],
  ])("seeded by %s stays bare and out of the history", async (_name, href, zone) => {
    const { layers, held } = makeHeld();
    const { length } = history;
    await layers.open(null, href, zone);
    expect([layers.size(), held.length, history.length]).toEqual([1, 0, length]);
    expect(bar()).toBe("/feed/");
    expect(document.querySelectorAll("dialog [data-next-zone]")).toHaveLength(
      zone === undefined ? 0 : 1,
    );
  });

  it("marks both ends busy until its body came, and drops a second open meanwhile", async () => {
    const { layers, held } = makeHeld();
    const opener = link();
    click(opener);
    click(opener);
    await layers.open(opener, "/w/", "z");
    expect([dialogs().length, held.length]).toEqual([1, 1]);
    expect(held[0]!.request.turn).toBe("page");
    expect([opener, root("z")].map((el) => el.getAttribute("aria-busy"))).toEqual([
      "true",
      "true",
    ]);
    await held[0]!.land();
    expect([opener, root("z")].map((el) => el.hasAttribute("aria-busy"))).toEqual([
      false,
      false,
    ]);
  });

  it("is one more for another opener of the same address", async () => {
    const { held } = makeHeld();
    click(link());
    click(link());
    expect([dialogs().length, held.length]).toEqual([2, 2]);
    for (const body of held) await body.land();
  });

  it("sends its body through the answer the prefetch holds over the host", async () => {
    const send = vi.fn();
    const seen: unknown[][] = [];
    const { layers, held } = makeHeld({
      take: (...asked) => (seen.push([bar(), ...asked]), send),
    });
    void layers.open(null, "/m/#top", "sheet");
    expect(seen).toEqual([["/feed/", resolved("/m/"), "sheet"]]);
    expect(held[0]!.request.send).toBe(send);
    await held[0]!.land();
  });

  it("stays out of the history where its link says so", async () => {
    const { layers, pages } = make();
    const { length } = history;
    await layers.open(
      link('href="/pick/" data-next-layer="z" data-next-history="off"'),
      "/pick/",
      "z",
    );
    expect([bar(), history.length]).toEqual(["/feed/", length]);
    expect(pages.pathFor(root("z"))).toBe("/pick/");
  });

  it("keeps its dialog and its address where the browser refuses the entry", async () => {
    const push = vi.spyOn(history, "pushState").mockImplementation(() => {
      throw new Error("rate limit");
    });
    const { layers, fired, pages } = make();
    await layers.open(null, "/photo/", "photo");
    push.mockRestore();
    expect(fired("partial:error")).toEqual([
      { kind: "op", op: "url", error: expect.any(Error) },
    ]);
    expect([layers.size(), bar(), pages.pathFor(root("photo"))]).toEqual([
      1,
      "/feed/",
      "/photo/",
    ]);
  });
});

describe("a layer as it closes", () => {
  it("accepts with the result of the caller", async () => {
    const { layers, closes, navigated } = make();
    await layers.open(null, "/w/", "z");
    layers.close({ result: { id: 42 } });
    expect(closes()).toEqual(['accepted {"id":42}']);
    expect([layers.size(), bar()]).toEqual([0, "/feed/"]);
    expect(navigated()).toEqual([
      ["/w/", "push"],
      ["/feed/", "replace"],
    ]);
  });

  it.each([
    [{ dismiss: true, reason: "cancel" }, "cancel"],
    [{ dismiss: true }, "dismissed"],
  ])("rejects by %j with the reason %s", async (detail, reason) => {
    const { layers, closes } = make();
    await layers.open(null, "/w/", "z");
    layers.close(detail);
    expect(closes()).toEqual([`dismissed ${reason}`]);
  });

  it("is the one the element is in, those above dismissed first, none for the page", async () => {
    const { layers, closes } = make();
    await layers.open(null, "/a/", "a");
    await layers.open(null, "/b/", "b");
    layers.close({ result: 1 }, body);
    expect(layers.size()).toBe(2);
    layers.close({ result: 1 }, root("a"));
    expect(closes()).toEqual(["dismissed parent", "accepted 1"]);
    layers.close({ result: 1 });
    expect(closes()).toHaveLength(2);
  });

  it("takes no dialog of the page itself for one of its own", async () => {
    body.innerHTML = "<dialog data-next-dialog><i></i></dialog>";
    const { layers } = make();
    await layers.open(null, "/a/", "a");
    layers.close({ result: 1 }, document.querySelector("i")!);
    expect(layers.size()).toBe(1);
  });

  it("answers one gesture of the browser, whatever comes after it", async () => {
    const { layers, gestures, closes } = make();
    await layers.open(null, "/w/", "z");
    gestures[0]!("escape");
    gestures[0]!("escape");
    expect([layers.size(), closes()]).toEqual([0, ["dismissed escape"]]);
  });

  it("by a gesture under another layer leaves that one and its head in place", async () => {
    const { layers, pages, gestures } = make();
    await layers.open(null, undefined, "lower");
    pages.head({ title: "Lower" });
    await layers.open(null, undefined, "upper");
    pages.head({ title: "Upper" });
    gestures[0]!("escape");
    expect([layers.size(), document.title]).toEqual([1, "Upper"]);
    layers.close({ result: 1 });
    expect(document.title).toBe("Feed");
  });

  it("by Back tells so, every layer over the entry included", async () => {
    const { layers, closes, navigated } = make();
    await layers.open(null, "/a/", "a");
    await layers.open(null, undefined, "bare");
    await traverse(-1);
    expect([layers.size(), bar()]).toEqual([0, "/feed/"]);
    expect(closes()).toEqual(["dismissed popstate", "dismissed popstate"]);
    expect(navigated().at(-1)).toEqual(["/feed/", "pop"]);
  });

  it("stops the requests of its dialog and its body", async () => {
    const abort = vi.fn();
    const sweep = vi.fn();
    const { layers, held, navigated } = makeHeld({ abort, sweep });
    const opening = layers.open(null, "/w/", "z");
    const [dialog] = dialogs();
    layers.close({ dismiss: true });
    expect(abort.mock.calls).toEqual([["layer:1"]]);
    expect(sweep.mock.calls).toEqual([[dialog]]);
    await held[0]!.answer(none("dropped"));
    await opening;
    expect([bar(), navigated()]).toEqual(["/feed/", []]);
  });

  it("fires next:removed once on the dialog, still in the document", async () => {
    const { layers } = make();
    await layers.open(null, "/w/", "z");
    const [dialog] = dialogs();
    const removed: [EventTarget | null, boolean][] = [];
    const note = ({ target }: Event): void =>
      void removed.push([target, (target as Element).isConnected]);
    document.addEventListener("next:removed", note);
    layers.close({ result: 1 });
    document.removeEventListener("next:removed", note);
    expect(removed).toEqual([[dialog, true]]);
  });

  it("refreshes the zones its opener names once accepted", async () => {
    const refresh = vi.fn();
    const { layers } = make({ refresh });
    const opener = link('data-next-accepted="list,count"');
    await layers.open(opener, "/w/", "z");
    layers.close({ dismiss: true });
    expect(refresh).not.toHaveBeenCalled();
    await layers.open(opener, "/w/", "z");
    layers.close({ result: 1 });
    expect(refresh.mock.calls).toEqual([["list,count"]]);
  });

  it("returns the focus to an element, and to none where the document has none", async () => {
    const opener = link();
    opener.focus();
    const { layers } = make();
    await layers.open(opener, "/w/", "z");
    layers.close({ result: 1 });
    expect(document.activeElement).toBe(opener);
    // jsdom always has an active element, so a proxy stands for a document without one.
    document.head.innerHTML = "";
    const blurred = new Proxy(document, {
      get(base, name) {
        if (name === "activeElement") return null;
        const value: unknown = Reflect.get(base, name);
        return typeof value === "function" ? (value.bind(base) as unknown) : value;
      },
    });
    const { layers: other } = make({ document: blurred });
    await other.open(null, "/w/", "z");
    expect(() => other.close({ result: 1 })).not.toThrow();
  });
});

describe("a body that does not come", () => {
  const failure = (status: number): Outcome => ({
    ...none("error"),
    error: { kind: "http", status, body: "" },
  });

  it("tears the layer down with the error of its fetch", async () => {
    const { layers, held, navigated, closes } = makeHeld();
    const opener = link();
    const opening = layers.open(opener, "/w/", "z");
    held[0]!.fail(new Error("boom"));
    await expect(opening).rejects.toThrow("boom");
    expect([layers.size(), bar()]).toEqual([0, "/feed/"]);
    expect([navigated(), closes()]).toEqual([[], []]);
    expect(opener.hasAttribute("aria-busy")).toBe(false);
  });

  it("tears down nothing more past a dismissal of its own", async () => {
    const abort = vi.fn();
    const { layers, held, gestures } = makeHeld({ abort });
    const opening = layers.open(null, "/w/", "z");
    gestures[0]!("escape");
    held[0]!.fail(new Error("boom"));
    await expect(opening).rejects.toThrow("boom");
    expect(abort).toHaveBeenCalledTimes(1);
  });

  it.each([
    [403, ["dismissed refused"]],
    [429, ["dismissed refused"]],
    [500, []],
  ])("closes the layer after a %i by %j", async (status, closed) => {
    const { layers, held, closes } = makeHeld();
    void layers.open(null, "/w/", "z");
    await held[0]!.answer(failure(status));
    expect(closes()).toEqual(closed);
    expect(bar()).toBe(closed.length ? "/feed/" : "/w/");
  });

  it("closes the layer ahead of the page its answer loads in its place", async () => {
    const { layers, held, closes } = makeHeld();
    void layers.open(link(), "/w/", "z");
    expect(held[0]!.errand.leaves!(resolved("/w/"))).toBe(true);
    expect([closes(), bar()]).toEqual([["dismissed refused"], "/feed/"]);
    await held[0]!.answer({ ...failure(403), leaving: true });
    expect(closes()).toHaveLength(1);
  });
});

describe("a step Back goes to", () => {
  // A layer at its second step, the visitor back on the entry of the first.
  async function back(html = "<input name=two>") {
    const made = makeHeld();
    void made.layers.open(null, "/one/#top", "z");
    await made.held[0]!.land(html);
    made.pages.move(root("z"), resolved("/two/"), "push");
    await traverse(-1);
    return made;
  }

  it("fetches its zone again on the queue of the layer", async () => {
    const { held, layers } = await back();
    expect(held[1]!.request).toEqual({
      url: resolved("/one/"),
      zone: "z",
      from: dialogs()[0],
      queue: "layer:1",
      turn: "page",
    });
    expect([layers.size(), bar()]).toEqual([1, "/one/#top"]);
  });

  it("takes the old content out as the new one lands, and the focus goes in", async () => {
    const { held, pages } = await back("<i></i><input name=two>");
    const removed: (string | null)[] = [];
    const note = ({ target }: Event): void =>
      void removed.push((target as Element).getAttribute("name"));
    document.addEventListener("next:removed", note);
    await held[1]!.land("<h2>One</h2>");
    document.removeEventListener("next:removed", note);
    expect(removed).toEqual([null, "two"]);
    expect(root("z").textContent).toBe("One");
    expect(pages.pathFor(root("z"))).toBe("/one/");
    expect(document.activeElement).toBe(document.querySelector("dialog h2"));
  });

  it("keeps the focus a control of it took by itself", async () => {
    const { held } = await back();
    held[1]!.errand.land!();
    root("z").innerHTML = "<h2>One</h2><input name=one>";
    document.querySelector<HTMLInputElement>("[name=one]")!.focus();
    await held[1]!.answer({ status: "ok", applied: true });
    expect(document.activeElement).toBe(document.querySelector("[name=one]"));
  });

  it.each<[string, Outcome]>([
    ["a refusal", { ...none("error"), error: { kind: "http", status: 403, body: "" } }],
    ["a failure", { ...none("error"), error: { kind: "http", status: 500, body: "" } }],
    ["a lost connection", { ...none("error"), error: { kind: "network", error: 1 } }],
  ])("closes the layer after %s", async (_name, outcome) => {
    const { held, closes } = await back();
    await held[1]!.answer(outcome);
    expect([closes(), bar()]).toEqual([["dismissed refused"], "/feed/"]);
  });

  it("closes the layer ahead of a redirect it follows", async () => {
    const { held, closes } = await back();
    expect(held[1]!.errand.leaves!(resolved("/login/"))).toBe(true);
    expect([closes(), bar()]).toEqual([["dismissed refused"], "/feed/"]);
    await held[1]!.answer({ ...none("ok"), leaving: true });
    expect(closes()).toHaveLength(1);
  });

  it("is never loaded as a page, which the visitor did not ask for", async () => {
    const { held } = await back();
    expect(held[1]!.errand.leaves!(resolved("/one/"))).toBe(false);
  });

  it("is dropped as the visitor comes back to the one on screen", async () => {
    const { held, layers, pages } = await back();
    await traverse(1);
    expect(held).toHaveLength(2);
    await held[1]!.answer(none("dropped"));
    expect([layers.size(), pages.pathFor(root("z")), bar()]).toEqual([
      1,
      "/two/",
      "/two/",
    ]);
  });

  it("is accepted by a mark that comes while the visitor stays on the other one", async () => {
    const { layers, closes } = await back();
    await traverse(1);
    root("z").innerHTML = "<p data-next-close='1'></p>";
    layers.scan(document);
    expect(closes()).toEqual(["accepted 1"]);
  });

  it("is accepted by a mark once the visitor is back on it ahead of its last part", async () => {
    const { held, pages, layers, closes } = await back();
    held[1]!.errand.land!();
    await traverse(1);
    await held[1]!.answer(none("dropped"));
    await traverse(-1);
    expect([pages.pathFor(root("z")), closes()]).toEqual(["/one/", []]);
    root("z").innerHTML = "<p data-next-close='1'></p>";
    layers.scan(document);
    expect(closes()).toEqual(["accepted 1"]);
  });

  it("is accepted by no mark it brings itself", async () => {
    const { held, layers, closes } = await back();
    held[1]!.errand.land!();
    root("z").innerHTML = "<p data-next-close='2'></p>";
    layers.scan(document);
    expect(closes()).toEqual([]);
  });

  it("leaves the focus to a layer above", async () => {
    const { held, layers } = await back();
    void layers.open(null, "/b/", "b");
    await held[2]!.land("<h2>B</h2>");
    await held[1]!.land("<h2>One</h2>");
    expect(document.activeElement?.textContent).toBe("B");
  });

  it("is none for a layer that is gone", async () => {
    const { layers, held } = makeHeld();
    await layers.open(null, undefined, "z");
    const [dialog] = dialogs();
    layers.close({ result: 1 });
    layers.step(dialog!, resolved("/one/"));
    expect(held).toEqual([]);
  });
});

describe("a zone marked done", () => {
  it.each<[string, () => Element, string, string[], number]>([
    ["outside every layer", () => body, '<p data-next-close="1"></p>', [], 2],
    [
      "twice in one layer",
      () => root("upper"),
      '<p data-next-close="1"></p><p data-next-close="2"></p>',
      ["accepted 1"],
      1,
    ],
    [
      "in a lower layer",
      () => root("lower"),
      '<p data-next-close="1"></p>',
      ["dismissed parent", "accepted 1"],
      0,
    ],
    ["by no JSON", () => root("upper"), '<p data-next-close="{done"></p>', [], 2],
  ])("%s closes as it says", async (_name, container, html, closed, left) => {
    const { layers, closes } = make();
    await layers.open(null, "/a/", "lower");
    await layers.open(null, "/b/", "upper");
    container().insertAdjacentHTML("beforeend", html);
    layers.scan(document);
    layers.scan(document);
    expect([closes(), layers.size()]).toEqual([closed, left]);
  });

  it("closes once the mark it came with was taken off and set again", async () => {
    const { layers, closes } = make();
    await layers.open(null, undefined, "z");
    root("z").innerHTML = '<p data-next-close="1"></p>';
    layers.scan(document);
    layers.applied();
    const mark = root("z").querySelector("p")!;
    mark.removeAttribute("data-next-close");
    layers.scan(document);
    expect(closes()).toEqual([]);
    mark.setAttribute("data-next-close", "2");
    layers.scan(document);
    expect(closes()).toEqual(["accepted 2"]);
  });
});

describe("a dismiss control", () => {
  async function filled(html: string) {
    const made = make();
    await made.layers.open(null, "/a/", "a");
    root("a").innerHTML = html;
    return made;
  }

  it.each([
    ["<button data-next-dismiss>x</button>", "button", "dialog"],
    ['<button data-next-dismiss="cancel"><span>x</span></button>', "span", "cancel"],
  ])("dismisses the layer from %s", async (html, target, reason) => {
    const { layers, closes } = await filled(`<div>${html}</div>`);
    const event = click(document.querySelector(`dialog ${target}`)!);
    expect([layers.size(), event.defaultPrevented]).toEqual([0, true]);
    expect(closes()).toEqual([`dismissed ${reason}`]);
  });

  it("keeps the layer for a cancelled click and one that hits no control", async () => {
    const { layers } = await filled("<p>body</p><button data-next-dismiss>x</button>");
    const button = document.querySelector("dialog button")!;
    button.addEventListener("click", (event) => event.preventDefault(), { once: true });
    click(button);
    const text = document.querySelector("dialog p")!;
    click(text);
    // A synthetic click may target a text node, which has no closest to walk.
    text.firstChild!.dispatchEvent(new Event("click", { bubbles: true }));
    expect(layers.size()).toBe(1);
  });

  it("closes the layer it sits in, not the one above it", async () => {
    const { layers } = await filled("<button data-next-dismiss>x</button>");
    await layers.open(null, "/b/", "b");
    click(root("a").querySelector("button")!);
    expect(layers.size()).toBe(1);
    expect(root("b")).not.toBeNull();
  });
});

describe("a toast", () => {
  const trays = (): Element[] => [...document.querySelectorAll("[data-next-toasts]")];

  it("is text in a tray the runtime builds and reuses, and builds anew once gone", () => {
    const { layers, fired } = make();
    const item = layers.toast("<img src=x>", "error");
    expect(item.innerHTML).toBe("&lt;img src=x&gt;");
    layers.toast("two", "info");
    expect(trays().map((el) => el.children.length)).toEqual([2]);
    expect(fired("next:toast")[0]).toEqual({
      text: "<img src=x>",
      variant: "error",
      element: item,
    });
    trays()[0]!.remove();
    layers.toast("three", "info");
    expect(trays().map((el) => el.textContent)).toEqual(["three"]);
  });

  it("goes to the tray of the top layer first, and a reset keeps that of the page", async () => {
    body.innerHTML = '<div data-next-toasts id="tray"></div>';
    const { layers } = make();
    expect(layers.toast("one", "info").parentElement!.id).toBe("tray");
    await layers.open(null, "/w/", "z");
    root("z").innerHTML = "<div data-next-toasts></div>";
    expect(layers.toast("two", "info").parentElement).toBe(root("z").firstChild);
    layers._reset();
    expect(document.getElementById("tray")).not.toBeNull();
  });
});

describe("a click on a layer link", () => {
  it("opens it at the address of the page the link is on", async () => {
    const { layers, held } = makeHeld();
    void layers.open(null, "/photo/", "photo");
    await held[0]!.land('<a href="?size=2" data-next-layer="next">go</a>');
    click(root("photo").querySelector("a")!);
    expect(held[1]!.request.url).toBe(resolved("/photo/?size=2"));
  });

  it.each<[string, MouseEventInit]>([
    ['href="/w/"', {}],
    ['href="/w/" data-next-layer=""', {}],
    ['data-next-layer="z"', {}],
    ['href="/w/" data-next-layer="z" target="_blank"', {}],
    ['href="/w/" data-next-layer="z" download', {}],
    ['href="/w/" data-next-layer="z"', { metaKey: true }],
    ['href="/w/" data-next-layer="z"', { ctrlKey: true }],
    ['href="/w/" data-next-layer="z"', { shiftKey: true }],
    ['href="/w/" data-next-layer="z"', { altKey: true }],
    ['href="/w/" data-next-layer="z"', { button: 1 }],
    ['href="https://elsewhere.example/" data-next-layer="z"', {}],
  ])("with %s and %o is left to the browser", (attrs, init) => {
    const { layers } = make();
    expect(click(link(attrs), init).defaultPrevented).toBe(false);
    expect(layers.size()).toBe(0);
  });

  it("does nothing once a handler of the link took it, or on no element", () => {
    const { layers } = make();
    const el = link();
    el.addEventListener("click", (event) => event.preventDefault());
    click(el);
    document.dispatchEvent(new Event("click"));
    expect(layers.size()).toBe(0);
  });

  it("is heard by one listener however often it is installed, and by none past a reset", () => {
    const { layers } = make();
    const end = layers.install(document);
    const el = link();
    click(el);
    expect(layers.size()).toBe(1);
    layers._reset();
    click(el);
    expect([layers.size(), dialogs().length]).toEqual([0, 0]);
    end();
  });
});

describe("the native dialog adapter", () => {
  // jsdom models a <dialog> as a bare element, so showModal and close are stood up
  // here while the dismiss listeners under test stay the real ones.
  function staged() {
    const dialog = document.createElement("dialog");
    Object.assign(dialog, {
      showModal(): void {
        dialog.open = true;
      },
      close(value?: string): void {
        dialog.open = false;
        if (value !== undefined) dialog.returnValue = value;
        dialog.dispatchEvent(new Event("close"));
      },
      returnValue: "",
    });
    body.append(dialog);
    const reasons: string[] = [];
    const focus = vi.spyOn(dialog, "focus");
    const control = nativeDialog().open(dialog, (reason) => reasons.push(reason));
    return { dialog, reasons, focus, control };
  }

  it("opens modally and leaves the focus to the layer stack", () => {
    const { dialog, focus } = staged();
    expect(dialog.open).toBe(true);
    expect(focus).not.toHaveBeenCalled();
  });

  it("reports Escape as a dismiss and keeps the dialog for the runtime to close", () => {
    const { dialog, reasons } = staged();
    const cancel = new Event("cancel", { cancelable: true });
    dialog.dispatchEvent(cancel);
    expect(reasons).toEqual(["escape"]);
    expect([cancel.defaultPrevented, dialog.open]).toEqual([true, true]);
  });

  it.each([
    ["saved", "saved"],
    [undefined, "dialog"],
  ])("reports a dialog-form close by %j as %s", (value, reason) => {
    const { dialog, reasons, control } = staged();
    dialog.close(value);
    control();
    expect([reasons, dialog.open]).toEqual([[reason], false]);
  });

  it("reads a click on the dialog itself as the backdrop, inner clicks as content", () => {
    const { dialog, reasons } = staged();
    dialog.innerHTML = "<p>body</p>";
    click(dialog.querySelector("p")!);
    expect(reasons).toEqual([]);
    click(dialog);
    expect(reasons).toEqual(["backdrop"]);
  });

  it("answers no close of the runtime and no gesture past it", () => {
    const { dialog, reasons, control } = staged();
    control();
    expect(dialog.open).toBe(false);
    click(dialog);
    expect(reasons).toEqual([]);
  });
});

describe("the focus a layer takes", () => {
  function dialogWith(html: string): HTMLDialogElement {
    body.innerHTML = `<dialog open>${html}</dialog>`;
    return document.querySelector("dialog")!;
  }

  it("is the autofocus control ahead of the heading, its ring left to the browser", () => {
    const dialog = dialogWith("<h2>Title</h2><input><button autofocus>go</button>");
    const control = dialog.querySelector<HTMLElement>("[autofocus]")!;
    const focus = vi.spyOn(control, "focus");
    focusIn(dialog);
    expect(document.activeElement).toBe(control);
    expect(focus).toHaveBeenCalledWith({ preventScroll: false });
  });

  it.each([
    ["<p>text</p><h3>Title</h3><button>go</button>", "h3"],
    ['<div role="heading" aria-level="2">Title</div><button>go</button>', "div"],
  ])("is the heading of %s without a ring", (html, tag) => {
    const dialog = dialogWith(html);
    const heading = dialog.querySelector<HTMLElement>(tag)!;
    const focus = vi.spyOn(heading, "focus");
    focusIn(dialog);
    expect(document.activeElement).toBe(heading);
    expect(focus).toHaveBeenCalledWith({ focusVisible: false, preventScroll: false });
    expect(heading.getAttribute("tabindex")).toBe("-1");
    heading.blur();
    expect(heading.hasAttribute("tabindex")).toBe(false);
  });

  it("falls back to the first control a user can reach", () => {
    const dialog = dialogWith(
      '<svg><use href="#logo"></use></svg><div tabindex="-1">scroll</div>' +
        '<input type="hidden" name="t"><button disabled>off</button>' +
        '<input id="name"><button>go</button>',
    );
    focusIn(dialog);
    expect(document.activeElement).toBe(dialog.querySelector("#name"));
  });

  it("is the dialog itself when it holds nothing to focus", () => {
    const dialog = dialogWith("<p>text</p>");
    // jsdom leaves a <dialog> unfocusable, so the call is the observable part.
    const focus = vi.spyOn(dialog, "focus");
    focusIn(dialog);
    expect(focus).toHaveBeenCalledWith({ focusVisible: false, preventScroll: false });
  });

  it.each([
    ["the heading of the body as it lands", () => undefined, "dialog h5"],
    [
      "where the visitor put it inside the body",
      () => document.querySelector<HTMLElement>("dialog input")!.focus(),
      "dialog input",
    ],
    [
      "where the visitor put it outside the layer",
      () => document.querySelector<HTMLElement>("#page")!.focus(),
      "#page",
    ],
  ])("is %s", async (_name, meanwhile, selector) => {
    body.innerHTML = '<input id="page">';
    const { layers, held } = makeHeld();
    const opening = layers.open(null, "/w/", "z");
    root("z").innerHTML = "<h5>Edit</h5><input>";
    meanwhile();
    await held[0]!.land();
    await opening;
    expect(document.activeElement).toBe(document.querySelector(selector));
  });

  it("stays in a layer opened above one whose body lands later", async () => {
    const { layers, held } = makeHeld();
    void layers.open(null, "/a/", "a");
    void layers.open(null, "/b/", "b");
    await held[1]!.land("<h2>B</h2>");
    await held[0]!.land("<h2>A</h2>");
    expect(document.activeElement?.textContent).toBe("B");
  });

  it("goes into a zone the server opened once its envelope filled it", async () => {
    const { layers } = make();
    await layers.open(null, undefined, "cart");
    root("cart").innerHTML = "<h2>Cart</h2>";
    layers.applied();
    const heading = document.querySelector<HTMLElement>("dialog h2")!;
    expect(document.activeElement).toBe(heading);
    heading.blur();
    layers.applied();
    expect(document.activeElement).toBe(body);
  });
});
