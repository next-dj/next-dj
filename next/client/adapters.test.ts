import { afterEach, describe, expect, it, vi } from "vitest";
import {
  defaultClock,
  defaultConfirm,
  defaultEventSource,
  defaultFetch,
  defaultHistory,
  defaultMove,
  defaultNavigate,
  defaultObserver,
  defaultPopState,
  defaultReload,
  defaultRouterHost,
  defaultSession,
  defaultVisibility,
  defaultWebSocket,
} from "./adapters";
import { resolved } from "./test-doubles";

type Listener = (event: { data: string }) => void;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  sessionStorage.clear();
  history.replaceState(null, "", "/");
  document.body.innerHTML = "";
});

describe("the network and time seams", () => {
  it("hands a request to the fetch of the page", async () => {
    const answer = new Response("ok");
    const fetch = vi.fn(() => Promise.resolve(answer));
    vi.stubGlobal("fetch", fetch);
    const init = { method: "POST" };
    await expect(defaultFetch()("/x/", init)).resolves.toBe(answer);
    expect(fetch).toHaveBeenCalledWith("/x/", init);
  });

  it("reads the time and arms a timer its handle clears", () => {
    vi.useFakeTimers();
    vi.setSystemTime(5000);
    const clock = defaultClock();
    expect(clock.now()).toBe(5000);
    const ran = vi.fn();
    const dropped = vi.fn();
    clock.setTimeout(ran, 10);
    clock.clearTimeout(clock.setTimeout(dropped, 10));
    vi.advanceTimersByTime(10);
    expect(ran).toHaveBeenCalledTimes(1);
    expect(dropped).not.toHaveBeenCalled();
  });
});

describe("the seams over the location", () => {
  it("assigns a navigation, reloads the page and asks the confirm gate", () => {
    const location = { assign: vi.fn(), reload: vi.fn() };
    vi.stubGlobal("location", location);
    const confirm = vi.fn(() => true);
    vi.stubGlobal("confirm", confirm);
    defaultNavigate()("/next/");
    defaultReload()();
    expect(location.assign.mock.calls).toEqual([["/next/"]]);
    expect(location.reload).toHaveBeenCalledTimes(1);
    expect(defaultConfirm()("Sure?")).toBe(true);
    expect(confirm).toHaveBeenCalledWith("Sure?");
  });

  // A browser moves the address of a fragment navigation at once and loads nothing.
  it.each([
    ["a place on the page", "https://x.test/list/?q=1#row", 1],
    ["the place the page is on", "https://x.test/list/?q=1#top", 1],
    ["the top of the page", "https://x.test/list/?q=1#", 1],
    ["the address of the page itself", "https://x.test/list/?q=1", 0],
    ["a place on another page", "https://x.test/other/#row", 0],
  ])("loads a document for %s", (_name, url, reloads) => {
    const page = "https://x.test/list/?q=1";
    const location = {
      href: `${page}#top`,
      assign: vi.fn((to: string) => {
        if (to.startsWith(`${page}#`)) location.href = to;
      }),
      reload: vi.fn(),
    };
    vi.stubGlobal("location", location);
    defaultNavigate()(url);
    expect(location.assign).toHaveBeenCalledExactlyOnceWith(url);
    expect(location.reload).toHaveBeenCalledTimes(reloads);
  });
});

describe("the router's move on the page", () => {
  it("asks the browser for the place each time, never loading a document", () => {
    const location = { href: "https://x.test/", assign: vi.fn(), reload: vi.fn() };
    vi.stubGlobal("location", location);
    const host = defaultRouterHost();
    for (const hash of ["#x", "#x", "#"]) host.jump(`https://x.test/${hash}`);
    expect(location.assign.mock.calls).toEqual([
      ["https://x.test/#x"],
      ["https://x.test/#x"],
      ["https://x.test/#"],
    ]);
    expect(location.reload).not.toHaveBeenCalled();
  });
});

