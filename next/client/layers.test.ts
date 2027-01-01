import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { HistoryAdapter } from "./apply";
import { createLayers, focusIn, nativeDialog } from "./layers";
import type { DialogAdapter, LayerDeps, PopStateAdapter } from "./layers";
import { createStack } from "./stack";
import type { Stack } from "./stack";
import { fireOf, landed, layerSeams, navigationOf, resolved } from "./test-doubles";
import type { Navigation } from "./navigation";
import { HEADER_ORIGIN, none, pageKey } from "./protocol";
import type { Dispatch } from "./protocol";

interface Dispatched {
  event: string;
  detail: Record<string, unknown>;
}

// A mock dialog adapter that records its dismiss callback so a test fires Esc,
// backdrop, or a dialog-form close without jsdom's missing showModal.
function mockDialog() {
  const dismissed: ((reason: string) => void)[] = [];
  const adapter: DialogAdapter = {
    open(dialog, onDismiss) {
      dialog.open = true;
      dismissed.push(onDismiss);
      return () => undefined;
    },
  };
  return { adapter, dismissed };
}

// Every stack registers here so the afterEach resets them all, leaking no dialogs.
const madeStacks: Stack[] = [];

type LayerFetch = (request: Parameters<LayerDeps["fetch"]>[0]) => Promise<void>;

// The runtime shares one navigation with the applier. A case that brings none gets
// one over its history seam, or over window.history. Its fetch lands each body.
function createTrackedLayers(
  deps: {
    fetch: LayerFetch;
    dispatch: Dispatch;
    navigation?: Navigation;
    history?: HistoryAdapter;
    popstate?: PopStateAdapter;
  } & Partial<Omit<LayerDeps, "fetch" | "fire" | "mark">>,
): Stack {
  const { dispatch, history, popstate, fetch: body, ...rest } = deps;
  const fetch: LayerDeps["fetch"] = (request) => body(request).then(() => none("ok"));
  const fire = fireOf(dispatch, deps.document);
  const navigation =
    deps.navigation ??
    navigationOf({
      dispatch,
      ...(deps.document !== undefined ? { document: deps.document } : {}),
      ...(history !== undefined ? { history } : {}),
    });
  const stack = createStack({
    fire,
    ...(deps.document !== undefined ? { document: deps.document } : {}),
    chunk: landed(createLayers),
    build: (factory) => factory({ ...layerSeams, ...rest, fetch, fire, navigation }),
    navigation,
    navigate: () => undefined,
  });
  const layers: Stack = { ...stack, install: (doc) => stack.install(doc, popstate) };
  madeStacks.push(layers);
  return layers;
}

afterEach(() => {
  for (const layers of madeStacks.splice(0)) layers._reset();
});

// The applier's commit as the body envelope is applied, the one point a layer's push
// is announced. A stack without an applier never reaches it on its own.
function landBody(navigation: Navigation, url: string, doc: Document = document): void {
  const commit = navigation.begin();
  commit.claim(pageKey(url, doc));
  commit.end();
}

function makeStackOn(doc: Document, history?: HistoryAdapter) {
  const dispatched: Dispatched[] = [];
  const fetched: { url: string; zone: string }[] = [];
  const { adapter, dismissed } = mockDialog();
  const dispatch = (event: string, detail: Record<string, unknown>): void => {
    dispatched.push({ event, detail });
  };
  const navigation = navigationOf({
    dispatch,
    document: doc,
    ...(history !== undefined ? { history } : {}),
  });
  const layers = createTrackedLayers({
    dispatch,
    fetch: async (request) => {
      fetched.push({ url: request.url, zone: request.zone });
      landBody(navigation, request.url, doc);
    },
    document: doc,
    dialog: adapter,
    navigation,
  });
  return { layers, dispatched, fetched, dismissed, navigation };
}

function makeStack() {
  return makeStackOn(document);
}

