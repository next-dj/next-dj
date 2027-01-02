import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BeforeApply } from "./apply";
import { createLayers } from "./layers";
import type { DialogAdapter, Layers, LayersFactory } from "./layers";
import { none } from "./protocol";
import { createStack } from "./stack";
import type { Stack } from "./stack";
import { fireOf, layerSeams, pagesOf, resolved, unloaded } from "./test-doubles";

type Chunk = ReturnType<typeof unloaded<LayersFactory>>;

const dialog: DialogAdapter = { open: () => () => undefined };

let made: Stack[];

beforeEach(() => {
  made = [];
  document.head.innerHTML = "";
  document.body.innerHTML = "";
  history.replaceState(null, "", "/");
});

afterEach(() => {
  for (const stack of made) stack._reset();
});

function build() {
  const chunk: Chunk = unloaded<LayersFactory>("layers");
  const pages = pagesOf();
  const fired: string[] = [];
  const navigate = vi.fn<(href: string) => void>();
  const fetch = vi.fn(() => Promise.resolve(none("ok")));
  const stack = createStack({
    fire: fireOf((event) => fired.push(event)),
    chunk,
    build: (factory) =>
      factory({
        fire: fireOf(),
        ...layerSeams,
        fetch,
        pages,
        dialog,
      }),
    pages,
    navigate,
  });
  made.push(stack);
  return { stack, chunk, fired, navigate, fetch };
}

// The layers a chunk builds, each call recorded and none acting.
function fakeLayers() {
  return {
    open: vi.fn<Layers["open"]>(() => Promise.resolve()),
    close: vi.fn(),
    dismiss: vi.fn(),
    step: vi.fn(),
    size: vi.fn(() => 2),
    applied: vi.fn(),
    scan: vi.fn(),
    _reset: vi.fn(),
  } satisfies Layers;
}

function press(el: Element): MouseEvent {
  const event = new MouseEvent("click", { bubbles: true, cancelable: true });
  el.dispatchEvent(event);
  return event;
}

function tag(): HTMLScriptElement | null {
  return document.head.querySelector('script[src$="next.layers.min.js"]');
}

function opening(): BeforeApply & { released: () => boolean } {
  let released = false;
  return {
    envelope: {
      version: "",
      ops: [{ op: "layer.open", href: "/m/", zone: "m" }],
      assets: [],
      form: null,
    },
    boundaries: [],
    hold: () => () => (released = true),
    released: () => released,
  };
}

describe("the stack before its chunk loads", () => {
  it("holds no layer and has none to close, and fetches nothing to say so", () => {
    const { stack } = build();
    expect(stack.size()).toBe(0);
    stack.close({ dismiss: true });
    stack.dismiss(document.body);
    stack.step(document.body);
    stack.applied();
    expect(tag()).toBeNull();
  });

  it("builds a toast tray once the page has none", () => {
    const { stack, fired } = build();
    const item = stack.toast("<b>saved</b>", "success");
    expect(item.textContent).toBe("<b>saved</b>");
    expect(item.parentElement!.getAttribute("aria-live")).toBe("polite");
    stack.toast("again", "info");
    expect(document.querySelectorAll("[data-next-toasts]")).toHaveLength(1);
    expect(fired).toEqual(["next:toast", "next:toast"]);
  });

  it("fetches the chunk once a mount finds a layer link", () => {
    document.body.innerHTML = '<p id="p"></p>';
    const { stack } = build();
    stack.scan(document);
    expect(tag()).toBeNull();
    document.body.innerHTML = '<a href="/m/" data-next-layer="m">m</a>';
    stack.scan(document);
    expect(tag()).not.toBeNull();
  });

  it("holds an envelope that opens a layer until the chunk lands", async () => {
    const { stack, chunk } = build();
    const detail = opening();
    stack.before({ ...detail, envelope: { ...detail.envelope, ops: [] } });
    expect(tag()).toBeNull();
    stack.before(detail);
    expect(detail.released()).toBe(false);
    chunk.land(createLayers);
    await vi.waitFor(() => expect(detail.released()).toBe(true));
    const again = opening();
    stack.before(again);
    expect(again.released()).toBe(false);
  });

  it("releases a held envelope when the chunk fails", async () => {
    const { stack } = build();
    const detail = opening();
    stack.before(detail);
    tag()!.dispatchEvent(new Event("error"));
    await vi.waitFor(() => expect(detail.released()).toBe(true));
  });

  it("opens a clicked layer link once the chunk lands", async () => {
    document.body.innerHTML = '<a id="l" href="/m/" data-next-layer="m">m</a>';
    const { stack, chunk, fetch } = build();
    stack.install(document);
    const click = new MouseEvent("click", { bubbles: true, cancelable: true });
    document.getElementById("l")!.dispatchEvent(click);
    expect(click.defaultPrevented).toBe(true);
    chunk.land(createLayers);
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    expect(stack.size()).toBe(1);
  });

  it("leaves a link without a zone or a plain click on it to the browser", () => {
    document.body.innerHTML =
      '<a id="bare" href="/m/" data-next-layer="">m</a>' +
      '<a id="mod" href="/m/" data-next-layer="m">m</a><p id="p"></p>';
    const { stack } = build();
    stack.install(document);
    const fire = (id: string, init: MouseEventInit = {}): boolean => {
      const click = new MouseEvent("click", {
        bubbles: true,
        cancelable: true,
        ...init,
      });
      document.getElementById(id)!.dispatchEvent(click);
      return click.defaultPrevented;
    };
    expect(fire("bare")).toBe(false);
    expect(fire("mod", { ctrlKey: true })).toBe(false);
    expect(fire("p")).toBe(false);
    expect(tag()).toBeNull();
  });

  it("drops a click on an opener already busy", () => {
    document.body.innerHTML =
      '<a id="l" href="/m/" data-next-layer="m" data-next-busy>m</a>';
    const { stack } = build();
    stack.install(document);
    document
      .getElementById("l")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    expect(tag()).toBeNull();
  });

  it("visits a layer link in full when its chunk cannot load", async () => {
    const { stack, navigate } = build();
    const opened = stack.open(null, "/m/", "m");
    tag()!.dispatchEvent(new Event("error"));
    await opened;
    expect(navigate).toHaveBeenCalledWith(`${location.origin}/m/`);
    const bare = stack.open(null);
    tag()!.dispatchEvent(new Event("error"));
    await bare;
    expect(navigate).toHaveBeenCalledTimes(1);
  });

  it("hands every call to the layers once they are built", async () => {
    const { stack, chunk } = build();
    const layers = fakeLayers();
    const opened = stack.open(null);
    chunk.land(() => layers);
    await opened;
    const el = document.body;
    expect(stack.size()).toBe(2);
    stack.close({ result: 1 }, el);
    stack.dismiss(el);
    stack.step(el, resolved("/x/"));
    stack.scan(document);
    expect(layers.close.mock.calls).toEqual([[{ result: 1 }, el]]);
    expect(layers.dismiss.mock.calls).toEqual([[el]]);
    expect(layers.step.mock.calls).toEqual([[el, resolved("/x/")]]);
    expect(layers.scan).toHaveBeenCalledWith(document);
    expect(layers.open).toHaveBeenCalledWith(null, undefined, undefined);
    stack.applied();
    expect(layers.applied).toHaveBeenCalledTimes(1);
  });

  it.each(["https://[::1", "http://exa mple.com/"])(
    "refuses a call whose href %j parses as no URL and fetches no chunk",
    async (href) => {
      const { stack, fired } = build();
      const errors: unknown[] = [];
      document.addEventListener(
        "partial:error",
        (event) => errors.push((event as CustomEvent).detail),
        { once: true },
      );
      await expect(stack.open(null, href, "m")).resolves.toBeUndefined();
      expect(fired).toEqual(["partial:error"]);
      expect(errors).toEqual([
        { kind: "op", op: "layer.open", error: expect.any(TypeError) },
      ]);
      expect(tag()).toBeNull();
    },
  );
});