describe("the history seam", () => {
  it("pushes and replaces an entry on the origin of the page", () => {
    const adapter = defaultHistory();
    const before = history.length;
    adapter.push(resolved("/a/?q=1"), { key: "a" });
    expect(history.length).toBe(before + 1);
    expect(location.pathname + location.search).toBe("/a/?q=1");
    expect(history.state).toEqual({ key: "a" });
    adapter.replace(resolved("//b.example/c/"));
    expect(history.length).toBe(before + 1);
    expect(location.href).toBe(`${location.origin}//b.example/c/`);
    expect(history.state).toBeNull();
    adapter.push(resolved("/d/"));
    expect(history.state).toBeNull();
    adapter.replace(resolved("/e/"), { key: "e" });
    expect(history.state).toEqual({ key: "e" });
  });

  it("leaves an address off the origin for the browser to refuse", () => {
    const adapter = defaultHistory();
    expect(() => adapter.push(resolved("https://other.example/x/"))).toThrow();
    expect(() => adapter.replace(resolved("https://other.example/x/"))).toThrow();
    expect(location.pathname).toBe("/");
  });

  it("calls a popstate listener until its teardown", () => {
    const handler = vi.fn();
    const stop = defaultPopState().listen(handler);
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(handler).toHaveBeenCalledTimes(1);
    stop();
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(handler).toHaveBeenCalledTimes(1);
  });

  it("binds the router to clicks and submits and to the entry state", () => {
    const host = defaultRouterHost();
    const on = vi.fn();
    history.scrollRestoration = "auto";
    const stop = host.listen(on);
    expect(history.scrollRestoration).toBe("manual");
    document.body.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    document.body.dispatchEvent(new Event("submit", { bubbles: true }));
    expect(on.mock.calls.map(([event]) => (event as Event).type)).toEqual([
      "click",
      "submit",
    ]);
    stop();
    document.body.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(on).toHaveBeenCalledTimes(2);
    host.replace({ next: 1, kind: "nav", key: "k" }, "/k/");
    expect(host.state()).toEqual({ next: 1, kind: "nav", key: "k" });
    expect(location.pathname).toBe("/k/");
  });
});

describe("the session seam", () => {
  it("reads and writes a key of the session store", () => {
    const session = defaultSession();
    expect(session.get("k")).toBeNull();
    session.set("k", "v");
    expect(sessionStorage.getItem("k")).toBe("v");
    expect(session.get("k")).toBe("v");
    sessionStorage.removeItem("k");
    expect(session.get("k")).toBeNull();
  });

  it("answers nothing and keeps nothing while the store throws", () => {
    const refuse = (): never => {
      throw new DOMException("denied", "SecurityError");
    };
    const storage = Object.getPrototypeOf(sessionStorage) as Storage;
    vi.spyOn(storage, "getItem").mockImplementation(refuse);
    vi.spyOn(storage, "setItem").mockImplementation(refuse);
    const session = defaultSession();
    expect(session.get("k")).toBeNull();
    expect(() => session.set("k", "v")).not.toThrow();
  });
});