describe("layer stack", () => {
  let layers: Stack;
  let dispatched: Dispatched[];
  let fetched: { url: string; zone: string }[];
  let dismissed: ((reason: string) => void)[];

  beforeEach(() => {
    document.body.innerHTML = "";
    const made = makeStack();
    layers = made.layers;
    dispatched = made.dispatched;
    fetched = made.fetched;
    dismissed = made.dismissed;
  });

  it("builds the zone container before the request and GETs the body", async () => {
    await layers.open(null, "/wizard/", "access-wizard");
    expect(
      document.querySelector('dialog [data-next-zone="access-wizard"]'),
    ).not.toBeNull();
    expect(fetched).toEqual([{ url: resolved("/wizard/"), zone: "access-wizard" }]);
    expect(dispatched.some((d) => d.event === "partial:layer-opened")).toBe(true);
  });

  it("stamps data-next-dialog on the created dialog element", async () => {
    await layers.open(null, "/wizard/", "access-wizard");
    expect(document.querySelector("[data-next-dialog]")).not.toBeNull();
  });

  it("resolves a layer zone before the same-named page zone", async () => {
    document.body.innerHTML = '<div data-next-zone="z" id="page"></div>';
    await layers.open(null, "/w/", "z");
    const found = layers.resolveZone("z");
    expect(found).not.toBeNull();
    expect(found!.id).toBe("");
    expect(found!.closest("dialog")).not.toBeNull();
  });

  it("shares one history entry for nested layers with the same URL", async () => {
    const before = window.history.length;
    layers.install(document);
    await layers.open(null, "/w/", "outer");
    await layers.open(null, "/w/", "inner");
    expect(layers.size()).toBe(2);
    expect(window.history.length).toBe(before + 1);

    window.history.replaceState(null, "", "/feed/");
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(layers.size()).toBe(0);
  });

  it("pushes an own entry for a page that only a lower layer shows", async () => {
    window.history.replaceState(null, "", "/feed/");
    const before = window.history.length;
    layers.install(document);
    await layers.open(null, "/w/", "a");
    await layers.open(null, "/x/", "b");
    await layers.open(null, "/w/", "c");
    expect(window.history.length).toBe(before + 3);
    expect(window.location.pathname).toBe("/w/");

    window.history.replaceState(null, "", "/x/");
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(layers.size()).toBe(2);
    expect(window.location.pathname).toBe("/x/");
  });

  it("restores the URL below when a non-sharing layer closes", async () => {
    window.history.replaceState(null, "", "/feed/");
    await layers.open(null, "/w/", "a");
    await layers.open(null, "/x/", "b");
    await layers.open(null, "/w/", "c");

    layers.close({});
    expect(layers.size()).toBe(2);
    expect(window.location.pathname).toBe("/x/");
  });

  it("keeps the shared URL when the inner of two same-URL layers closes", async () => {
    window.history.replaceState(null, "", "/feed/");
    await layers.open(null, "/w/", "outer");
    await layers.open(null, "/w/", "inner");

    layers.close({});
    expect(layers.size()).toBe(1);
    expect(window.location.pathname).toBe("/w/");
  });

  it("drops a concurrent layer open for a URL whose first body is pending", async () => {
    let settle: (() => void) | undefined;
    const navigation = navigationOf({ dispatch: () => undefined });
    const pending = createTrackedLayers({
      dispatch: () => undefined,
      fetch: () => new Promise((resolve) => (settle = () => resolve(undefined))),
      document,
      dialog: mockDialog().adapter,
      navigation,
    });
    const first = pending.open(null, "/w/", "outer");

    await pending.open(null, "/w/", "inner");
    expect(pending.size()).toBe(1);
    settle?.();
    await first;
  });

  it("resolves a zone nested inside a layer container", async () => {
    await layers.open(null, "/w/", "outer");
    const container = document.querySelector('dialog [data-next-zone="outer"]')!;
    container.innerHTML = '<section data-next-zone="inner">x</section>';
    const found = layers.resolveZone("inner");
    expect(found).not.toBeNull();
    expect(found!.tagName).toBe("SECTION");
  });

  it("falls back to the page zone when no layer holds it", () => {
    document.body.innerHTML = '<div data-next-zone="only">page</div>';
    const found = layers.resolveZone("only");
    expect(found!.textContent).toBe("page");
  });

  it("the top-down walk continues past a layer that lacks the zone", async () => {
    document.body.innerHTML = '<div data-next-zone="only">page</div>';
    await layers.open(null, "/w/", "m");
    const found = layers.resolveZone("only");
    expect(found!.textContent).toBe("page");
  });

  it("accept fires layer-accepted with the result", async () => {
    await layers.open(null, "/wizard/", "access-wizard");
    layers.close({ result: { id: 42 } });
    const accepted = dispatched.find((d) => d.event === "partial:layer-accepted");
    expect(accepted?.detail.result).toEqual({ id: 42 });
    expect(layers.size()).toBe(0);
  });

  it("dismiss via the close verb fires layer-dismissed with the reason", async () => {
    await layers.open(null, "/w/", "z");
    layers.close({ dismiss: true, reason: "cancel" });
    const event = dispatched.find((d) => d.event === "partial:layer-dismissed");
    expect(event?.detail.reason).toBe("cancel");
    expect(layers.size()).toBe(0);
  });

  it("a browser dismiss gesture rejects the layer with its reason", async () => {
    await layers.open(null, "/w/", "z");
    dismissed[0]!("escape");
    const event = dispatched.find((d) => d.event === "partial:layer-dismissed");
    expect(event?.detail.reason).toBe("escape");
    expect(layers.size()).toBe(0);
  });

  it("toast renders text as textContent, never as HTML", () => {
    layers.toast("<img src=x onerror=alert(1)>", "error");
    const item = document.querySelector("[data-next-toasts] [data-next-toast]");
    expect(item?.querySelector("img")).toBeNull();
    expect(item?.textContent).toBe("<img src=x onerror=alert(1)>");
  });

  it("a delegated click on a layer link opens without breaking no-JS links", () => {
    const detach = layers.install(document);
    const plain = document.createElement("a");
    plain.setAttribute("href", "/page/");
    document.body.append(plain);
    const opener = document.createElement("a");
    opener.setAttribute("href", "/wizard/");
    opener.setAttribute("data-next-layer", "access-wizard");
    document.body.append(opener);
    const open = vi.spyOn(layers, "open");
    plain.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    expect(layers.size()).toBe(0);
    opener.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    expect(layers.size()).toBe(1);
    open.mockRestore();
    detach();
  });

  it("_reset closes open layers and drops the toast container", async () => {
    await layers.open(null, "/w/", "z");
    layers.toast("hi", "info");
    layers._reset();
    expect(layers.size()).toBe(0);
    expect(document.querySelector("[data-next-toasts]")).toBeNull();
    expect(document.querySelector("dialog")).toBeNull();
  });

  it("_reset tears down the delegated click and popstate listeners", () => {
    let popstateDetached = 0;
    const popstate: PopStateAdapter = {
      listen: () => () => {
        popstateDetached += 1;
      },
    };
    const local = createTrackedLayers({
      dispatch: () => undefined,
      fetch: async () => undefined,
      document,
      dialog: mockDialog().adapter,
      popstate,
    });
    local.install(document);
    local._reset();
    // _reset detaches popstate once and takes the delegated click off the document.
    expect(popstateDetached).toBe(1);
    const opener = document.createElement("a");
    opener.setAttribute("href", "/wizard/");
    opener.setAttribute("data-next-layer", "z");
    document.body.append(opener);
    opener.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    expect(local.size()).toBe(0);

    // A fresh install after the reset rebinds the handler.
    local.install(document);
    opener.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    expect(local.size()).toBe(1);
  });

  it("close on an empty stack is a no-op", () => {
    layers.close({ result: 1 });
    expect(dispatched.some((d) => d.event === "partial:layer-accepted")).toBe(false);
    expect(layers.size()).toBe(0);
  });

  it("a dismiss verb with no reason falls back to the dismissed reason", async () => {
    await layers.open(null, "/w/", "z");
    layers.close({ dismiss: true });
    const event = dispatched.find((d) => d.event === "partial:layer-dismissed");
    expect(event?.detail.reason).toBe("dismissed");
  });

  it("a second browser dismiss on an already-closed dialog is a no-op", async () => {
    await layers.open(null, "/w/", "z");
    dismissed[0]!("escape");
    const before = dispatched.filter(
      (d) => d.event === "partial:layer-dismissed",
    ).length;
    dismissed[0]!("escape");
    const after = dispatched.filter(
      (d) => d.event === "partial:layer-dismissed",
    ).length;
    expect(after).toBe(before);
  });

  it("closing a layer fires next:removed on the dialog so an island inside unmounts", async () => {
    await layers.open(null, "/w/", "z");
    const dialog = document.querySelector("[data-next-dialog]")!;
    const root = dialog.querySelector('[data-next-zone="z"]')!;
    const island = document.createElement("div");
    island.setAttribute("data-island", "");
    root.append(island);
    const removed: { target: Element; connected: boolean }[] = [];
    const unmounted: Element[] = [];
    const listener = (event: Event): void => {
      const node = event.target as Element;
      removed.push({ target: node, connected: node.isConnected });
      // The documented island adapter walks the detached root for its islands.
      const islands = node.matches("[data-island]")
        ? [node]
        : Array.from(node.querySelectorAll("[data-island]"));
      unmounted.push(...islands);
    };
    document.addEventListener("next:removed", listener);
    layers.close({ result: 1 });
    document.removeEventListener("next:removed", listener);
    expect(removed).toHaveLength(1);
    expect(removed[0]!.target).toBe(dialog);
    expect(removed[0]!.connected).toBe(true);
    expect(unmounted).toEqual([island]);
  });

  it("a double remove on one layer fires next:removed only once", async () => {
    let captured: HTMLDialogElement | null = null;
    const seen: ((reason: string) => void)[] = [];
    const adapter: DialogAdapter = {
      open(dialog, onDismiss) {
        captured = dialog;
        seen.push(onDismiss);
        return () => undefined;
      },
    };
    const local = createTrackedLayers({
      dispatch: () => undefined,
      fetch: async () => {
        // A dismiss gesture tears the layer down while this GET is in flight,
        // then the rejection lands open's catch on the already-spliced layer.
        seen[0]!("escape");
        throw new Error("boom");
      },
      document,
      dialog: adapter,
      history: { push: () => undefined, replace: () => undefined },
    });
    const removed: Element[] = [];
    const listener = (event: Event): void => {
      removed.push(event.target as Element);
    };
    document.addEventListener("next:removed", listener);
    await expect(local.open(null, "/w/", "z")).rejects.toThrow("boom");
    document.removeEventListener("next:removed", listener);
    expect(removed).toEqual([captured]);
    expect(local.size()).toBe(0);
  });

  it("returns focus only to an HTMLElement, skipping a null activeElement", async () => {
    // A document proxy whose activeElement is null exercises the focus guard's
    // false arm, which jsdom cannot reach since its activeElement is the body.
    const proxy = new Proxy(document, {
      get(base, prop) {
        if (prop === "activeElement") return null;
        const value = Reflect.get(base, prop);
        return typeof value === "function" ? value.bind(base) : value;
      },
    });
    const local = makeStackOn(proxy);
    await local.layers.open(null, "/w/", "z");
    expect(() => local.layers.close({ result: 1 })).not.toThrow();
    expect(local.layers.size()).toBe(0);
  });

  it("reuses the connected toast host across toasts", () => {
    layers.toast("one", "info");
    layers.toast("two", "info");
    const hosts = document.querySelectorAll("[data-next-toasts]");
    expect(hosts).toHaveLength(1);
    expect(hosts[0]!.children).toHaveLength(2);
  });

  it("rebuilds the toast host once it is detached from the document", () => {
    layers.toast("one", "info");
    document.querySelector("[data-next-toasts]")!.remove();
    layers.toast("two", "info");
    const hosts = document.querySelectorAll("[data-next-toasts]");
    expect(hosts).toHaveLength(1);
    expect(hosts[0]!.children).toHaveLength(1);
    expect(hosts[0]!.textContent).toBe("two");
  });

  it("puts a toast into the tray the page renders and builds none of its own", () => {
    document.body.innerHTML =
      '<div data-next-zone="chrome"><div data-next-toasts id="tray"></div></div>';
    const item = layers.toast("saved", "success");
    expect(document.querySelectorAll("[data-next-toasts]")).toHaveLength(1);
    expect(item.parentElement!.id).toBe("tray");
  });

  it("prefers a tray inside the top layer over the page tray", async () => {
    document.body.innerHTML = '<div data-next-toasts id="page"></div>';
    await layers.open(null, "/w/", "z");
    const modalTray = document.createElement("div");
    modalTray.setAttribute("data-next-toasts", "");
    document.querySelector('dialog [data-next-zone="z"]')!.append(modalTray);
    expect(layers.toast("saved", "info").parentElement).toBe(modalTray);
  });

  it("returns the toast item and carries it on the next:toast detail", () => {
    const item = layers.toast("saved", "success");
    const event = dispatched.find((d) => d.event === "next:toast");
    expect(item.getAttribute("data-next-toast")).toBe("success");
    expect(event?.detail).toEqual({ text: "saved", variant: "success", element: item });
  });

  it("_reset leaves a tray the page rendered in place", () => {
    document.body.innerHTML = '<div data-next-toasts id="tray"></div>';
    layers.toast("hi", "info");
    layers._reset();
    expect(document.getElementById("tray")).not.toBeNull();
  });

  it("ignores a click whose target is not an Element", () => {
    const detach = layers.install(document);
    const event = new Event("click", { bubbles: true });
    Object.defineProperty(event, "target", { value: null });
    expect(() => document.dispatchEvent(event)).not.toThrow();
    expect(layers.size()).toBe(0);
    detach();
  });

  it("treats a layer link with an empty zone as a plain navigation", () => {
    const detach = layers.install(document);
    const opener = document.createElement("a");
    opener.setAttribute("href", "/wizard/");
    opener.setAttribute("data-next-layer", "");
    document.body.append(opener);
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    opener.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(false);
    expect(layers.size()).toBe(0);
    detach();
  });

  it.each([
    { metaKey: true },
    { ctrlKey: true },
    { shiftKey: true },
    { altKey: true },
    { button: 1 },
  ])("leaves a layer link clicked with %o to the browser", (init) => {
    const detach = layers.install(document);
    const opener = document.createElement("a");
    opener.setAttribute("href", "/wizard/");
    opener.setAttribute("data-next-layer", "z");
    document.body.append(opener);
    const event = new MouseEvent("click", { bubbles: true, cancelable: true, ...init });
    opener.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(false);
    expect(layers.size()).toBe(0);
    detach();
  });

  it.each([['target="_blank"'], ["download"]])(
    "leaves a layer link carrying %s to the browser",
    (attr) => {
      const detach = layers.install(document);
      document.body.innerHTML = `<a href="/wizard/" data-next-layer="z" ${attr}>go</a>`;
      const event = new MouseEvent("click", { bubbles: true, cancelable: true });
      document.querySelector("a")!.dispatchEvent(event);
      expect(event.defaultPrevented).toBe(false);
      expect(layers.size()).toBe(0);
      detach();
    },
  );

  it("opens no layer for a click a handler on the link already cancelled", () => {
    const detach = layers.install(document);
    const opener = document.createElement("a");
    opener.setAttribute("href", "/wizard/");
    opener.setAttribute("data-next-layer", "z");
    opener.addEventListener("click", (e) => e.preventDefault());
    document.body.append(opener);
    opener.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    expect(layers.size()).toBe(0);
    detach();
  });

  it("install replaces a prior delegated handler", () => {
    const first = layers.install(document);
    const second = layers.install(document);
    const opener = document.createElement("a");
    opener.setAttribute("href", "/wizard/");
    opener.setAttribute("data-next-layer", "z");
    document.body.append(opener);
    opener.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    // The first install was torn down by the second, so a single open fires.
    expect(layers.size()).toBe(1);
    expect(first).not.toBe(second);
    second();
  });

  it("the teardown is idempotent across the popstate listener", () => {
    let detached = 0;
    const popstate: PopStateAdapter = {
      listen: () => () => {
        detached += 1;
      },
    };
    const local = createTrackedLayers({
      dispatch: () => undefined,
      fetch: async () => undefined,
      document,
      dialog: mockDialog().adapter,
      popstate,
    });
    const teardown = local.install(document);
    teardown();
    teardown();
    expect(detached).toBe(1);
  });
});