describe("a layer link resolved at the click", () => {
  it.each([
    ["ssh/", "/a/1/ssh/"],
    ["../b/?q=1#c", "/a/b/?q=1#c"],
  ])(
    "opens %j from /a/1/ at %j while the chunk loads under a push",
    async (href, path) => {
      history.replaceState(null, "", "/a/1/");
      document.body.innerHTML = `<a id="l" href="${href}" data-next-layer="m">m</a>`;
      const { stack, chunk } = build();
      const layers = fakeLayers();
      stack.install(document);
      const link = document.getElementById("l")!;
      expect(press(link).defaultPrevented).toBe(true);
      history.pushState(null, "", "/elsewhere/deep/");
      chunk.land(() => layers);
      await vi.waitFor(() => expect(layers.open).toHaveBeenCalledTimes(1));
      expect(layers.open).toHaveBeenCalledWith(link, `${location.origin}${path}`, "m");
    },
  );

  it.each([
    ["ssh/", "/docs/ssh/"],
    ["/abs/", "/abs/"],
  ])("resolves %j against the base the page declares to %j", async (href, path) => {
    history.replaceState(null, "", "/a/1/");
    document.head.innerHTML = '<base href="/docs/">';
    document.body.innerHTML = `<a id="l" href="${href}" data-next-layer="m">m</a>`;
    const { stack, chunk } = build();
    const layers = fakeLayers();
    stack.install(document);
    const link = document.getElementById("l")!;
    expect(press(link).defaultPrevented).toBe(true);
    chunk.land(() => layers);
    await vi.waitFor(() => expect(layers.open).toHaveBeenCalledTimes(1));
    expect(layers.open).toHaveBeenCalledWith(link, `${location.origin}${path}`, "m");
  });

  it.each([
    ["", "https://elsewhere.example/m/"],
    ["", "\\\\elsewhere.example/m/"],
    ["", "//shop.example/cart/"],
    ["", "https://[::1"],
    ['<base href="https://cdn.example/docs/">', "/abs/"],
    ['<base href="https://cdn.example/docs/">', "ssh/"],
  ])("under %j leaves the link %j off this origin to the browser", (head, href) => {
    document.head.innerHTML = head;
    document.body.innerHTML = `<a id="l" href="${href}" data-next-layer="m">m</a>`;
    const { stack } = build();
    stack.install(document);
    expect(press(document.getElementById("l")!).defaultPrevented).toBe(false);
    expect(tag()).toBeNull();
  });
});