describe("the reveal seam", () => {
  interface Watcher {
    margin: string;
    report: IntersectionObserverCallback;
    observed: Element[];
  }

  function observers(): Watcher[] {
    const made: Watcher[] = [];
    class Stub {
      readonly #watcher: Watcher;

      constructor(
        report: IntersectionObserverCallback,
        init: IntersectionObserverInit,
      ) {
        if (init.rootMargin === "wide") throw new SyntaxError("bad margin");
        this.#watcher = { margin: String(init.rootMargin), report, observed: [] };
        made.push(this.#watcher);
      }

      observe(el: Element): void {
        this.#watcher.observed.push(el);
      }

      unobserve(el: Element): void {
        this.#watcher.observed.splice(this.#watcher.observed.indexOf(el), 1);
      }
    }
    vi.stubGlobal("IntersectionObserver", Stub);
    return made;
  }

  const seen = (watcher: Watcher, target: Element, isIntersecting: boolean): void =>
    watcher.report(
      [{ target, isIntersecting } as IntersectionObserverEntry],
      {} as IntersectionObserver,
    );

  it("shares one observer per margin and reports each element its own entries", () => {
    const made = observers();
    const adapter = defaultObserver();
    const [a, b, c] = [1, 2, 3].map(() => document.createElement("div"));
    const views = [vi.fn(), vi.fn(), vi.fn()];
    const stop = adapter.observe(a!, views[0]!, "10px");
    adapter.observe(b!, views[1]!, "10px");
    adapter.observe(c!, views[2]!, "");
    expect(made.map((watcher) => watcher.margin)).toEqual(["10px", ""]);
    expect(made[0]!.observed).toEqual([a, b]);
    seen(made[0]!, b!, true);
    seen(made[0]!, a!, false);
    expect(views.map((view) => view.mock.calls)).toEqual([[[false]], [[true]], []]);
    stop();
    expect(made[0]!.observed).toEqual([b]);
    seen(made[0]!, a!, true);
    expect(views[0]).toHaveBeenCalledTimes(1);
  });

  it("falls back to the plain observer for a margin the browser refuses", () => {
    const made = observers();
    const adapter = defaultObserver();
    const [a, b] = [1, 2].map(() => document.createElement("div"));
    const view = vi.fn();
    adapter.observe(a!, view, "wide");
    adapter.observe(b!, vi.fn(), "wide");
    expect(made.map((watcher) => watcher.margin)).toEqual([""]);
    expect(made[0]!.observed).toEqual([a, b]);
    seen(made[0]!, a!, true);
    expect(view).toHaveBeenCalledWith(true);
  });
});

describe("the move seam", () => {
  function nodes(): [HTMLElement, HTMLElement, HTMLElement] {
    document.body.innerHTML = '<div id="p"><i id="x"></i><b id="y"></b></div>';
    const get = (id: string): HTMLElement => document.getElementById(id)!;
    return [get("p"), get("x"), get("y")];
  }

  it("inserts the node where no atomic move exists", () => {
    const [parent, first, second] = nodes();
    defaultMove(parent, second, first);
    expect(parent.innerHTML).toBe('<b id="y"></b><i id="x"></i>');
  });

  describe("on a browser that moves atomically", () => {
    afterEach(() => {
      Reflect.deleteProperty(Element.prototype, "moveBefore");
      vi.resetModules();
    });

    async function withMove(moveBefore: (node: Node, before: Node | null) => void) {
      Object.defineProperty(Element.prototype, "moveBefore", {
        configurable: true,
        value: moveBefore,
      });
      vi.resetModules();
      return (await import("./adapters")).defaultMove;
    }

    it("moves the node without inserting it again", async () => {
      const moved = vi.fn();
      const move = await withMove(moved);
      const [parent, first, second] = nodes();
      const insert = vi.spyOn(parent, "insertBefore");
      move(parent, second, first);
      expect(moved).toHaveBeenCalledWith(second, first);
      expect(moved.mock.contexts[0]).toBe(parent);
      expect(insert).not.toHaveBeenCalled();
    });

    it("inserts the node when the atomic move refuses it", async () => {
      const move = await withMove(() => {
        throw new DOMException("other document", "HierarchyRequestError");
      });
      const [parent, first, second] = nodes();
      move(parent, second, first);
      expect(parent.innerHTML).toBe('<b id="y"></b><i id="x"></i>');
    });
  });
});

describe("the stream seams", () => {
  it("opens an event source and routes its events by name", () => {
    const sources: Source[] = [];
    class Source {
      static CLOSED = 2;
      readyState = 0;
      onopen: (() => void) | null = null;
      onerror: (() => void) | null = null;
      readonly listeners = new Map<string, Listener>();
      readonly close = vi.fn();

      constructor(
        readonly url: string,
        readonly init: EventSourceInit,
      ) {
        sources.push(this);
      }

      addEventListener(name: string, listener: Listener): void {
        this.listeners.set(name, listener);
      }
    }
    vi.stubGlobal("EventSource", Source);
    const [onMessage, onError, onControl, onOpen] = [
      vi.fn(),
      vi.fn(),
      vi.fn(),
      vi.fn(),
    ];
    const control = defaultEventSource().open(
      "/stream/",
      onMessage,
      onError,
      onControl,
      onOpen,
    );
    const source = sources[0]!;
    expect([source.url, source.init]).toEqual(["/stream/", { withCredentials: true }]);
    source.onopen!();
    expect(onOpen).toHaveBeenCalledTimes(1);
    source.listeners.get("next-patches")!({ data: "p" });
    expect(onMessage).toHaveBeenCalledWith("p");
    for (const name of ["next-hello", "next-skip", "next-end"])
      source.listeners.get(name)!({ data: name });
    expect(onControl.mock.calls).toEqual([
      ["next-hello", "next-hello"],
      ["next-skip", "next-skip"],
      ["next-end", "next-end"],
    ]);
    source.onerror!();
    source.readyState = Source.CLOSED;
    source.onerror!();
    expect(onError.mock.calls).toEqual([[false], [true]]);
    control.close();
    expect(source.close).toHaveBeenCalledTimes(1);
    defaultEventSource().open("/bare/", onMessage, onError);
    const bare = sources[1]!;
    expect(() => bare.onopen!()).not.toThrow();
    expect(() => bare.listeners.get("next-end")!({ data: "x" })).not.toThrow();
    expect(onControl).toHaveBeenCalledTimes(3);
  });

  it("opens a socket and hands its frames, its send and its close code over", () => {
    const sockets: Socket[] = [];
    class Socket {
      onopen: (() => void) | null = null;
      onmessage: ((event: { data: unknown }) => void) | null = null;
      onclose: ((event: { code: number }) => void) | null = null;
      onerror: (() => unknown) | null = null;
      readonly send = vi.fn();
      readonly close = vi.fn();

      constructor(readonly url: string) {
        sockets.push(this);
      }
    }
    vi.stubGlobal("WebSocket", Socket);
    const [onOpen, onMessage, onClose] = [vi.fn(), vi.fn(), vi.fn()];
    const control = defaultWebSocket().open("wss://x/", onOpen, onMessage, onClose);
    const socket = sockets[0]!;
    expect(socket.url).toBe("wss://x/");
    socket.onopen!();
    (onOpen.mock.calls[0]![0] as (data: string) => void)("frame");
    expect(socket.send).toHaveBeenCalledWith("frame");
    socket.onmessage!({ data: "in" });
    expect(onMessage).toHaveBeenCalledWith("in");
    expect(socket.onerror!()).toBeUndefined();
    socket.onclose!({ code: 1013 });
    expect(onClose).toHaveBeenCalledWith(1013);
    control.close();
    expect(socket.close).toHaveBeenCalledTimes(1);
  });

  it("reads the visibility of the tab and tells a listener of its changes", () => {
    const adapter = defaultVisibility();
    const state = vi.spyOn(document, "visibilityState", "get");
    state.mockReturnValue("hidden");
    expect(adapter.hidden()).toBe(true);
    state.mockReturnValue("visible");
    expect(adapter.hidden()).toBe(false);
    const listener = vi.fn();
    const stop = adapter.onChange(listener);
    document.dispatchEvent(new Event("visibilitychange"));
    stop();
    document.dispatchEvent(new Event("visibilitychange"));
    expect(listener).toHaveBeenCalledTimes(1);
  });
});

describe("the growth seam of the router", () => {
  function scrollHeight(): { value: number; restore: () => void } {
    const root = document.documentElement;
    const height = {
      value: 100,
      restore: () => {
        delete (root as { scrollHeight?: number }).scrollHeight;
      },
    };
    Object.defineProperty(root, "scrollHeight", {
      configurable: true,
      get: () => height.value,
    });
    return height;
  }

  const tick = (): Promise<void> => new Promise((resolve) => setTimeout(resolve));

  it("reports a scroll height that grows past a body the layout keeps fixed", async () => {
    const height = scrollHeight();
    const on = vi.fn();
    const controller = new AbortController();
    defaultRouterHost().grown(on, controller.signal);
    document.body.append(document.createElement("p"));
    await tick();
    expect(on).not.toHaveBeenCalled();
    height.value = 900;
    document.body.append(document.createElement("p"));
    await tick();
    expect(on).toHaveBeenCalledTimes(1);
    height.value = 1800;
    document.body.append(document.createElement("img"));
    document.body.lastElementChild!.dispatchEvent(new Event("load"));
    expect(on).toHaveBeenCalledTimes(2);
    controller.abort();
    height.value = 2700;
    document.body.append(document.createElement("p"));
    document.body.lastElementChild!.dispatchEvent(new Event("load"));
    await tick();
    expect(on).toHaveBeenCalledTimes(2);
    height.restore();
    document.body.replaceChildren();
  });
});