describe("closing a layer restores the title captured at open", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
    document.title = "Feed";
  });

  it("open leaves the title alone", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/photos/1/", "photo");
    expect(document.title).toBe("Feed");
  });

  it("a title change while open is reverted by a programmatic close", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/photos/1/", "photo");
    document.title = "Photo";
    layers.close({ result: 1 });
    expect(document.title).toBe("Feed");
  });

  it("a browser dismiss gesture restores the title too", async () => {
    const { layers, dismissed } = makeStack();
    await layers.open(null, "/photos/1/", "photo");
    document.title = "Photo";
    dismissed[0]!("escape");
    expect(document.title).toBe("Feed");
  });

  it("nested layers restore the intermediate title, then the page title", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/photos/1/", "photo");
    document.title = "Photo";
    await layers.open(null, undefined, "edit");
    document.title = "Edit";
    layers.close({ dismiss: true, reason: "cancel" });
    expect(document.title).toBe("Photo");
    layers.close({ result: 1 });
    expect(document.title).toBe("Feed");
  });

  it("_reset closes top-down, so the page title is what remains", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/photos/1/", "photo");
    document.title = "Photo";
    await layers.open(null, undefined, "edit");
    document.title = "Edit";
    layers._reset();
    expect(document.title).toBe("Feed");
  });
});

describe("a meta op keeps to the page it was rendered for", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
    window.history.replaceState(null, "", "/inbox/");
    document.title = "Inbox (0)";
  });

  it("sets the title directly while no layer is open", () => {
    const { layers } = makeStack();
    layers.head({ title: "Inbox (3)" }, "/inbox/");
    expect(document.title).toBe("Inbox (3)");
  });

  it("a layer's own meta lasts only as long as the layer", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/inbox/7/", "mail");
    layers.head({ title: "Mail 7" }, "/inbox/7/");
    expect(document.title).toBe("Mail 7");
    layers.close({ result: 1 });
    expect(document.title).toBe("Inbox (0)");
  });

  it("a meta with no page belongs to the top layer", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/inbox/7/", "mail");
    layers.head({ title: "Saved" }, undefined);
    expect(document.title).toBe("Saved");
    layers.close({ result: 1 });
    expect(document.title).toBe("Inbox (0)");
  });

  it("a meta for a page no longer on the stack is dropped", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/inbox/7/", "mail");
    layers.head({ title: "Elsewhere" }, "/other/");
    expect(document.title).toBe("Inbox (0)");
    layers.close({ result: 1 });
    layers.head({ title: "Mail 7" }, "/inbox/7/");
    expect(document.title).toBe("Inbox (0)");
  });

  it("a host meta under a titled layer waits for the close", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/inbox/7/", "mail");
    layers.head({ title: "Mail 7" }, "/inbox/7/");
    layers.head({ title: "Inbox (3)" }, "/inbox/");
    expect(document.title).toBe("Mail 7");
    layers.close({ result: 1 });
    expect(document.title).toBe("Inbox (3)");
  });

  it("a host meta under an untitled layer shows at once and survives", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/inbox/7/", "mail");
    layers.head({ title: "Inbox (3)" }, "/inbox/");
    expect(document.title).toBe("Inbox (3)");
    layers.close({ dismiss: true, reason: "escape" });
    expect(document.title).toBe("Inbox (3)");
  });

  it("nested layers each restore the newest title of the layer below", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/inbox/7/", "mail");
    layers.head({ title: "Mail 7" }, "/inbox/7/");
    await layers.open(null, "/inbox/7/reply/", "reply");
    layers.head({ title: "Reply" }, "/inbox/7/reply/");
    layers.head({ title: "Inbox (3)" }, "/inbox/");
    layers.head({ title: "Mail 7 (read)" }, "/inbox/7/");
    expect(document.title).toBe("Reply");
    layers.close({ result: 1 });
    expect(document.title).toBe("Mail 7 (read)");
    layers.close({ result: 1 });
    expect(document.title).toBe("Inbox (3)");
  });

  it("a host meta passes through an untitled middle layer", async () => {
    const { layers } = makeStack();
    await layers.open(null, undefined, "bare");
    await layers.open(null, "/inbox/7/", "mail");
    layers.head({ title: "Mail 7" }, "/inbox/7/");
    layers.head({ title: "Inbox (3)" }, "/inbox/");
    expect(document.title).toBe("Mail 7");
    layers.close({ result: 1 });
    expect(document.title).toBe("Inbox (3)");
    layers.close({ result: 1 });
    expect(document.title).toBe("Inbox (3)");
  });

  it("_reset lands on the host's newest title", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/inbox/7/", "mail");
    layers.head({ title: "Mail 7" }, "/inbox/7/");
    await layers.open(null, "/inbox/7/reply/", "reply");
    layers.head({ title: "Inbox (3)" }, "/inbox/");
    layers._reset();
    expect(document.title).toBe("Inbox (3)");
  });
});

describe("layer requests carry the host origin", () => {
  interface Request {
    url: string;
    zone: string;
    headers?: Record<string, string>;
  }

  function makeOriginStack() {
    const requests: Request[] = [];
    const layers = createTrackedLayers({
      dispatch: () => undefined,
      fetch: async (request) => {
        requests.push(request);
      },
      document,
      dialog: { open: () => () => undefined },
    });
    return { layers, requests };
  }

  beforeEach(() => {
    document.body.innerHTML = "";
    window.history.replaceState(null, "", "/host/page/");
  });

  it("stamps X-Next-Origin with the host page on the body GET", async () => {
    const { layers, requests } = makeOriginStack();
    await layers.open(null, "/wizard/identity/", "access-wizard");
    expect(requests[0]!.headers?.[HEADER_ORIGIN]).toBe("/host/page/");
    expect(requests[0]!.zone).toBe("access-wizard");
  });

  it("keeps the host query string in the origin", async () => {
    window.history.replaceState(null, "", "/host/page/?window=1h");
    const { layers, requests } = makeOriginStack();
    await layers.open(null, "/wizard/identity/", "access-wizard");
    expect(requests[0]!.headers?.[HEADER_ORIGIN]).toBe("/host/page/?window=1h");
  });
});

describe("a zone marked done accepts the layer that holds it", () => {
  let layers: Stack;
  let dispatched: Dispatched[];
  let refreshed: string[];

  beforeEach(() => {
    document.body.innerHTML = "";
    window.history.replaceState(null, "", "/host/");
    dispatched = [];
    refreshed = [];
    layers = createTrackedLayers({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      fetch: async () => undefined,
      refresh: (names) => void refreshed.push(names),
      document,
      dialog: mockDialog().adapter,
    });
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  function closes(): string[] {
    return dispatched.flatMap(({ event, detail }) =>
      event === "partial:layer-accepted"
        ? [`accepted ${JSON.stringify(detail.result)}`]
        : event === "partial:layer-dismissed"
          ? [`dismissed ${String(detail.reason)}`]
          : [],
    );
  }

  function rootOf(zone: string): Element {
    return document.querySelector(`dialog [data-next-zone="${zone}"]`)!;
  }

  it("accepts with the parsed result and refreshes the zones the opener names", async () => {
    const opener = document.createElement("a");
    opener.setAttribute("data-next-accepted", "request-list,request-count");
    document.body.append(opener);
    await layers.open(opener, "/export/", "export");
    rootOf("export").innerHTML = `<p data-next-close='{"id":42}'>done</p>`;
    layers.scan(rootOf("export"));
    expect(closes()).toEqual(['accepted {"id":42}']);
    expect(refreshed).toEqual(["request-list,request-count"]);
    expect(layers.size()).toBe(0);
  });

  it.each<[string, () => Element, string, string[], number]>([
    [
      "an element outside every layer closes nothing",
      () => document.body,
      '<p data-next-close="1"></p>',
      [],
      2,
    ],
    [
      "two marked elements close their layer once",
      () => rootOf("upper"),
      '<p data-next-close="1"></p><p data-next-close="2"></p>',
      ["accepted 1"],
      1,
    ],
    [
      "a marked lower layer dismisses the one above it first",
      () => rootOf("lower"),
      '<p data-next-close="1"></p>',
      ["dismissed parent", "accepted 1"],
      0,
    ],
    [
      "an unreadable value closes nothing",
      () => rootOf("upper"),
      '<p data-next-close="{done"></p>',
      [],
      2,
    ],
  ])("%s", async (_name, container, html, closed, left) => {
    await layers.open(null, "/a/", "lower");
    await layers.open(null, "/b/", "upper");
    container().insertAdjacentHTML("beforeend", html);
    layers.scan(document);
    expect(closes()).toEqual(closed);
    expect(layers.size()).toBe(left);
  });
});

describe("urlFor resolves the page that owns an element", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
    window.history.replaceState(null, "", "/feed/");
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("answers the current URL when no layer is open", () => {
    const { layers } = makeStack();
    const el = document.createElement("div");
    document.body.append(el);
    expect(layers.urlFor(el)).toBe("/feed/");
  });

  it("answers the pushed URL for an element inside an open layer", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/photos/1/", "photo");
    const root = document.querySelector('dialog [data-next-zone="photo"]')!;
    root.innerHTML = "<span>inside</span>";
    expect(layers.urlFor(root.querySelector("span")!)).toBe("/photos/1/");
  });

  it("answers the bottom layer's host for an element outside every layer", async () => {
    const { layers } = makeStack();
    const el = document.createElement("div");
    document.body.append(el);
    await layers.open(null, "/photos/1/", "photo");
    expect(window.location.pathname).toBe("/photos/1/");
    expect(layers.urlFor(el)).toBe("/feed/");
  });

  it("keeps the host query string for a base-page element under a layer", async () => {
    window.history.replaceState(null, "", "/feed/?page=2");
    const { layers } = makeStack();
    const el = document.createElement("div");
    document.body.append(el);
    await layers.open(null, "/photos/1/", "photo");
    expect(layers.urlFor(el)).toBe("/feed/?page=2");
  });

  it("hostFor answers the opening host for an element inside a layer", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/photos/1/", "photo");
    const root = document.querySelector('dialog [data-next-zone="photo"]')!;
    root.innerHTML = "<form></form>";
    expect(layers.hostFor(root.querySelector("form")!)).toBe("/feed/");
  });

  it("hostFor answers nothing for an element outside every layer", async () => {
    const { layers } = makeStack();
    const el = document.createElement("form");
    document.body.append(el);
    await layers.open(null, "/photos/1/", "photo");
    expect(layers.hostFor(el)).toBeUndefined();
  });

  it("answers the page under it for an element inside a seeded layer", async () => {
    const { layers } = makeStack();
    await layers.open(null, undefined, "cart");
    const root = document.querySelector('dialog [data-next-zone="cart"]')!;
    root.innerHTML = "<span>inside</span>";
    const inside = root.querySelector("span")!;
    window.history.replaceState(null, "", "/feed/?q=x");
    for (const el of [inside, document.body])
      expect(layers.urlFor(el)).toBe("/feed/?q=x");
    expect(layers.hostFor(inside)).toBe("/feed/?q=x");
  });

  it("answers a filtered layer for the seeded one over it", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/photos/", "photos");
    await layers.open(null, undefined, "cart");
    const [photos, cart] = document.querySelectorAll("dialog");
    expect(layers.rewrite(photos!, "/photos/?q=x")).toBe(true);
    expect(layers.urlFor(cart!)).toBe("/photos/?q=x");
    expect(layers.hostFor(cart!)).toBe("/photos/?q=x");
    expect(layers.urlFor(document.body)).toBe("/feed/");
  });
});

describe("page-scoped zone resolution", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
    window.history.replaceState(null, "", "/host/");
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("a host-page patch resolves the base zone, not the layer twin", async () => {
    document.body.innerHTML = '<div data-next-zone="dup" id="page">page</div>';
    const { layers } = makeStack();
    await layers.open(null, "/modal/", "dup");
    const found = layers.resolveZone("dup", layers.showing("/host/"), true);
    expect(found!.id).toBe("page");
  });

  it("resolveSelector prefers the topmost layer's match over the page", async () => {
    document.body.innerHTML = '<form data-next-action="u1" id="page-form"></form>';
    const { layers } = makeStack();
    await layers.open(null, "/modal/", "dup");
    const root = document.querySelector('dialog [data-next-zone="dup"]')!;
    root.innerHTML = '<form data-next-action="u1" id="modal-form"></form>';
    const found = layers.resolveSelector('[data-next-action="u1"]');
    expect(found!.id).toBe("modal-form");
  });

  it("resolveSelector falls back to the document with no layer match", async () => {
    document.body.innerHTML = '<form data-next-action="u1" id="page-form"></form>';
    const { layers } = makeStack();
    await layers.open(null, "/modal/", "dup");
    const found = layers.resolveSelector('[data-next-action="u1"]');
    expect(found!.id).toBe("page-form");
  });

  it("the base-page lookup skips a same-named zone inside a dialog", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/modal/", "dup");
    const late = document.createElement("div");
    late.setAttribute("data-next-zone", "dup");
    late.id = "late";
    document.body.append(late);
    const found = layers.resolveZone("dup", document.body, true);
    expect(found!.id).toBe("late");
  });

  it("a base-page lookup answers null when the zone lives only in the layer", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/modal/", "dup");
    expect(layers.resolveZone("dup", document.body, true)).toBeNull();
  });

  it("a layer-page patch resolves the layer's own container", async () => {
    document.body.innerHTML = '<div data-next-zone="dup" id="page">page</div>';
    const { layers } = makeStack();
    await layers.open(null, "/modal/", "dup");
    const found = layers.resolveZone("dup", layers.showing("/modal/"), true);
    expect(found!.closest("dialog")).not.toBeNull();
  });

  it("a layer-page lookup stays inside its layer when the zone is missing", async () => {
    document.body.innerHTML = '<div data-next-zone="dup" id="page">page</div>';
    const { layers } = makeStack();
    await layers.open(null, "/modal/", "m");
    const layer = layers.showing("/modal/")!;
    expect(layers.resolveZone("dup", layer, true)).toBeNull();
  });

  it("a page matching no open scope degrades to the top-down walk", async () => {
    document.body.innerHTML = '<div data-next-zone="dup" id="page">page</div>';
    const { layers } = makeStack();
    await layers.open(null, "/modal/", "dup");
    const nowhere = layers.showing("/elsewhere/");
    expect(nowhere).toBeUndefined();
    const found = layers.resolveZone("dup", nowhere, true);
    expect(found!.closest("dialog")).not.toBeNull();
  });

  it("a base-page lookup with no layers open answers the page zone", () => {
    document.body.innerHTML = '<div data-next-zone="solo" id="s">x</div>';
    const { layers } = makeStack();
    const found = layers.resolveZone("solo", layers.showing("/host/"), true);
    expect(found!.id).toBe("s");
  });

  describe("over a page and two layers", () => {
    const text = (name: string, at: string): string =>
      `<i data-next-zone="${name}">${at}</i>`;

    async function opened(): Promise<{ layers: Stack; pages: Element[] }> {
      document.body.innerHTML = text("every", "page") + text("under", "page");
      const { layers } = makeStack();
      await layers.open(null, "/modal/", "m");
      await layers.open(null, undefined, "m");
      const [lower, upper] = document.querySelectorAll("dialog");
      lower!.insertAdjacentHTML("beforeend", text("every", "lower"));
      lower!.insertAdjacentHTML("beforeend", text("under", "lower"));
      upper!.insertAdjacentHTML("beforeend", text("every", "upper"));
      return { layers, pages: [document.body, lower!, upper!] };
    }

    it.each([
      ["every", ["page", "lower", "upper"], ["page", "lower", "upper"]],
      ["under", ["page", "lower", "lower"], ["page", "lower", undefined]],
    ])(
      "a zone named %j is looked for on the named page first, and there alone if asked",
      async (name, first, alone) => {
        const { layers, pages } = await opened();
        const at = (page?: Element, only?: boolean): string | undefined =>
          layers.resolveZone(name, page, only)?.textContent;
        expect(pages.map((page) => at(page))).toEqual(first);
        expect(pages.map((page) => at(page, true))).toEqual(alone);
        expect(at()).toBe(name === "every" ? "upper" : "lower");
      },
    );

    it("a layer closed since is skipped, or finds nothing when asked for alone", async () => {
      const { layers, pages } = await opened();
      layers.close({ dismiss: true });
      const gone = pages[2]!;
      expect(gone.isConnected).toBe(false);
      expect(layers.resolveZone("every", gone)!.textContent).toBe("lower");
      expect(layers.resolveZone("every", gone, true)).toBeNull();
    });
  });

  it.each([
    ["its own dialog marked by the page", "data-next-dialog"],
    ["its own dialog without a mark", ""],
  ])("%s stays part of the base page", async (_name, mark) => {
    document.body.innerHTML = `<dialog ${mark}><i data-next-zone="own"></i></dialog>`;
    const el = document.querySelector("i")!;
    const { layers } = makeStack();
    await layers.open(null, "/modal/", "m");
    expect(layers.resolveZone("own")).toBe(el);
    expect(layers.resolveZone("own", document.body, true)).toBe(el);
    expect(layers.urlFor(el)).toBe("/host/");
    expect(layers.hostFor(el)).toBeUndefined();
    layers.close({ result: 1 }, el);
    expect(layers.size()).toBe(1);
  });
});

describe("the page an address names", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
    window.history.replaceState(null, "", "/host/?q=1");
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("marks each layer with a name of its own", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/a/", "a");
    await layers.open(null, "/b/", "b");
    const marks = [...document.querySelectorAll("dialog")].map((el) =>
      el.getAttribute("data-next-dialog"),
    );
    expect(marks).toEqual(["layer:1", "layer:2"]);
  });

  it("is the topmost one on exactly that address, a bare layer on none", async () => {
    const { layers } = makeStack();
    expect(layers.showing("/host/?q=1")).toBe(document.body);
    await layers.open(null, "/a/", "a");
    await layers.open(null, "/a/", "b");
    await layers.open(null, undefined, "cart");
    const [, upper] = document.querySelectorAll("dialog");
    expect(layers.showing("/a/")).toBe(upper);
    expect(layers.showing(`${location.origin}/a/#top`)).toBe(upper);
    expect(layers.showing("/host/?q=1")).toBe(document.body);
    expect(layers.showing("/host/")).toBeUndefined();
    expect(layers.showing("/a/?q=1")).toBeUndefined();
  });

  it("is the page asking when a layer stands on the very address of its host", async () => {
    document.title = "Host";
    const { layers } = makeStack();
    await layers.open(null, "/host/?q=1", "a");
    const dialog = document.querySelector("dialog")!;
    expect(layers.showing("/host/?q=1")).toBe(dialog);
    layers.head({ title: "Layer" }, "/host/?q=1", dialog);
    expect(document.title).toBe("Layer");
    layers.head({ title: "Saved" }, "/host/?q=1", document.body);
    expect(document.title).toBe("Layer");
    layers.close({ result: 1 });
    expect(document.title).toBe("Saved");
  });

  it("shuts the layer of an address, and none for an address no layer shows", async () => {
    const { layers, dispatched } = makeStack();
    await layers.open(null, "/a/", "a");
    await layers.open(null, "/b/", "b");
    layers.close({ result: 1 }, undefined, "/gone/");
    layers.close({ result: 1 }, undefined, "/host/?q=1");
    layers.close({ result: 1 }, document.body, "/a/");
    expect(layers.size()).toBe(2);
    layers.close({ result: 1 }, undefined, "/a/");
    const ends = dispatched.filter(({ event }) => /accepted|dismissed/.test(event));
    expect(ends).toEqual([
      { event: "partial:layer-dismissed", detail: { reason: "parent" } },
      { event: "partial:layer-accepted", detail: { result: 1 } },
    ]);
    expect(layers.size()).toBe(0);
  });
});

describe("a layer whose push throws stays open without an entry", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
    window.history.replaceState(null, "", "/feed/");
  });

  it("reports the failed push and closes without writing history", async () => {
    const replaced: string[] = [];
    const { layers, dispatched } = makeStackOn(document, {
      push: () => {
        throw new Error("pushState rate limited");
      },
      replace: (href) => replaced.push(href),
    });
    const opener = document.createElement("a");
    document.body.append(opener);
    await layers.open(opener, "/photos/1/", "photo");
    expect(layers.size()).toBe(1);
    expect(opener.hasAttribute("aria-busy")).toBe(false);
    const error = dispatched.find((d) => d.event === "partial:error");
    expect(error?.detail).toMatchObject({ kind: "op", op: "url" });
    layers.close({ result: 1 });
    expect(replaced).toEqual([]);
    expect(dispatched.some((d) => d.event === "next:navigated")).toBe(false);
  });

  it("a popstate of another entry leaves the layer that pushed nothing open", async () => {
    let handler: (() => void) | null = null;
    const dispatch = (): void => undefined;
    const navigation = navigationOf({
      dispatch,
      document,
      history: {
        push: () => {
          throw new Error("pushState rate limited");
        },
        replace: () => undefined,
      },
    });
    const layers = createTrackedLayers({
      dispatch,
      fetch: async () => undefined,
      document,
      dialog: mockDialog().adapter,
      popstate: {
        listen(h) {
          handler = h;
          return () => {
            handler = null;
          };
        },
      },
      navigation,
    });
    layers.install(document);
    await layers.open(null, "/photos/1/", "photo");
    handler!();
    expect(layers.size()).toBe(1);
  });
});

describe("a server-initiated open seeds a zone, an href, both, or neither", () => {
  function makeSeedStack() {
    const dispatched: Dispatched[] = [];
    const fetched: string[] = [];
    const pushed: string[] = [];
    const layers = createTrackedLayers({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      fetch: async (request) => {
        fetched.push(request.url);
      },
      document,
      dialog: mockDialog().adapter,
      history: { push: (href) => pushed.push(href), replace: () => undefined },
    });
    return { layers, dispatched, fetched, pushed };
  }

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("a zone-only open names the container and fetches no body", async () => {
    const { layers, dispatched, fetched, pushed } = makeSeedStack();
    await layers.open(null, undefined, "cart");
    expect(document.querySelector('dialog [data-next-zone="cart"]')).not.toBeNull();
    expect(fetched).toEqual([]);
    expect(pushed).toEqual([]);
    expect(dispatched.some((d) => d.event === "partial:layer-opened")).toBe(true);
    expect(layers.size()).toBe(1);
  });

  it("an href without a zone is ignored and shows a bare modal", async () => {
    const { layers, fetched, pushed } = makeSeedStack();
    await layers.open(null, "/w/");
    expect(document.querySelector("[data-next-dialog]")).not.toBeNull();
    expect(document.querySelector("dialog [data-next-zone]")).toBeNull();
    expect(fetched).toEqual([]);
    expect(pushed).toEqual([]);
  });

  it("an empty open shows a bare modal with no zone, fetch, or history entry", async () => {
    const { layers, dispatched, fetched, pushed } = makeSeedStack();
    await layers.open(null);
    expect(document.querySelector("[data-next-dialog]")).not.toBeNull();
    expect(document.querySelector("dialog [data-next-zone]")).toBeNull();
    expect(fetched).toEqual([]);
    expect(pushed).toEqual([]);
    expect(dispatched.some((d) => d.event === "partial:layer-opened")).toBe(true);
  });
});

describe("layer intercepting URL lifecycle", () => {
  let layers: Stack;
  let dispatched: Dispatched[];
  let fire: () => void;

  beforeEach(() => {
    document.body.innerHTML = "";
    window.history.replaceState(null, "", "/feed/");
    dispatched = [];
    let handler: (() => void) | null = null;
    const popstate: PopStateAdapter = {
      listen(h) {
        handler = h;
        return () => {
          handler = null;
        };
      },
    };
    const dispatch = (event: string, detail: Record<string, unknown>): void => {
      dispatched.push({ event, detail });
    };
    const navigation = navigationOf({ dispatch, document });
    layers = createTrackedLayers({
      dispatch,
      fetch: async (request) => landBody(navigation, request.url),
      document,
      dialog: mockDialog().adapter,
      popstate,
      navigation,
    });
    layers.install(document);
    fire = () => handler?.();
  });

  function navigated(): Record<string, unknown>[] {
    return dispatched.filter((d) => d.event === "next:navigated").map((d) => d.detail);
  }

  it("pushes the honest URL of the layer body on open", async () => {
    await layers.open(null, "/photos/1/", "photo");
    expect(window.location.pathname).toBe("/photos/1/");
    expect(layers.size()).toBe(1);
  });

  it("closes the top layer when Back moves past its pushed URL", async () => {
    await layers.open(null, "/photos/1/", "photo");
    window.history.replaceState(null, "", "/feed/");
    fire();
    expect(layers.size()).toBe(0);
    expect(
      dispatched.some(
        (d) => d.event === "partial:layer-dismissed" && d.detail.reason === "popstate",
      ),
    ).toBe(true);
  });

  it("replaces the URL back to the host on a programmatic accept", async () => {
    await layers.open(null, "/photos/1/", "photo");
    layers.close({ result: { id: 1 } });
    expect(layers.size()).toBe(0);
    expect(window.location.pathname).toBe("/feed/");
  });

  it("replaces the URL back to the host on a programmatic dismiss", async () => {
    await layers.open(null, "/photos/1/", "photo");
    layers.close({ dismiss: true, reason: "escape" });
    expect(layers.size()).toBe(0);
    expect(window.location.pathname).toBe("/feed/");
  });

  it("a close restores the fragment the host page stood on", async () => {
    window.history.replaceState(null, "", "/feed/#post-3");
    await layers.open(null, "/photos/1/", "photo");
    layers.close({ dismiss: true, reason: "escape" });
    expect(window.location.pathname + window.location.hash).toBe("/feed/#post-3");
  });

  it("a filter inside a layer moves its URL, so a close still replaces to the host", async () => {
    await layers.open(null, "/photos/1/", "photo");
    const form = document.createElement("form");
    document.querySelector('dialog [data-next-zone="photo"]')!.append(form);
    expect(layers.rewrite(form, "/photos/1/?tab=exif")).toBe(true);
    window.history.replaceState(null, "", "/photos/1/?tab=exif");
    expect(layers.urlFor(form)).toBe("/photos/1/?tab=exif");
    layers.close({ result: undefined });
    expect(window.location.pathname + window.location.search).toBe("/feed/");
  });

  it("Back from a filtered layer still closes it", async () => {
    await layers.open(null, "/photos/1/", "photo");
    const form = document.createElement("form");
    document.querySelector('dialog [data-next-zone="photo"]')!.append(form);
    layers.rewrite(form, "/photos/1/?tab=exif");
    window.history.replaceState(null, "", "/feed/");
    fire();
    expect(layers.size()).toBe(0);
  });

  it("a filter inside a layer that wrote no URL leaves the bar alone", async () => {
    await layers.open(null, undefined, "cart");
    const form = document.createElement("form");
    document.querySelector('dialog [data-next-zone="cart"]')!.append(form);
    expect(layers.rewrite(form, "/cart/?sort=price")).toBe(false);
  });

  it("a filter on the base page under a pushed layer leaves the bar alone", async () => {
    const form = document.createElement("form");
    document.body.append(form);
    expect(layers.rewrite(form, "/feed/?q=x")).toBe(true);
    await layers.open(null, "/photos/1/", "photo");
    expect(layers.rewrite(form, "/feed/?q=y")).toBe(false);
    layers.close({ result: undefined });
    expect(window.location.pathname).toBe("/feed/");
  });

  it("a filter on the base page under a bare layer moves the bar", async () => {
    const form = document.createElement("form");
    document.body.append(form);
    await layers.open(null, undefined, "cart");
    expect(layers.rewrite(form, "/feed/?q=x")).toBe(true);
  });

  it("restores the host query string on a programmatic close", async () => {
    window.history.replaceState(null, "", "/feed/?page=2");
    await layers.open(null, "/photos/1/", "photo");
    layers.close({ result: undefined });
    expect(window.location.pathname + window.location.search).toBe("/feed/?page=2");
  });

  it("Back closes only the top of a nested stack", async () => {
    await layers.open(null, "/photos/1/", "a");
    await layers.open(null, "/photos/1/edit/", "b");
    window.history.replaceState(null, "", "/photos/1/");
    fire();
    expect(layers.size()).toBe(1);
  });

  it("a jump back over two pushed entries closes both nested layers", async () => {
    await layers.open(null, "/photos/1/", "a");
    await layers.open(null, "/photos/1/edit/", "b");
    window.history.replaceState(null, "", "/feed/");
    fire();
    expect(layers.size()).toBe(0);
    expect(navigated().at(-1)).toMatchObject({ path: "/feed/", action: "pop" });
    expect(navigated().filter((d) => d.action === "pop")).toHaveLength(1);
  });

  it("Back past a pushed layer also closes the bare layers above it", async () => {
    await layers.open(null, "/photos/1/", "a");
    await layers.open(null, undefined, "seeded");
    window.history.replaceState(null, "", "/feed/");
    fire();
    expect(layers.size()).toBe(0);
    expect(
      dispatched.filter(
        (d) => d.event === "partial:layer-dismissed" && d.detail.reason === "popstate",
      ),
    ).toHaveLength(2);
  });

  it("Back past two layers restores the title the anchor captured", async () => {
    document.title = "Feed";
    await layers.open(null, "/photos/1/", "a");
    document.title = "Photo";
    await layers.open(null, undefined, "seeded");
    document.title = "Edit";
    window.history.replaceState(null, "", "/feed/");
    fire();
    expect(layers.size()).toBe(0);
    expect(document.title).toBe("Feed");
  });

  it("Back past a layer lands on the host's newest title", async () => {
    document.title = "Feed";
    await layers.open(null, "/photos/1/", "a");
    layers.head({ title: "Photo" }, "/photos/1/");
    layers.head({ title: "Feed (2)" }, "/feed/");
    expect(document.title).toBe("Photo");
    window.history.replaceState(null, "", "/feed/");
    fire();
    expect(layers.size()).toBe(0);
    expect(document.title).toBe("Feed (2)");
  });

  it("Back with only bare layers open is a no-op", async () => {
    await layers.open(null, undefined, "seeded");
    fire();
    expect(layers.size()).toBe(1);
  });

  it("announces the push once the body lands, then the replace on close", async () => {
    document.title = "Feed";
    await layers.open(null, "/photos/1/", "photo");
    expect(navigated()).toEqual([
      expect.objectContaining({ path: "/photos/1/", action: "push" }),
    ]);
    layers.close({ result: 1 });
    expect(navigated()[1]).toMatchObject({ path: "/feed/", action: "replace" });
  });

  it("announces a Back past a layer as a pop, after the head is restored", async () => {
    document.title = "Feed";
    await layers.open(null, "/photos/1/", "photo");
    layers.head({ title: "Photo" }, "/photos/1/");
    window.history.replaceState(null, "", "/feed/");
    fire();
    expect(navigated().at(-1)).toMatchObject({
      path: "/feed/",
      title: "Feed",
      action: "pop",
    });
  });

  it("a popstate that leaves the path alone announces nothing", async () => {
    await layers.open(null, undefined, "bare");
    const before = navigated().length;
    fire();
    expect(navigated()).toHaveLength(before);
  });

  it("a stray popstate after a programmatic close is a no-op", async () => {
    await layers.open(null, "/photos/1/", "photo");
    layers.close({ result: undefined });
    expect(layers.size()).toBe(0);
    fire();
    expect(layers.size()).toBe(0);
  });
});

describe("layer open is single-flight and pushes as it opens", () => {
  function makeHistory() {
    const pushed: string[] = [];
    const replaced: string[] = [];
    // The bar moves as well, so a rollback finds the push it undoes.
    const history = {
      push: (href: string) => {
        pushed.push(href);
        window.history.pushState(null, "", href);
      },
      replace: (href: string) => {
        replaced.push(href);
        window.history.replaceState(null, "", href);
      },
    };
    return { history, pushed, replaced };
  }

  // A body GET held open until the test lands or fails it.
  function heldFetch(navigation: Navigation) {
    const pending: {
      url: string;
      queue: string | Element | undefined;
      settle: (error?: Error) => void;
    }[] = [];
    const fetch: LayerFetch = (request) =>
      new Promise((resolve, reject) => {
        pending.push({
          url: request.url,
          queue: request.queue,
          settle: (error) => {
            if (error !== undefined) {
              reject(error);
              return;
            }
            landBody(navigation, request.url);
            resolve();
          },
        });
      });
    return { fetch, pending };
  }

  function makeHeld(dialog: DialogAdapter = mockDialog().adapter) {
    const { history, pushed, replaced } = makeHistory();
    const aborted: string[] = [];
    const navigated: Record<string, unknown>[] = [];
    const dispatch = (event: string, detail: Record<string, unknown>): void => {
      if (event === "next:navigated") navigated.push(detail);
    };
    const navigation = navigationOf({ dispatch, document, history });
    const { fetch, pending } = heldFetch(navigation);
    const layers = createTrackedLayers({
      dispatch,
      fetch,
      abort: (key) => aborted.push(key),
      document,
      dialog,
      navigation,
    });
    return { layers, pushed, replaced, aborted, pending, navigated };
  }

  beforeEach(() => {
    document.body.innerHTML = "";
    window.history.replaceState(null, "", "/feed/");
  });

  it("a double click opens one dialog, pushing at once and announcing on the body", () => {
    const { layers, pushed, pending, navigated } = makeHeld();
    const opener = document.createElement("a");
    opener.setAttribute("href", "/photos/1/");
    opener.setAttribute("data-next-layer", "photo");
    document.body.append(opener);
    layers.install(document);
    opener.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    opener.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    expect(document.querySelectorAll("[data-next-dialog]")).toHaveLength(1);
    expect(pushed).toEqual([resolved("/photos/1/")]);
    expect(navigated).toEqual([]);
    pending[0]!.settle();
    expect(pushed).toEqual([resolved("/photos/1/")]);
    expect(navigated).toEqual([
      expect.objectContaining({ path: "/photos/1/", action: "push" }),
    ]);
    expect(layers.size()).toBe(1);
  });

  it("a filter inside a layer whose push is held leaves the bar alone", () => {
    const { layers, pending } = makeHeld();
    void layers.open(null, "/feed/", "photo");
    const form = document.createElement("form");
    document.querySelector('dialog [data-next-zone="photo"]')!.append(form);
    expect(layers.rewrite(form, "/feed/?q=x")).toBe(false);
    pending[0]!.settle();
    expect(layers.urlFor(form)).toBe("/feed/");
  });

  it("a second open for a busy opener is dropped before any request", async () => {
    const { layers, pending } = makeHeld();
    const opener = document.createElement("a");
    opener.setAttribute("href", "/photos/1/");
    document.body.append(opener);
    void layers.open(opener, "/photos/1/", "photo");
    await layers.open(opener, "/photos/1/", "photo");
    expect(document.querySelectorAll("[data-next-dialog]")).toHaveLength(1);
    expect(pending).toHaveLength(1);
  });

  it("the body GET rides its own queue, so a close can abort it", async () => {
    const { layers, aborted, pending } = makeHeld();
    const opening = layers.open(null, "/photos/1/", "photo");
    expect(pending[0]!.queue).toBe("layer:1");
    layers.close({ dismiss: true, reason: "escape" });
    expect(aborted).toEqual(["layer:1"]);
    pending[0]!.settle();
    await opening;
  });

  it("a fetch failure tears down the orphan and rolls its push back unannounced", async () => {
    const { layers, pushed, replaced, pending, navigated } = makeHeld();
    const opener = document.createElement("a");
    opener.setAttribute("href", "/photos/1/");
    document.body.append(opener);
    const opening = layers.open(opener, "/photos/1/", "photo");
    pending[0]!.settle(new Error("boom"));
    await expect(opening).rejects.toThrow("boom");
    expect(document.querySelector("[data-next-dialog]")).toBeNull();
    expect(layers.size()).toBe(0);
    expect(pushed).toEqual([resolved("/photos/1/")]);
    expect(replaced).toEqual([resolved("/feed/")]);
    expect(navigated).toEqual([]);
    expect(window.location.pathname).toBe("/feed/");
    expect(opener.hasAttribute("data-next-busy")).toBe(false);
    expect(opener.hasAttribute("aria-busy")).toBe(false);
  });

  it("a dismiss during an in-flight open then a fetch reject tears down once", async () => {
    const { adapter, dismissed } = mockDialog();
    const { layers, pushed, replaced, aborted, pending } = makeHeld(adapter);
    const opener = document.createElement("a");
    opener.setAttribute("href", "/photos/1/");
    document.body.append(opener);
    const opening = layers.open(opener, "/photos/1/", "photo");
    dismissed[0]?.("escape");
    expect(layers.size()).toBe(0);
    pending[0]!.settle(new Error("boom"));
    await expect(opening).rejects.toThrow("boom");
    // The catch arm hands remove the already-spliced layer, so the second
    // teardown is a no-op: one abort, and one rollback of the push.
    expect(aborted).toEqual(["layer:1"]);
    expect(pushed).toEqual([resolved("/photos/1/")]);
    expect(replaced).toEqual([resolved("/feed/")]);
    expect(document.querySelector("[data-next-dialog]")).toBeNull();
    expect(opener.hasAttribute("aria-busy")).toBe(false);
  });

  it("a body landing after its layer closed announces nothing", async () => {
    const { layers, pushed, replaced, pending, navigated } = makeHeld();
    const opening = layers.open(null, "/photos/1/", "photo");
    layers.close({ dismiss: true, reason: "escape" });
    pending[0]!.settle();
    await opening;
    expect(pushed).toEqual([resolved("/photos/1/")]);
    expect(replaced).toEqual([resolved("/feed/")]);
    expect(navigated).toEqual([]);
  });

  it("Back while the body loads closes the layer and leaves the bar alone", async () => {
    const { layers, replaced, pending, navigated } = makeHeld();
    layers.install(document);
    const opening = layers.open(null, "/photos/1/", "photo");
    window.history.replaceState(null, "", "/feed/");
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(layers.size()).toBe(0);
    pending[0]!.settle();
    await opening;
    expect(replaced).toEqual([]);
    expect(navigated).toEqual([]);
  });

  it("a push the browser refuses holds nothing to roll back", async () => {
    const navigation = navigationOf({
      dispatch: () => undefined,
      history: {
        push: () => {
          throw new Error("rate limited");
        },
        replace: () => undefined,
      },
    });
    expect(
      navigation.hold("/photos/1/", resolved("/photos/1/"), () => undefined),
    ).toBeUndefined();
    expect(window.location.pathname).toBe("/feed/");
  });
});

describe("the native dialog adapter", () => {
  // jsdom models a <dialog> as a bare element, so showModal and close are stood up
  // here while the dismiss listeners under test stay the real ones.
  function stagedDialog(): HTMLDialogElement {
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
    document.body.append(dialog);
    return dialog;
  }

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("opens modally and leaves the focus to the layer stack", () => {
    const dialog = stagedDialog();
    const focus = vi.spyOn(dialog, "focus");
    nativeDialog().open(dialog, () => undefined);
    expect(dialog.open).toBe(true);
    expect(focus).not.toHaveBeenCalled();
  });

  it("reports Escape as a dismiss and keeps the dialog for the runtime to close", () => {
    const dialog = stagedDialog();
    const reasons: string[] = [];
    nativeDialog().open(dialog, (reason) => reasons.push(reason));
    const cancel = new Event("cancel", { cancelable: true });
    dialog.dispatchEvent(cancel);
    expect(reasons).toEqual(["escape"]);
    expect(cancel.defaultPrevented).toBe(true);
    expect(dialog.open).toBe(true);
  });

  it("reports a dialog-form close under its return value", () => {
    const dialog = stagedDialog();
    const reasons: string[] = [];
    nativeDialog().open(dialog, (reason) => reasons.push(reason));
    dialog.close("saved");
    expect(reasons).toEqual(["saved"]);
  });

  it("names a valueless close after the dialog itself", () => {
    const dialog = stagedDialog();
    const reasons: string[] = [];
    nativeDialog().open(dialog, (reason) => reasons.push(reason));
    dialog.close();
    expect(reasons).toEqual(["dialog"]);
  });

  it("reads a click on the dialog itself as the backdrop, inner clicks as content", () => {
    const dialog = stagedDialog();
    dialog.innerHTML = "<p>body</p>";
    const reasons: string[] = [];
    nativeDialog().open(dialog, (reason) => reasons.push(reason));
    dialog
      .querySelector("p")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(reasons).toEqual([]);
    dialog.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(reasons).toEqual(["backdrop"]);
  });

  it("a runtime close ends the dialog without answering itself", () => {
    const dialog = stagedDialog();
    const reasons: string[] = [];
    const control = nativeDialog().open(dialog, (reason) => reasons.push(reason));
    control();
    expect(dialog.open).toBe(false);
    expect(reasons).toEqual([]);
    // The gestures are unbound too, so a late event finds nothing to answer.
    dialog.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(reasons).toEqual([]);
  });

  it("a runtime close after a user close leaves the closed dialog alone", () => {
    const dialog = stagedDialog();
    const reasons: string[] = [];
    const control = nativeDialog().open(dialog, (reason) => reasons.push(reason));
    dialog.close("saved");
    control();
    expect(reasons).toEqual(["saved"]);
    expect(dialog.open).toBe(false);
  });
});

describe("the focus a layer takes", () => {
  function dialogWith(html: string): HTMLDialogElement {
    document.body.innerHTML = `<dialog open>${html}</dialog>`;
    return document.querySelector("dialog")!;
  }

  it("focuses the autofocus control ahead of the heading, its ring left to the browser", () => {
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
  ])("focuses the heading of %s without a ring", (html, tag) => {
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

  it("focuses the dialog itself when it holds nothing to focus", () => {
    const dialog = dialogWith("<p>text</p>");
    // jsdom leaves a <dialog> unfocusable, so the call is the observable part.
    const focus = vi.spyOn(dialog, "focus");
    focusIn(dialog);
    expect(focus).toHaveBeenCalledWith({ focusVisible: false, preventScroll: false });
  });
});

describe("a layer moves focus into its body and closes from a dismiss control", () => {
  let dispatched: Dispatched[];

  // A stack whose body fetch fills the layer zone and then runs during, so a case can
  // move focus inside the body before the body fetch resolves.
  function stackFilling(body: string, during?: () => void): Stack {
    dispatched = [];
    const dispatch = (event: string, detail: Record<string, unknown>): void => {
      dispatched.push({ event, detail });
    };
    return createTrackedLayers({
      dispatch,
      fetch: async (request) => {
        const root = document.querySelector(`[data-next-zone="${request.zone}"]`)!;
        root.innerHTML = body;
        during?.();
      },
      document,
      dialog: mockDialog().adapter,
      history: { push: () => undefined, replace: () => undefined },
    });
  }

  const dismissals = (): unknown[] =>
    dispatched
      .filter((d) => d.event === "partial:layer-dismissed")
      .map((d) => d.detail.reason);

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("focuses the heading of the body once it lands", async () => {
    const layers = stackFilling("<h5>Edit</h5><input>");
    await layers.open(null, "/w/", "z");
    expect(document.activeElement).toBe(document.querySelector("dialog h5"));
  });

  it("leaves the focus where the user put it inside the body", async () => {
    const layers = stackFilling("<h5>Edit</h5><input>", () =>
      document.querySelector<HTMLInputElement>("dialog input")!.focus(),
    );
    await layers.open(null, "/w/", "z");
    expect(document.activeElement).toBe(document.querySelector("dialog input"));
  });

  it("leaves the focus where the user put it outside the layer", async () => {
    document.body.innerHTML = '<input id="page">';
    const layers = stackFilling("<h5>Edit</h5><input>", () =>
      document.querySelector<HTMLInputElement>("#page")!.focus(),
    );
    await layers.open(null, "/w/", "z");
    expect(document.activeElement).toBe(document.querySelector("#page"));
  });

  it("keeps the focus in a layer opened above one whose body lands later", async () => {
    let land: () => void = () => undefined;
    const layers = createTrackedLayers({
      dispatch: () => undefined,
      fetch: (request) => {
        const root = document.querySelector(`[data-next-zone="${request.zone}"]`)!;
        const fill = (): void => void (root.innerHTML = `<h2>${request.zone}</h2>`);
        if (request.zone === "b") return Promise.resolve(fill());
        return new Promise<void>((resolve) => (land = () => resolve(fill())));
      },
      document,
      dialog: mockDialog().adapter,
      history: { push: () => undefined, replace: () => undefined },
    });
    const below = layers.open(null, "/a/", "a");
    await layers.open(null, "/b/", "b");
    land();
    await below;
    expect(document.activeElement?.textContent).toBe("b");
  });

  it("focuses a server-opened zone once the envelope filled it", async () => {
    const layers = stackFilling("");
    const opened = layers.open(null, undefined, "cart");
    document.querySelector('[data-next-zone="cart"]')!.innerHTML = "<h2>Cart</h2>";
    await opened;
    expect(document.activeElement).not.toBe(document.querySelector("dialog h2"));
    layers.applied();
    expect(document.activeElement).toBe(document.querySelector("dialog h2"));
    document.querySelector<HTMLElement>("dialog h2")!.blur();
    layers.applied();
    expect(document.activeElement).toBe(document.body);
  });

  it.each([
    ["<button data-next-dismiss>x</button>", "dialog"],
    ['<button data-next-dismiss="cancel"><span>x</span></button>', "cancel"],
  ])("dismisses the layer from %s", async (control, reason) => {
    const layers = stackFilling(`<div class="modal-header">${control}</div>`);
    await layers.open(null, "/w/", "z");
    const button = document.querySelector("[data-next-dismiss]")!;
    const target = button.querySelector("span") ?? button;
    const click = new MouseEvent("click", { bubbles: true, cancelable: true });
    target.dispatchEvent(click);
    expect(layers.size()).toBe(0);
    expect(click.defaultPrevented).toBe(true);
    expect(dismissals()).toEqual([reason]);
  });

  it("keeps the layer for a click a handler cancelled or that hits no control", async () => {
    const layers = stackFilling("<p>body</p><button data-next-dismiss>x</button>");
    await layers.open(null, "/w/", "z");
    const button = document.querySelector("[data-next-dismiss]")!;
    button.addEventListener("click", (event) => event.preventDefault(), { once: true });
    button.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    document
      .querySelector("dialog p")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true }));
    document.querySelector("dialog")!.dispatchEvent(new Event("click"));
    // A synthetic click may target a text node, which has no closest to walk.
    const text = document.querySelector("dialog p")!.firstChild!;
    text.dispatchEvent(new Event("click", { bubbles: true }));
    expect(layers.size()).toBe(1);
    expect(dismissals()).toEqual([]);
  });

  it("closes the layer the control sits in, not the one above it", async () => {
    const layers = stackFilling("<button data-next-dismiss>x</button>");
    await layers.open(null, "/a/", "a");
    await layers.open(null, "/b/", "b");
    const lower = document.querySelector('[data-next-zone="a"] [data-next-dismiss]')!;
    lower.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    expect(layers.size()).toBe(1);
    expect(document.querySelector('[data-next-zone="b"]')).not.toBeNull();
  });
});

describe("layer head scoping from the audit", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
    document.head.innerHTML = "<title>Feed</title>";
    window.history.replaceState(null, "", "/feed/");
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("Esc before the body lands keeps the host title and announces nothing", async () => {
    const pushed: string[] = [];
    const aborted: string[] = [];
    const { adapter, dismissed } = mockDialog();
    let land!: () => void;
    const navigation = navigationOf({
      dispatch: () => undefined,
      history: { push: (href) => pushed.push(href), replace: () => undefined },
    });
    const layers = createTrackedLayers({
      dispatch: () => undefined,
      fetch: (request) =>
        new Promise<void>((resolve) => {
          land = () => {
            // The late envelope as the applier would commit it for the closed page.
            layers.head({ title: "Photo" }, pageKey(request.url, document));
            landBody(navigation, request.url);
            resolve();
          };
        }),
      abort: (key) => aborted.push(key),
      document,
      dialog: adapter,
      navigation,
    });
    const opening = layers.open(null, "/photos/1/", "photo");
    dismissed[0]!("escape");
    land();
    await opening;
    expect(document.title).toBe("Feed");
    expect(aborted).toEqual(["layer:1"]);
    expect(pushed).toEqual([resolved("/photos/1/")]);
  });

  it("a host title rendered with stray whitespace restores normalised", async () => {
    document.head.innerHTML = "<title>\n  Feed\n  (2) </title>";
    const { layers } = makeStack();
    await layers.open(null, "/photos/1/", "photo");
    layers.head({ title: "Photo" }, "/photos/1/");
    layers.close({ result: 1 });
    expect(document.head.querySelector("title")!.textContent).toBe("Feed (2)");
  });

  it("a layer titled like its host still holds a host update back", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/photos/1/", "photo");
    layers.head({ title: "Feed" }, "/photos/1/");
    layers.head({ title: "Feed (2)" }, "/feed/");
    expect(document.title).toBe("Feed");
    layers.close({ result: 1 });
    expect(document.title).toBe("Feed (2)");
  });

  it("an absolute href with a fragment keys the layer by path and search", async () => {
    const { layers } = makeStack();
    await layers.open(null, `${location.origin}/photos/1/?size=l#comments`, "photo");
    expect(window.location.pathname + window.location.search).toBe("/photos/1/?size=l");
    layers.head({ title: "Photo" }, "/photos/1/?size=l");
    expect(document.title).toBe("Photo");
    const root = document.querySelector('dialog [data-next-zone="photo"]')!;
    expect(layers.urlFor(root)).toBe("/photos/1/?size=l");
    const page = layers.showing("/photos/1/?size=l");
    expect(page).toBe(root.closest("dialog"));
    expect(layers.resolveZone("photo", page, true)).toBe(root);
  });

  it("nested layers restore each other's head and then the host's", async () => {
    const { layers } = makeStack();
    await layers.open(null, "/photos/1/", "photo");
    layers.head({ title: "Photo", description: "one photo" }, "/photos/1/");
    await layers.open(null, "/photos/1/edit/", "edit");
    layers.head({ title: "Edit", robots: "noindex" }, "/photos/1/edit/");
    expect(document.querySelector('meta[name="robots"]')!.getAttribute("content")).toBe(
      "noindex",
    );
    layers.close({ result: 1 });
    expect(document.title).toBe("Photo");
    expect(document.querySelector('meta[name="robots"]')).toBeNull();
    expect(
      document.querySelector('meta[name="description"]')!.getAttribute("content"),
    ).toBe("one photo");
    layers.close({ result: 1 });
    expect(document.title).toBe("Feed");
    expect(document.querySelector('meta[name="description"]')).toBeNull();
  });

  it("closing a layer restores all four head tags it covered", async () => {
    document.head.innerHTML =
      "<title>Feed</title>" +
      '<meta name="description" content="the feed">' +
      '<link rel="canonical" href="https://example.com/feed/">' +
      '<meta name="robots" content="index, follow">';
    const { layers } = makeStack();
    await layers.open(null, "/photos/1/", "photo");
    layers.head(
      {
        title: "Photo",
        description: null,
        canonical: "https://example.com/photos/1/",
        robots: "noindex",
      },
      "/photos/1/",
    );
    expect(document.querySelector('meta[name="description"]')).toBeNull();
    layers.close({ result: 1 });
    expect(document.title).toBe("Feed");
    expect(
      document.querySelector('meta[name="description"]')!.getAttribute("content"),
    ).toBe("the feed");
    expect(document.querySelector('link[rel="canonical"]')!.getAttribute("href")).toBe(
      "https://example.com/feed/",
    );
    expect(document.querySelector('meta[name="robots"]')!.getAttribute("content")).toBe(
      "index, follow",
    );
  });

  it("a lower layer torn down under an open one hands its snapshot up", async () => {
    const { adapter, dismissed } = mockDialog();
    const layers = createTrackedLayers({
      dispatch: () => undefined,
      fetch: async () => undefined,
      document,
      dialog: adapter,
      history: { push: () => undefined, replace: () => undefined },
    });
    await layers.open(null, undefined, "lower");
    layers.head({ title: "Lower" }, undefined);
    await layers.open(null, undefined, "upper");
    layers.head({ title: "Upper" }, undefined);
    dismissed[0]!("escape");
    expect(document.title).toBe("Upper");
    layers.close({ result: 1 });
    expect(document.title).toBe("Feed");
  });
});

describe("a prefetched layer body", () => {
  const prefetched = vi.fn<(input: string, init: RequestInit) => Promise<Response>>();

  type Taker = NonNullable<LayerDeps["take"]>;

  function stack(taker?: Taker, loaded = true) {
    const sent: Parameters<LayerDeps["fetch"]>[0][] = [];
    const dispatched: Dispatched[] = [];
    const layers = createTrackedLayers({
      dispatch: (event, detail) => void dispatched.push({ event, detail }),
      fetch: async (request) => void sent.push(request),
      document,
      dialog: mockDialog().adapter,
      history: { push: () => undefined, replace: () => undefined },
      ...(loaded ? { take: taker ?? (() => undefined) } : {}),
    });
    return { layers, sent, dispatched };
  }

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("sends the body through the answer the prefetch holds for the link and zone", async () => {
    const take = vi.fn<NonNullable<Taker>>().mockReturnValue(prefetched);
    const { layers, sent } = stack(take);
    await layers.open(null, "/m/", "sheet");
    expect(take).toHaveBeenCalledWith(resolved("/m/"), "sheet");
    expect(sent[0]!.send).toBe(prefetched);
  });

  it("asks for the answer while the address bar still shows the host page", async () => {
    history.replaceState(null, "", "/host/");
    const seen: string[] = [];
    const layers = createTrackedLayers({
      dispatch: () => undefined,
      fetch: async () => undefined,
      document,
      dialog: mockDialog().adapter,
      take: () => {
        seen.push(location.pathname);
        return undefined;
      },
    });
    try {
      await layers.open(null, "/m/", "sheet");
      expect(location.pathname).toBe("/m/");
      expect(seen).toEqual(["/host/"]);
    } finally {
      history.replaceState(null, "", "/");
    }
  });

  it("fetches as before when no prefetch holds an answer or none is loaded", async () => {
    const held = stack(() => undefined);
    await held.layers.open(null, "/m/", "sheet");
    expect(held.sent[0]!.send).toBeUndefined();
    const idle = stack();
    await idle.layers.open(null, "/m/", "sheet");
    expect(idle.sent[0]!.send).toBeUndefined();
    const bare = stack(undefined, false);
    await bare.layers.open(null, "/m/", "sheet");
    expect(bare.sent[0]!.send).toBeUndefined();
  });

  it("names the zone root a loading UI fills in the opened event", async () => {
    const { layers, dispatched } = stack();
    await layers.open(null, "/m/", "sheet");
    const opened = dispatched.find((d) => d.event === "partial:layer-opened")!;
    expect(opened.detail.root).toBe(
      document.querySelector('dialog [data-next-zone="sheet"]'),
    );
  });
});

describe("a layer href resolves once against the host page", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
    window.history.replaceState(null, "", "/a/1/");
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  function navigated(dispatched: Dispatched[]): Record<string, unknown>[] {
    return dispatched.filter((d) => d.event === "next:navigated").map((d) => d.detail);
  }

  function sheet(): Element {
    return document.querySelector('dialog [data-next-zone="sheet"]')!;
  }

  it.each([
    ["ssh/", "/a/1/ssh/"],
    ["../b/", "/a/b/"],
    ["./x", "/a/1/x"],
    ["?q=1", "/a/1/?q=1"],
    ["/abs/", "/abs/"],
    [`${location.origin}/abs/?q=1`, "/abs/?q=1"],
    ["//evil.example/x", "//evil.example/x"],
  ])("opens %j from /a/1/ on %j and closes back to the host", async (href, page) => {
    const { layers, fetched, dispatched } = makeStack();
    await layers.open(null, href, "sheet");
    expect(fetched).toEqual([{ url: resolved(page), zone: "sheet" }]);
    expect(location.pathname + location.search).toBe(page);
    expect(layers.urlFor(sheet())).toBe(page);
    expect(navigated(dispatched)).toEqual([
      expect.objectContaining({ path: page, action: "push" }),
    ]);
    layers.close({ result: 1 });
    expect(location.pathname + location.search).toBe("/a/1/");
    expect(navigated(dispatched)).toEqual([
      expect.objectContaining({ path: page, action: "push" }),
      expect.objectContaining({ path: "/a/1/", action: "replace" }),
    ]);
  });

  it.each([
    ["ssh/?t=1#top", "/a/1/ssh/?t=1", "#top"],
    ["../b/#c", "/a/b/", "#c"],
  ])(
    "pushes the fragment of %j and keys, fetches and takes %j",
    async (href, page, hash) => {
      const dispatched: Dispatched[] = [];
      const fetched: string[] = [];
      const taken: string[] = [];
      const dispatch = (event: string, detail: Record<string, unknown>): void => {
        dispatched.push({ event, detail });
      };
      const navigation = navigationOf({ dispatch, document });
      const layers = createTrackedLayers({
        dispatch,
        fetch: async (request) => {
          fetched.push(request.url);
          landBody(navigation, request.url);
        },
        take: (url) => {
          taken.push(url);
          return undefined;
        },
        document,
        dialog: mockDialog().adapter,
        navigation,
      });
      await layers.open(null, href, "sheet");
      expect(location.pathname + location.search + location.hash).toBe(page + hash);
      expect(fetched).toEqual([resolved(page)]);
      expect(taken).toEqual([resolved(page)]);
      expect(layers.urlFor(sheet())).toBe(page);
      expect(navigated(dispatched)).toEqual([
        expect.objectContaining({ path: page, action: "push" }),
      ]);
      layers.close({ result: 1 });
      expect(location.pathname + location.search + location.hash).toBe("/a/1/");
    },
  );

  it.each(["https://elsewhere.example/x/", "\\\\elsewhere.example/x/"])(
    "refuses the foreign href %j before any dialog or history write",
    async (href) => {
      const before = window.history.length;
      const { layers, dispatched, fetched } = makeStack();
      const opener = document.createElement("a");
      document.body.append(opener);
      await layers.open(opener, href, "sheet");
      expect(document.querySelector("[data-next-dialog]")).toBeNull();
      expect(layers.size()).toBe(0);
      expect(fetched).toEqual([]);
      expect(window.history.length).toBe(before);
      expect(location.pathname).toBe("/a/1/");
      expect(opener.hasAttribute("data-next-busy")).toBe(false);
      expect(dispatched).toEqual([
        {
          event: "partial:error",
          detail: { kind: "op", op: "layer.open", error: expect.any(Error) },
        },
      ]);
    },
  );

  it.each(["?tab=keys", "./?tab=keys"])(
    "records the filter address %j of a layer as its page key",
    async (href) => {
      const { layers } = makeStack();
      await layers.open(null, "ssh/", "sheet");
      const form = document.createElement("form");
      sheet().append(form);
      expect(layers.rewrite(form, href)).toBe(true);
      window.history.replaceState(null, "", "/a/1/ssh/?tab=keys");
      expect(layers.urlFor(form)).toBe("/a/1/ssh/?tab=keys");
      layers.close({ result: 1 });
      expect(location.pathname + location.search).toBe("/a/1/");
    },
  );
});
