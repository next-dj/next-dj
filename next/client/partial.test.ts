import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPartial as buildPartial } from "./partial";
import { createDiagnostics } from "./diagnostics";
import type { PartialAdapters, PartialDeps, PartialSurface, Runtime } from "./partial";
import type { Handlers } from "./kernel";
import type { Stack } from "./stack";
import type { DialogAdapter } from "./layers";
import { createSse } from "./sse";
import type { SseFactory, StreamMeta } from "./sse";
import type { TransportSink } from "./stream";
import type { FetchAdapter } from "./wire";
import type { WebSocketAdapter, WsTransportFactory } from "./ws";
import { createDefer } from "./defer";
import { createMore } from "./more";
import {
  HTML,
  VISIBLE,
  batchOps,
  manualPollClock,
  manualVisibility,
  chunkModules,
  closePage,
  feedPage,
  fillingSession,
  filterHtml,
  flush,
  heldFetch,
  landed,
  listHtml,
  listOps,
  livePage,
  markingDialog,
  memorySession,
  moreHtml,
  playedTransport,
  resolved,
  submit,
  unloaded,
  zoneHtml,
  zoneOp,
} from "./test-doubles";
import type { HeldRequest, LivePage } from "./test-doubles";
import type { ZonesFactory } from "./zones";
import { REQUEST_TIMEOUT_MS } from "./protocol";

// Every surface a test builds, reset after it so no stale listener takes its submit.
const built: PartialSurface[] = [];
const runtimes = new WeakMap<PartialSurface, Runtime>();
function createPartial(deps: PartialDeps): PartialSurface {
  const runtime = buildPartial(deps);
  built.push(runtime.partial);
  runtimes.set(runtime.partial, runtime);
  return runtime.partial;
}

// The kernel the chunks of a built surface install against.
const kernelOf = (surface: PartialSurface) => runtimes.get(surface)!.kernel;

// Close every layer of a surface, as a test ends with the address bar put back.
const dropLayers = (surface: PartialSurface): void =>
  (surface.layers as Stack)._reset();

afterEach(() => {
  for (const surface of built.splice(0)) surface._reset();
});

// A patches response the fetch returns so the wire resolves without a server.
function patchesResponse(body = '{"version":"v1","ops":[],"assets":[],"form":null}') {
  return new Response(body, {
    status: 200,
    headers: { "content-type": "application/vnd.next.patches+json" },
  });
}

const ENVELOPE_OK = JSON.stringify({ version: "v1", ops: [] });

// A dialog adapter the harness drives without jsdom's missing showModal.
function mockDialog(): DialogAdapter {
  return { open: () => () => undefined };
}

function makeSurface(context: Record<string, unknown> = {}) {
  const dispatched: { event: string; detail: Record<string, unknown> }[] = [];
  const merged: Record<string, unknown>[] = [];
  const partial = createPartial({
    ...chunkModules,
    context: () => context,
    dispatch: (event, detail) => dispatched.push({ event, detail }),
    mergeContext: (data) => merged.push(data),
  });
  return { partial, dispatched, merged };
}

describe("createPartial surface", () => {
  let partial: PartialSurface;
  let dispatched: { event: string; detail: Record<string, unknown> }[];

  beforeEach(() => {
    document.body.innerHTML = "";
    const made = makeSurface();
    partial = made.partial;
    dispatched = made.dispatched;
    partial._configure({ document });
  });

  it("apply runs the verbs through the configured document", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    partial.apply({
      version: "v1",
      ops: [{ op: "inner", target: { zone: "z" }, html: "new" }],
      assets: [],
      form: null,
    });
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");
  });

  it("a user-toggled details survives an unrequested morph patch", () => {
    document.body.innerHTML =
      '<div data-next-zone="z"><details id="d" open></details></div>';
    const details = document.querySelector<HTMLDetailsElement>("#d")!;
    // Stamps the element as user-owned, so the morph keeps its open state.
    details.dispatchEvent(new Event("toggle"));
    partial.apply({
      version: "v1",
      ops: [
        {
          op: "morph",
          target: { zone: "z" },
          html: '<div data-next-zone="z"><details id="d"></details></div>',
        },
      ],
      assets: [],
      form: null,
    });
    expect(document.querySelector("#d")!.hasAttribute("open")).toBe(true);
  });

  it("reads the history and navigation seams of the latest configuration", () => {
    const first: string[] = [];
    const second: string[] = [];
    const visited: string[] = [];
    partial._configure({
      document,
      history: { push: (href) => first.push(href), replace: () => undefined },
    });
    partial._configure({
      document,
      history: { push: (href) => second.push(href), replace: () => undefined },
      navigate: (url) => visited.push(url),
    });
    partial.apply({
      version: "v1",
      ops: [
        { op: "url", href: "/second/" },
        { op: "visit", href: "/away/" },
      ],
      assets: [],
      form: null,
    });
    expect(first).toEqual([]);
    expect(second).toEqual([`${location.origin}/second/`]);
    expect(visited).toEqual([`${location.origin}/away/`]);
  });

  it("defineOp registers a custom verb reachable from apply", () => {
    const seen: unknown[] = [];
    partial.defineOp("confetti", (patch) => seen.push(patch.origin));
    partial.apply({
      version: "v1",
      ops: [{ op: "confetti", origin: "btn" }],
      assets: [],
      form: null,
    });
    expect(seen).toEqual(["btn"]);
  });

  it("fires a wire error on the document as well as the bus", async () => {
    const onDocument = vi.fn();
    document.addEventListener("partial:error", onDocument);
    await partial.fetch({ url: "https://attacker.example/x/" });
    document.removeEventListener("partial:error", onDocument);
    expect((onDocument.mock.calls[0]![0] as CustomEvent).detail).toMatchObject({
      kind: "network",
    });
  });

  it.each([
    [
      "a fetch",
      "https://[::1",
      (surface: PartialSurface) => surface.fetch({ url: "https://[::1" }),
    ],
    [
      "an action",
      "http://exa mple.com/",
      (surface: PartialSurface) => surface.submit({ action: "http://exa mple.com/" }),
    ],
    [
      "a form",
      "https://[::1",
      (surface: PartialSurface) => {
        document.body.innerHTML = '<form action="https://[::1" data-next-action="u">';
        return surface.submit(document.querySelector("form")!);
      },
    ],
  ])("refuses %s whose URL %j parses as none", async (_name, url, send) => {
    const fetch = vi.fn<FetchAdapter>();
    partial._configure({ document, fetch });
    const error = { kind: "network", url, error: new Error("invalid URL"), zones: [] };
    await expect(send(partial)).resolves.toEqual({
      status: "error",
      applied: false,
      error,
    });
    expect(fetch).not.toHaveBeenCalled();
    expect(dispatched.filter((d) => d.event === "partial:error")).toEqual([
      { event: "partial:error", detail: error },
    ]);
    expect(dispatched.map((d) => d.event)).not.toContain("partial:before-request");
  });

  it("resolves a relative fetch against the page as it is called", async () => {
    const urls: string[] = [];
    partial._configure({
      document,
      fetch: async (url) => {
        urls.push(url);
        return new Response('{"version":"v1","ops":[],"assets":[],"form":null}', {
          headers: { "content-type": "application/vnd.next.patches+json" },
        });
      },
    });
    window.history.replaceState(null, "", "/a/1/");
    try {
      const sent = partial.fetch({ url: "ssh/", zone: "z" });
      window.history.pushState(null, "", "/a/1/ssh/");
      await sent;
      expect(urls).toEqual([`${location.origin}/a/1/ssh/`]);
      const before = dispatched.find((d) => d.event === "partial:before-request");
      expect(before!.detail.url).toBe(`${location.origin}/a/1/ssh/`);
    } finally {
      window.history.replaceState(null, "", "/");
    }
  });

  it("fetch sends the CSRF token set through setCsrf on unsafe methods", async () => {
    const calls: RequestInit[] = [];
    partial._configure({
      document,
      fetch: async (_url, init) => {
        calls.push(init);
        return new Response('{"version":"v1","ops":[],"assets":[],"form":null}', {
          status: 200,
          headers: { "content-type": "application/vnd.next.patches+json" },
        });
      },
      navigate: () => {},
    });
    partial.setCsrf({ header: "X-CSRFToken", token: "tok" });
    await partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(new Headers(calls[0]!.headers).get("X-CSRFToken")).toBe("tok");
  });

  it("a csrf meta in an applied envelope rotates the token for the next mutation", async () => {
    const calls: RequestInit[] = [];
    let body =
      '{"version":"v1","ops":[],"assets":[],"form":null,' +
      '"csrf":{"header":"X-CSRFToken","token":"rotated"}}';
    partial._configure({
      document,
      fetch: async (_url, init) => {
        calls.push(init);
        const r = new Response(body, {
          status: 200,
          headers: { "content-type": "application/vnd.next.patches+json" },
        });
        body = '{"version":"v1","ops":[],"assets":[],"form":null}';
        return r;
      },
      navigate: () => {},
    });
    partial.setCsrf({ header: "X-CSRFToken", token: "old" });
    await partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    await partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(new Headers(calls[1]!.headers).get("X-CSRFToken")).toBe("rotated");
  });

  it("a csrf meta applied outside a fetch rotates the inputs and the header as one", async () => {
    document.body.innerHTML =
      '<form><input name="csrfmiddlewaretoken" value="old"></form>';
    const calls: RequestInit[] = [];
    partial._configure({
      document,
      fetch: async (_url, init) => {
        calls.push(init);
        return patchesResponse();
      },
      navigate: () => {},
    });
    partial.setCsrf({ header: "X-CSRFToken", token: "old" });
    partial.apply({
      version: "",
      ops: [],
      csrf: { header: "X-CSRFToken", token: "rotated" },
    });
    await partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(document.querySelector("input")!.value).toBe("rotated");
    expect(new Headers(calls[0]!.headers).get("X-CSRFToken")).toBe("rotated");
  });

  it("a csrf meta of an envelope a listener vetoed rotates no carrier of the token", async () => {
    document.body.innerHTML =
      '<form><input name="csrfmiddlewaretoken" value="old"></form>';
    const calls: RequestInit[] = [];
    const replies = [
      '{"version":"v1","ops":[],"csrf":{"header":"X-CSRFToken","token":"rotated"}}',
    ];
    partial._configure({
      document,
      fetch: async (_url, init) => {
        calls.push(init);
        return patchesResponse(replies.shift());
      },
      navigate: () => {},
    });
    partial.setCsrf({ header: "X-CSRFToken", token: "old" });
    const veto = (event: Event): void => event.preventDefault();
    document.addEventListener("partial:before-apply", veto, { once: true });
    await partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    await partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(document.querySelector("input")!.value).toBe("old");
    expect(new Headers(calls[1]!.headers).get("X-CSRFToken")).toBe("old");
  });

  it("parseHook reaches the applier for a foreign content-type", async () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    partial._configure({
      document,
      fetch: async () =>
        new Response("stream-body", {
          status: 200,
          headers: { "content-type": "text/vnd.next.stream+html" },
        }),
      navigate: () => {},
    });
    partial.parseHook("text/vnd.next.stream+html", () => ({
      version: "v1",
      ops: [{ op: "inner", target: { zone: "z" }, html: "hooked" }],
      assets: [],
      form: null,
    }));
    await partial.fetch({ url: "/list/", zone: "z" });
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("hooked");
  });

  it("parseHook decodes stream frames with the backend content type", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { partial } = makeSurface({
      $realtime: { content_type: "text/vnd.next.stream+html; charset=utf-8" },
    });
    const source = playedTransport();
    partial._configure({ document, transports: [source.adapter] });
    partial.parseHook("text/vnd.next.stream+html", () => ({
      version: "v1",
      ops: [{ op: "inner", target: { zone: "z" }, html: "streamed" }],
      assets: [],
      form: null,
    }));
    document.body.insertAdjacentHTML(
      "beforeend",
      '<div data-next-stream="/stream/"></div>',
    );
    partial.stream.scan(document);
    source.opened[0]!.message("stream-body");
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe(
      "streamed",
    );
  });

  it("preserves stream metadata when parseHook unwraps a frame", () => {
    const { partial } = makeSurface({
      $realtime: { content_type: "text/vnd.next.stream+html" },
    });
    const source = playedTransport();
    partial._configure({ document, transports: [source.adapter] });
    partial.parseHook("text/vnd.next.stream+html", (_response, body) => {
      const wrapped = JSON.parse(body) as {
        envelope: Record<string, unknown>;
      };
      return wrapped.envelope;
    });
    document.body.insertAdjacentHTML(
      "beforeend",
      '<div data-next-stream="/stream/"></div>',
    );
    const received: unknown[] = [];
    partial.stream.on("updates", "item", (detail, meta) =>
      received.push({ detail, meta }),
    );
    partial.stream.scan(document);
    source.opened[0]!.message(
      JSON.stringify({
        envelope: {
          version: "v1",
          ops: [{ op: "event", name: "item", detail: { id: 3 } }],
          assets: [],
          form: null,
          topic: "updates",
          epoch: "a1",
          seq: 7,
          server_time: 1700000000,
        },
      }),
    );

    expect(received).toEqual([
      {
        detail: { id: 3 },
        meta: { topic: "updates", epoch: "a1", seq: 7, serverTime: 1700000000 },
      },
    ]);
  });

  it.each(["{}", "[]", '"text"'])(
    "reports a well-typed response whose JSON %s is no envelope as a parse error",
    async (body) => {
      partial._configure({ document, fetch: async () => patchesResponse(body) });
      await expect(partial.fetch({ url: "/list/", zone: "z" })).resolves.toMatchObject({
        status: "error",
        error: { kind: "parse", body },
      });
      const errors = dispatched.filter((d) => d.event === "partial:error");
      expect(errors.map((d) => d.detail)).toEqual([
        { kind: "parse", body, error: expect.any(TypeError), zones: ["z"] },
      ]);
    },
  );

  it("_reset clears custom ops, csrf, and configured adapters", async () => {
    partial.defineOp("confetti", () => undefined);
    partial.setCsrf({ header: "X-CSRFToken", token: "tok" });
    partial._reset();
    partial._configure({ document });
    partial.apply({
      version: "v1",
      ops: [{ op: "confetti" }],
      assets: [],
      form: null,
    });
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(true);
  });

  it("accepts requests after reset invalidates the previous wire", async () => {
    const fetch = vi.fn(async () => patchesResponse());
    partial._configure({ document, fetch });
    partial._reset();
    partial._configure({ document, fetch });

    await expect(partial.fetch({ url: "/feed/", zone: "z" })).resolves.toMatchObject({
      status: "ok",
    });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("keeps the configured fetch on the wire a reset rebuilds", async () => {
    const fetch = vi.fn(async () => patchesResponse());
    partial._configure({ document, fetch });
    partial._reset();

    await expect(partial.fetch({ url: "/feed/", zone: "z" })).resolves.toMatchObject({
      status: "ok",
    });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("emits partial:before-request before the fetch resolves", async () => {
    partial._configure({
      document,
      fetch: async () =>
        new Response('{"version":"v1","ops":[],"assets":[],"form":null}', {
          status: 200,
          headers: { "content-type": "application/vnd.next.patches+json" },
        }),
      navigate: () => {},
    });
    await partial.fetch({ url: "/list/", zone: "z" });
    expect(dispatched.some((d) => d.event === "partial:before-request")).toBe(true);
  });

  it("onMount runs over the initial DOM on ready and over inserted subtrees", () => {
    document.body.innerHTML = '<div data-next-zone="z"><span class="w">a</span></div>';
    const seen: string[] = [];
    partial._configure({ document });
    partial.onMount(".w", (el) => seen.push(el.textContent ?? ""));
    partial.ready();
    expect(seen).toEqual(["a"]);
    partial.apply({
      version: "v1",
      ops: [
        {
          op: "morph",
          target: { zone: "z" },
          html: '<div data-next-zone="z"><span class="w">b</span></div>',
        },
      ],
      assets: [],
      form: null,
    });
    expect(seen).toEqual(["a", "b"]);
  });

  it("onMount fires when the inserted subtree root itself matches the selector", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const seen: string[] = [];
    partial._configure({ document });
    partial.onMount('[data-next-zone="z"]', (el) => seen.push(el.textContent ?? ""));
    partial.apply({
      version: "v1",
      ops: [
        {
          op: "morph",
          target: { zone: "z" },
          html: '<div data-next-zone="z">new</div>',
        },
      ],
      assets: [],
      form: null,
    });
    expect(seen).toEqual(["new"]);
  });

  it("onMount registered after ready catches up over the present document", () => {
    document.body.innerHTML = "<div data-x>here</div>";
    const seen: Element[] = [];
    partial._configure({ document });
    partial.ready();
    partial.onMount("[data-x]", (el) => seen.push(el));
    expect(seen).toEqual([document.querySelector("[data-x]")]);
  });

  it("onMount registered before ready runs exactly once on ready", () => {
    document.body.innerHTML = "<div data-x>here</div>";
    const seen: string[] = [];
    partial._configure({ document });
    partial.onMount("[data-x]", (el) => seen.push(el.textContent ?? ""));
    partial.ready();
    expect(seen).toEqual(["here"]);
  });

  it("a late onMount still runs over a subtree inserted by a later apply", () => {
    document.body.innerHTML = '<div data-next-zone="z"><span class="w">a</span></div>';
    const seen: string[] = [];
    partial._configure({ document });
    partial.ready();
    partial.onMount(".w", (el) => seen.push(el.textContent ?? ""));
    expect(seen).toEqual(["a"]);
    partial.apply({
      version: "v1",
      ops: [
        {
          op: "morph",
          target: { zone: "z" },
          html: '<div data-next-zone="z"><span class="w">b</span></div>',
        },
      ],
      assets: [],
      form: null,
    });
    expect(seen).toEqual(["a", "b"]);
  });

  it("decodes a body through the parse hook its content type names", () => {
    partial.parseHook("application/x-custom", (_response, body) => ({ version: body }));
    expect(
      kernelOf(partial).parse("application/x-custom; charset=utf-8", "v9"),
    ).toEqual({
      version: "v9",
    });
    expect(kernelOf(partial).parse("application/json", '{"a":1}')).toEqual({ a: 1 });
  });

  it("a refresh op re-GETs the zone through the wire", async () => {
    document.body.innerHTML = '<div data-next-zone="poll">old</div>';
    const calls: { url: string; init: RequestInit }[] = [];
    partial._configure({
      document,
      fetch: async (url, init) => {
        calls.push({ url, init });
        return patchesResponse();
      },
      navigate: () => {},
    });
    partial.apply({
      version: "v1",
      ops: [{ op: "refresh", zone: "poll" }],
      assets: [],
      form: null,
    });
    await Promise.resolve();
    expect(calls).toHaveLength(1);
    expect(new Headers(calls[0]!.init.headers).get("X-Next-Zone")).toBe("poll");
  });

  it("_configure stops the pollers the previous configuration armed", async () => {
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const clock = manualPollClock();
    const calls: string[] = [];
    const fetch = async (url: string) => {
      calls.push(url);
      return patchesResponse();
    };
    partial._configure({ document, clock, fetch, navigate: () => {} });
    partial.ready();
    clock.tick();
    await Promise.resolve();
    expect(calls).toHaveLength(1);
    partial._configure({ document, clock, fetch, navigate: () => {} });
    clock.tick();
    await Promise.resolve();
    expect(calls).toHaveLength(1);
  });

  it("drops a response from a Wire replaced while its request is in flight", async () => {
    document.body.innerHTML = '<div data-next-zone="z">current</div>';
    const { partial: configured } = makeSurface();
    let resolveOld: ((response: Response) => void) | undefined;
    configured._configure({
      document,
      fetch: () => new Promise((resolve) => (resolveOld = resolve)),
    });

    const pending = configured.fetch({ url: "/feed/", zone: "z" });
    configured._configure({ document, fetch: async () => patchesResponse() });
    resolveOld?.(
      patchesResponse(
        JSON.stringify({
          version: "v1",
          ops: [{ op: "inner", target: { zone: "z" }, html: "stale" }],
          assets: [],
          form: null,
        }),
      ),
    );

    await expect(pending).resolves.toMatchObject({ status: "dropped" });
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("current");
  });

  it("_configure drops the asset watch the previous configuration armed", () => {
    Object.defineProperty(document, "readyState", {
      value: "loading",
      configurable: true,
    });
    const forget = vi.spyOn(document, "removeEventListener");
    partial._configure({ document });
    partial.ready();
    partial._configure({ document });
    Reflect.deleteProperty(document, "readyState");
    expect(forget.mock.calls.some(([type]) => type === "DOMContentLoaded")).toBe(true);
  });

  it("_reset drops the asset watch on the current document", () => {
    Object.defineProperty(document, "readyState", {
      value: "loading",
      configurable: true,
    });
    partial._configure({ document });
    partial.ready();
    const forget = vi.spyOn(document, "removeEventListener");
    partial._reset();
    Reflect.deleteProperty(document, "readyState");
    expect(forget.mock.calls.some(([type]) => type === "DOMContentLoaded")).toBe(true);
  });

  it("a poll tick GETs the host page while a layer holds the address bar", async () => {
    window.history.replaceState(null, "", "/host/");
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="5000"></div>';
    const clock = manualPollClock();
    const calls: string[] = [];
    partial._configure({
      document,
      clock,
      dialog: mockDialog(),
      fetch: async (url) => {
        calls.push(url);
        return patchesResponse();
      },
      navigate: () => {},
    });
    partial.ready();
    await partial.layers.open(null, "/modal/", "m");
    expect(window.location.pathname).toBe("/modal/");
    calls.length = 0;
    clock.tick();
    await Promise.resolve();
    expect(calls).toEqual([`${location.origin}/host/`]);
    dropLayers(partial);
    window.history.replaceState(null, "", "/");
  });

  it("a tick that marks a layer done closes it before it arms a poll or a stream", async () => {
    window.history.replaceState(null, "", "/host/");
    const clock = manualPollClock();
    const source = playedTransport();
    let html = '<div data-next-zone="m"></div>';
    partial._configure({
      document,
      clock,
      transports: [source.adapter],
      dialog: mockDialog(),
      fetch: async () =>
        patchesResponse(
          JSON.stringify({
            version: "v1",
            ops: [{ op: "morph", target: { zone: "m" }, html }],
            assets: [],
            form: null,
          }),
        ),
      navigate: () => {},
    });
    await partial.layers.open(null, "/modal/", "m");
    html =
      '<div data-next-zone="m" data-next-poll="5000" data-next-close="true">' +
      '<div data-next-stream="/stream/"></div></div>';
    await partial.fetch({ url: "/modal/", zone: "m" });
    expect(partial.layers.size()).toBe(0);
    expect(clock.intervals).not.toContain(5000);
    expect(source.opened).toEqual([]);
    window.history.replaceState(null, "", "/");
  });

  it("keeps every zone GET of a double-slash page on its own origin", async () => {
    window.history.replaceState(null, "", `${location.origin}//attacker.example/x/`);
    document.body.innerHTML =
      '<div data-next-zone="tick" data-next-poll="5000"></div>' +
      '<button data-next-accepted="tick">open</button>';
    const clock = manualPollClock();
    const calls: { url: string; init: RequestInit }[] = [];
    partial._configure({
      document,
      clock,
      dialog: mockDialog(),
      fetch: async (url, init) => {
        calls.push({ url, init });
        return patchesResponse();
      },
      navigate: () => {},
    });
    partial.ready();
    clock.tick();
    await partial.layers.open(document.querySelector("button"), "/modal/", "m");
    partial.layers.close({ result: null });
    await Promise.resolve();
    const page = `${location.origin}//attacker.example/x/`;
    expect(calls.map((call) => call.url)).toEqual([
      page,
      `${location.origin}/modal/`,
      page,
    ]);
    for (const call of calls) {
      expect(new URL(call.url).origin).toBe(location.origin);
      expect(call.init.mode).toBe("same-origin");
    }
    dropLayers(partial);
    window.history.replaceState(null, "", "/");
  });

  it("a host-page zone GET morphs the base zone, not an open layer's twin", async () => {
    window.history.replaceState(null, "", "/host/");
    document.body.innerHTML = '<div data-next-zone="dup" id="base">stale</div>';
    partial._configure({
      document,
      dialog: mockDialog(),
      fetch: async (url) => {
        const html =
          url === `${location.origin}/host/`
            ? '<div data-next-zone="dup" id="base">host</div>'
            : '<div data-next-zone="dup">modal</div>';
        return patchesResponse(
          JSON.stringify({
            version: "v1",
            ops: [{ op: "morph", target: { zone: "dup" }, html }],
            assets: [],
            form: null,
          }),
        );
      },
      navigate: () => {},
    });
    await partial.layers.open(null, "/modal/", "dup");
    const layerZone = document.querySelector('dialog [data-next-zone="dup"]')!;
    expect(layerZone.textContent).toBe("modal");
    await partial.fetch({ url: "/host/", zone: "dup" });
    expect(document.querySelector("#base")!.textContent).toBe("host");
    expect(layerZone.textContent).toBe("modal");
    dropLayers(partial);
    window.history.replaceState(null, "", "/");
  });

  it("opening a layer GETs its body through the wire", async () => {
    const calls: string[] = [];
    partial._configure({
      document,
      dialog: mockDialog(),
      fetch: async (url) => {
        calls.push(url);
        return patchesResponse();
      },
      navigate: () => {},
    });
    await partial.layers.open(null, "/wizard/", "access");
    expect(calls).toContain(`${location.origin}/wizard/`);
  });

  it("a delegated filter trigger fetches through the wire", async () => {
    document.body.innerHTML =
      '<form action="/c/" data-next-target="r">' +
      '<input name="q" value="x" data-next-trigger="input">' +
      "</form>";
    const calls: string[] = [];
    partial._configure({
      document,
      fetch: async (url) => {
        calls.push(url);
        return patchesResponse();
      },
      navigate: () => {},
    });
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    await Promise.resolve();
    expect(calls).toEqual([`${location.origin}/c/?q=x`]);
  });

  it("a form submit aborts its own in-flight validation through the wire", async () => {
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-validate="blur" data-next-action="u">' +
      '<input name="email" value="a@b.c">' +
      "</form>";
    const calls: { url: string; init: RequestInit }[] = [];
    partial._configure({
      document,
      fetch: async (url, init) => {
        calls.push({ url, init });
        return patchesResponse();
      },
      navigate: () => {},
    });
    const form = document.querySelector("form")!;
    document.querySelector("input")!.dispatchEvent(new FocusEvent("blur"));
    form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await Promise.resolve();
    // The submit ran without throwing, so the wire's abort seam fired.
    expect(calls.length).toBeGreaterThan(0);
  });

  it("fetches the stream chunk only once a scan finds a stream, then opens it", () => {
    const stream = unloaded<SseFactory>("stream");
    const lazy = createPartial({
      ...chunkModules,
      stream,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    const source = playedTransport();
    lazy._configure({
      document,
      transports: [source.adapter],
      visibility: manualVisibility(),
      websocket: { open: () => ({ close: () => undefined }) },
    });
    document.head.innerHTML = "";
    document.body.innerHTML = '<div data-next-zone="z"></div>';
    lazy.stream.scan(document);
    expect(stream.tags()).toBe(0);
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    lazy.stream.scan(document);
    expect(lazy.stream.size()).toBe(0);
    expect(stream.tags()).toBe(1);
    stream.land(createSse);
    expect(source.opened).toHaveLength(1);
    expect(lazy.stream.size()).toBe(1);
    lazy._reset();
  });

  it("builds the stream bridge from default seams when the page is not configured", async () => {
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockReturnValue(new Promise(() => undefined));
    const modules: PartialDeps = {
      ...chunkModules,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    };
    delete modules.ws;
    const lazy = createPartial({
      ...modules,
      context: () => ({}),
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    lazy.stream.scan(document);
    await Promise.resolve();
    await Promise.resolve();
    expect(lazy.stream.size()).toBe(1);
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([resolved("/stream/")]);
    lazy._reset();
  });

  it.each([
    ["no $realtime", {}],
    ["a $realtime without content_type", { $realtime: { transports: ["sse"] } }],
  ])("parseHook decodes stream frames with the stock content type on %s", (_, ctx) => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { partial } = makeSurface(ctx);
    const source = playedTransport();
    partial._configure({ document, transports: [source.adapter] });
    partial.parseHook("application/vnd.next.patches+json", () => ({
      version: "v1",
      ops: [{ op: "inner", target: { zone: "z" }, html: "stock" }],
      assets: [],
      form: null,
    }));
    document.body.insertAdjacentHTML(
      "beforeend",
      '<div data-next-stream="/stream/"></div>',
    );
    partial.stream.scan(document);
    source.opened[0]!.message("stream-body");
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("stock");
  });

  it.each([
    ["no $realtime", {}],
    ["an SSE-only $realtime", { $realtime: { transports: ["sse"] } }],
  ])("opens SSE without fetching the ws chunk on %s", (_, ctx) => {
    const ws = unloaded<WsTransportFactory>("ws");
    const lazy = createPartial({
      ...chunkModules,
      context: () => ctx,
      ws,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    const source = playedTransport();
    lazy._configure({ document, transports: [source.adapter] });
    document.head.innerHTML = "";
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    lazy.stream.scan(document);
    expect(ws.tags()).toBe(0);
    expect(source.opened).toHaveLength(1);
    lazy._reset();
  });

  it("subscribes nothing for a listener taken off before the stream chunk lands", () => {
    const stream = unloaded<SseFactory>("stream");
    const on = vi.fn(() => () => undefined);
    const lazy = createPartial({
      ...chunkModules,
      stream,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    lazy._configure({ document, transports: [playedTransport().adapter] });
    document.head.innerHTML = "";
    const off = lazy.stream.on("orders", "created", vi.fn());
    off();
    stream.land((deps) => ({ ...createSse(deps), on }));
    expect(on).not.toHaveBeenCalled();
    lazy._reset();
  });

  it("loads the stream chunk from the transport-neutral attribute", () => {
    const stream = unloaded<SseFactory>("stream");
    const lazy = createPartial({
      ...chunkModules,
      stream,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    const source = playedTransport();
    lazy._configure({ document, transports: [source.adapter] });
    document.head.innerHTML = "";
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    lazy.stream.scan(document);
    expect(stream.tags()).toBe(1);
    stream.land(createSse);
    expect(source.opened).toHaveLength(1);
    lazy._reset();
  });

  it("loads no stream chunk for a stream attribute with an empty url", () => {
    const stream = unloaded<SseFactory>("stream");
    const lazy = createPartial({
      ...chunkModules,
      stream,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    document.head.innerHTML = "";
    document.body.innerHTML = '<div data-next-stream=""></div>';
    lazy.stream.scan(document);
    expect(stream.tags()).toBe(0);
    document.documentElement.setAttribute("data-next-streamed", "");
    lazy.stream.scan(document);
    expect(stream.tags()).toBe(0);
    document.documentElement.removeAttribute("data-next-streamed");
    lazy._reset();
  });

  it("waits for the websocket module before loading the stream bridge", async () => {
    const source = playedTransport("ws");
    const websocket: WsTransportFactory = () => ({
      up: vi.fn(),
      http: vi.fn(),
      renew: vi.fn(),
      tag: vi.fn(),
      ...source.adapter,
    });
    const lazy = createPartial({
      ...chunkModules,
      context: () => ({ $realtime: { transports: ["ws"] } }),
      ws: landed(websocket),
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    lazy._configure({ document, visibility: manualVisibility() });
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    lazy.stream.scan(document);
    expect(source.opened).toEqual([]);
    await Promise.resolve();
    await Promise.resolve();
    expect(source.opened).toHaveLength(1);
    lazy._reset();
  });

  it("hands the request ids sent before the bridge to it, so their echoes drop", () => {
    const stream = unloaded<SseFactory>("stream");
    const applied: Record<string, unknown>[] = [];
    const lazy = createPartial({
      ...chunkModules,
      stream,
      dispatch: (event, detail) => {
        if (event === "partial:applied") applied.push(detail);
      },
      mergeContext: () => undefined,
    });
    const source = playedTransport();
    lazy._configure({
      document,
      transports: [source.adapter],
      visibility: manualVisibility(),
    });
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="z">old</div>';
    lazy.stream.scan(document);
    // Only the last ECHO_LIMIT ids are kept, as the bridge's own ring keeps them.
    for (let i = 0; i < 26; i += 1) lazy.stream.remember(`r${i}`);
    stream.land(createSse);
    const event = (id: string): string =>
      JSON.stringify({
        version: "v1",
        request_id: id,
        ops: [{ op: "inner", target: { zone: "z" }, html: id }],
      });
    source.opened[0]!.message(event("r25"));
    expect(applied).toEqual([]);
    source.opened[0]!.message(event("r0"));
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("r0");
    lazy._reset();
  });

  it("keeps one bridge across scans and feeds it later ids directly", () => {
    const lazy = createPartial({
      ...chunkModules,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    const source = playedTransport();
    lazy._configure({
      document,
      transports: [source.adapter],
      visibility: manualVisibility(),
    });
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="z">old</div>';
    lazy.stream.scan(document);
    lazy.stream.scan(document);
    expect(source.opened).toHaveLength(1);
    lazy.stream.remember("own");
    source.opened[0]!.message(
      JSON.stringify({
        version: "v1",
        request_id: "own",
        ops: [{ op: "inner", target: { zone: "z" }, html: "echo" }],
      }),
    );
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("old");
    lazy._reset();
  });

  it("a stream chunk landing after a reset scans nothing for the dead pass", () => {
    const stream = unloaded<SseFactory>("stream");
    const lazy = createPartial({
      ...chunkModules,
      stream,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    const source = playedTransport();
    lazy._configure({
      document,
      transports: [source.adapter],
      visibility: manualVisibility(),
    });
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="z">old</div>';
    lazy.stream.scan(document);
    lazy.stream.remember("stale");
    lazy._reset();
    stream.land(createSse);
    expect(source.opened).toEqual([]);
    lazy.stream.scan(document);
    expect(source.opened).toHaveLength(1);
    // The reset dropped the buffered id with the rest of the bridge state.
    source.opened[0]!.message(
      JSON.stringify({
        version: "v1",
        request_id: "stale",
        ops: [{ op: "inner", target: { zone: "z" }, html: "fresh" }],
      }),
    );
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("fresh");
    lazy._reset();
  });

  it("an SSE event applies through the same pipeline as a response", () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="z">old</div>';
    const source = playedTransport();
    partial._configure({
      document,
      transports: [source.adapter],
      visibility: manualVisibility(),
    });
    partial.stream.scan(document);
    expect(source.opened).toHaveLength(1);
    source.opened[0]!.message(
      JSON.stringify({
        version: "v1",
        ops: [{ op: "inner", target: { zone: "z" }, html: "live" }],
        assets: [],
        form: null,
      }),
    );
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("live");
  });

  it("asserts the payload version on the first request and reloads for a release", async () => {
    const own = makeSurface({ $version: "v7" }).partial;
    const reload = vi.fn();
    const calls: RequestInit[] = [];
    own._configure({
      document,
      reload,
      fetch: async (_url, init) => {
        calls.push(init);
        return patchesResponse('{"version":"v8","ops":[],"assets":[],"form":null}');
      },
    });
    own.ready();
    await own.fetch({ url: "/", zone: "z" });
    expect(new Headers(calls[0]!.headers).get("X-Next-Version")).toBe("v7");
    expect(reload).toHaveBeenCalledTimes(1);
    kernelOf(own).release();
    expect(reload).toHaveBeenCalledTimes(1);
    const passed = performance.now() + REQUEST_TIMEOUT_MS;
    vi.spyOn(performance, "now").mockReturnValue(passed);
    kernelOf(own).release();
    expect(reload).toHaveBeenCalledTimes(2);
    own._reset();
  });

  it("reloads once when a live stream's server speaks another protocol", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const source = playedTransport();
    const reload = vi.fn();
    partial._configure({
      document,
      transports: [source.adapter],
      visibility: manualVisibility(),
      reload,
      session: memorySession(),
    });
    partial.stream.scan(document);
    source.opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 9, topics: {} }),
    );
    expect(reload).toHaveBeenCalledTimes(1);
    expect(source.opened[0]!.closed).toBe(true);
  });

  it("asks for one load a wait, however often a stream of another release returns", () => {
    vi.useFakeTimers({
      toFake: ["Date", "performance", "setTimeout", "clearTimeout"],
    });
    vi.spyOn(Math, "random").mockReturnValue(0);
    const session = memorySession();
    // A page whose stream greets it in another protocol at every return.
    const visit = () => {
      const greet = vi.fn((sink: TransportSink) => sink.hello('{"protocol":9}'));
      const page = makeSurface();
      const reload = vi.fn();
      page.partial._configure({
        transports: [
          {
            name: "sse",
            open(_url, sink) {
              setTimeout(greet, 10, sink);
              return { close: () => undefined };
            },
          },
        ],
        visibility: manualVisibility(),
        reload,
        session,
      });
      document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
      page.partial.stream.scan(document);
      const told = (): number[] => [
        reload.mock.calls.length,
        page.dispatched.filter(({ event }) => event === "partial:error").length,
      ];
      return { greet, told, over: () => page.partial._reset() };
    };
    try {
      const first = visit();
      vi.advanceTimersByTime(25_000);
      expect(first.greet.mock.calls.length).toBeGreaterThan(3);
      expect(first.told()).toEqual([1, 0]);
      first.over();
      for (const pause of [32_000, 64_000]) {
        const page = visit();
        vi.advanceTimersByTime(pause - 1000);
        expect(page.greet.mock.calls.length).toBeGreaterThan(3);
        expect(page.told()).toEqual([0, 1]);
        vi.advanceTimersByTime(2000);
        expect(page.told()).toEqual([1, 1]);
        page.over();
      }
    } finally {
      vi.useRealTimers();
      vi.restoreAllMocks();
    }
  });

  describe("a load asked for once, on the page an old server answered", () => {
    const FORM =
      '<form action="/act/" method="post" data-next-action="u"><input name="t"></form>';

    beforeEach(() => {
      vi.useFakeTimers();
      vi.spyOn(Math, "random").mockReturnValue(0);
    });

    afterEach(() => {
      vi.useRealTimers();
      vi.restoreAllMocks();
    });

    // The page of release v1 over the causes the page before it handed on.
    function old(left: string) {
      const session = memorySession();
      session.set("next:left", left);
      const page = makeSurface({ $version: "v1" });
      const reload = vi.fn();
      page.partial._configure({
        document,
        session,
        reload,
        fetch: async () => patchesResponse('{"version":"v2","ops":[]}'),
      });
      document.body.innerHTML = FORM;
      page.partial.ready();
      const type = (value: string): void => {
        const input = document.querySelector("input")!;
        input.value = value;
        input.dispatchEvent(new Event("input", { bubbles: true }));
      };
      return { ...page, reload, type, kernel: kernelOf(page.partial) };
    }

    it("comes once the text is gone that held it back", async () => {
      const page = old("1\n0\nrelease");
      page.kernel.release();
      page.type("typed");
      await vi.advanceTimersByTimeAsync(10 * 60_000);
      expect(page.reload).not.toHaveBeenCalled();
      page.type("");
      await vi.advanceTimersByTimeAsync(60_000);
      expect(page.reload).toHaveBeenCalledTimes(1);
    });

    it("comes after a visit that landed in between", async () => {
      const page = old("");
      const act = page.kernel.act();
      page.kernel.release();
      act.land();
      act.end();
      expect(page.reload).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(page.reload).toHaveBeenCalledTimes(1);
    });

    it("comes after the next pause once the text it waited for was sent", async () => {
      const page = old("1\n0\nversion v2");
      await page.partial.fetch({ url: "/", zone: "z" });
      page.type("typed");
      await vi.advanceTimersByTimeAsync(60_000);
      const outcome = await page.partial.submit(document.querySelector("form")!);
      expect(outcome).toMatchObject({ status: "ok", applied: false, leaving: false });
      expect(page.reload).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(page.reload).toHaveBeenCalledTimes(1);
      const errors = page.dispatched.filter(({ event }) => event === "partial:error");
      expect(errors).toHaveLength(2);
    });

    it("comes for a click whose own load led nowhere", async () => {
      const page = old("");
      page.partial._configure({
        document,
        session: memorySession(),
        reload: page.reload,
        navigate: () => undefined,
        fetch: async () =>
          new Response("", { status: 409, headers: { "X-Next-Version": "v2" } }),
      });
      await page.partial.fetch({ url: "/list/", zone: "z", turn: "zone" });
      expect(page.reload).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(2 * 60_000);
      expect(page.reload).toHaveBeenCalledTimes(1);
    });
  });

  it("a stream resync outlives the container of its stream", async () => {
    window.history.replaceState(null, "", "/");
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="z">old</div>';
    const source = playedTransport();
    let answer: ((response: Response) => void) | undefined;
    partial._configure({
      document,
      transports: [source.adapter],
      visibility: manualVisibility(),
      fetch: () => new Promise<Response>((resolve) => (answer = resolve)),
      navigate: () => undefined,
    });
    partial.stream.scan(document);
    source.opened[0]!.control(
      "next-hello",
      JSON.stringify({ protocol: 2, topics: { room: { epoch: "e", seq: 1 } } }),
    );
    await vi.waitFor(() => expect(answer).toBeDefined());
    document.querySelector('[data-next-stream="/stream/"]')!.remove();
    await vi.waitFor(() => expect(source.opened[0]!.closed).toBe(true));
    answer!(
      patchesResponse(
        JSON.stringify({
          version: "v1",
          ops: [{ op: "inner", target: { zone: "z" }, html: "synced" }],
          assets: [],
          form: null,
        }),
      ),
    );
    await vi.waitFor(() =>
      expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe(
        "synced",
      ),
    );
  });

  it("a host meta from a stream or a zone GET under a layer survives its close", async () => {
    window.history.replaceState(null, "", "/inbox/");
    document.title = "Inbox (0)";
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const source = playedTransport();
    const meta = (title: string) =>
      JSON.stringify({
        version: "v1",
        ops: [{ op: "meta", title }],
        assets: [],
        form: null,
      });
    partial._configure({
      document,
      dialog: mockDialog(),
      transports: [source.adapter],
      visibility: manualVisibility(),
      fetch: async (url) =>
        patchesResponse(meta(url.endsWith("/inbox/7/") ? "Mail 7" : "Inbox (4)")),
    });
    partial.stream.scan(document);
    await partial.layers.open(null, "/inbox/7/", "mail");
    expect(document.title).toBe("Mail 7");
    source.opened[0]!.message(meta("Inbox (3)"));
    expect(document.title).toBe("Mail 7");
    partial.layers.close({ result: 1 });
    expect(document.title).toBe("Inbox (3)");
    await partial.layers.open(null, "/inbox/7/", "mail");
    await partial.fetch({ url: "/inbox/", zone: "list" });
    expect(document.title).toBe("Mail 7");
    partial.layers.close({ result: 1 });
    expect(document.title).toBe("Inbox (4)");
  });

  it("a stream frame leaves a pop still on its way to the answer of the pop", () => {
    window.history.replaceState(null, "", "/list/");
    document.title = "List";
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const source = playedTransport();
    let back: (() => void) | undefined;
    partial._configure({
      document,
      transports: [source.adapter],
      visibility: manualVisibility(),
      popstate: {
        listen(handler) {
          back = handler;
          return () => undefined;
        },
      },
    });
    kernelOf(partial).serve("pop", () => ["/detail/", () => undefined]);
    partial.stream.scan(document);
    const moves = () =>
      dispatched
        .filter(({ event }) => event === "next:navigated")
        .map(({ detail }) => [detail.action, detail.title]);
    window.history.replaceState(null, "", "/detail/");
    back!();
    source.opened[0]!.message(ENVELOPE_OK);
    source.opened[0]!.message(
      JSON.stringify({ version: "v1", ops: [{ op: "meta", title: "List (2)" }] }),
    );
    expect(moves()).toEqual([]);
    expect(document.title).toBe("List");
    partial.apply(
      { version: "v1", ops: [{ op: "meta", title: "Detail" }] },
      { owner: "/detail/" },
    );
    expect(moves()).toEqual([["pop", "Detail"]]);
    window.history.replaceState(null, "", "/");
  });

  it("an SSE resume re-GETs the zones of the page through the wire", async () => {
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="poll"></div>';
    const source = playedTransport();
    const visibility = manualVisibility();
    const calls: { url: string; init: RequestInit }[] = [];
    let clock = 0;
    partial._configure({
      document,
      transports: [source.adapter],
      visibility,
      fetch: async (url, init) => {
        calls.push({ url, init });
        return patchesResponse();
      },
      navigate: () => {},
    });
    const nowSpy = vi.spyOn(performance, "now").mockImplementation(() => clock);
    partial.stream.scan(document);
    source.opened[0]!.message(
      JSON.stringify({
        version: "v1",
        ops: [{ op: "refresh", zone: "poll" }],
        assets: [],
        form: null,
      }),
    );
    await flush();
    // Drop the refresh op's own fetch, so the next call can only be the revalidation.
    calls.length = 0;
    visibility.setHidden(true);
    clock = 5000;
    visibility.setHidden(false);
    await flush();
    nowSpy.mockRestore();
    expect(
      calls.some((c) => new Headers(c.init.headers).get("X-Next-Zone") === "poll"),
    ).toBe(true);
  });

  it("the dev channel reaches the applier's boundary diagnostics", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    vi.spyOn(console, "debug").mockImplementation(() => {});
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const wire = {
      version: "v1",
      ops: [null, { op: "inner", target: { zone: "z" }, html: "new" }],
      assets: [],
      form: null,
    };
    partial._configure({ document, dev: true, diagnostics: createDiagnostics() });
    partial.apply(wire);
    expect(warn).toHaveBeenCalledWith("[next] dropped malformed ops: 1");
    warn.mockClear();
    partial._configure({ document });
    partial.apply(wire);
    expect(warn).not.toHaveBeenCalled();
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");
  });

  it("warns in dev that an element fetch found no boundaries bundle to serve it", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    document.body.innerHTML = '<div id="b" data-next-boundary="b"></div>';
    const el = document.getElementById("b")!;
    await expect(partial.fetch(el)).resolves.toMatchObject({ status: "dropped" });
    expect(warn).not.toHaveBeenCalled();
    partial._configure({ dev: true, diagnostics: createDiagnostics() });
    await expect(partial.fetch(el)).resolves.toMatchObject({ status: "dropped" });
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("boundaries bundle"), el);
    partial._configure({ dev: false });
  });

  it("opening the dev channel keeps the ops registered before it", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const seen: unknown[] = [];
    // A verb registered before the dev channel opens must survive it.
    partial.defineOp("confetti", (patch) => seen.push(patch.origin));
    partial._configure({ dev: true, diagnostics: createDiagnostics() });
    partial.apply({
      version: "v1",
      ops: [null, { op: "confetti", origin: "btn" }],
      assets: [],
      form: null,
    });
    expect(seen).toEqual(["btn"]);
    // The dropped-ops warning proves the channel really opened.
    expect(warn).toHaveBeenCalledWith("[next] dropped malformed ops: 1");
  });

  it("opening the dev channel keeps the parse hooks registered before it", async () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    partial._configure({
      document,
      fetch: async () =>
        new Response("stream-body", {
          status: 200,
          headers: { "content-type": "text/vnd.next.stream+html" },
        }),
      navigate: () => {},
    });
    partial.parseHook("text/vnd.next.stream+html", () => ({
      version: "v1",
      ops: [{ op: "inner", target: { zone: "z" }, html: "hooked" }],
      assets: [],
      form: null,
    }));
    partial._configure({ dev: true });
    await partial.fetch({ url: "/list/", zone: "z" });
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("hooked");
  });

  it("opening the dev channel keeps the nonce taken at the bootstrap", () => {
    document.head.innerHTML = "";
    const boot = document.createElement("script");
    boot.nonce = "nonce-7a3f";
    Object.defineProperty(document, "currentScript", {
      value: boot,
      configurable: true,
    });
    const made = makeSurface();
    // The inline `_init` opens the channel carrying no nonce of its own.
    Object.defineProperty(document, "currentScript", {
      value: document.createElement("script"),
      configurable: true,
    });
    made.partial._configure({ dev: true });
    made.partial.apply({
      version: "v1",
      ops: [],
      assets: [{ kind: "css", url: "", inline: ".z{}", load: "link" }],
      form: null,
    });
    Object.defineProperty(document, "currentScript", {
      value: null,
      configurable: true,
    });
    expect(document.head.querySelector("style")!.nonce).toBe("nonce-7a3f");
    made.partial._reset();
  });

  it("the dev channel reaches the trigger attribute diagnostics", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    document.body.innerHTML = '<div data-next-zone="t" data-next-poll="soon"></div>';
    partial._configure({ document, dev: true, diagnostics: createDiagnostics() });
    partial.ready();
    expect(warn).toHaveBeenCalledWith(
      expect.stringContaining('data-next-poll="soon" is not a whole number'),
    );
    warn.mockClear();
    partial._configure({ document });
    partial.ready();
    expect(warn).not.toHaveBeenCalled();
  });

  it("a dev chunk landing after ready validates the mounted page once", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    document.body.innerHTML = '<div data-next-zone="t" data-next-defer="soon"></div>';
    partial._configure({ document, dev: true });
    partial.ready();
    expect(warn).not.toHaveBeenCalled();
    const diagnostics = createDiagnostics();
    partial._configure({ dev: true, diagnostics });
    partial._configure({ dev: true });
    expect(warn).toHaveBeenCalledOnce();
    expect(warn.mock.calls[0]![0]).toContain('data-next-defer="soon"');
  });

  it("onMount returns a teardown that unregisters the callback", () => {
    document.body.innerHTML = '<div data-next-zone="z"><span class="w">a</span></div>';
    const seen: string[] = [];
    partial._configure({ document });
    const off = partial.onMount(".w", (el) => seen.push(el.textContent ?? ""));
    off();
    partial.ready();
    expect(seen).toEqual([]);
  });

  it("a second onMount teardown after removal is a no-op", () => {
    partial._configure({ document });
    const off = partial.onMount(".w", () => undefined);
    off();
    expect(() => off()).not.toThrow();
  });

  it("layers and stream getters expose the live sub-surfaces", () => {
    partial._configure({
      document,
      dialog: mockDialog(),
      transports: [playedTransport().adapter],
      visibility: manualVisibility(),
    });
    expect(typeof partial.layers.open).toBe("function");
    expect(typeof partial.stream.scan).toBe("function");
    expect(partial.stream.offset()).toBe(0);
  });

  it("exposes topic listeners, stream metadata, and clock through the lazy facade", () => {
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    const source = playedTransport();
    partial._configure({
      document,
      transports: [source.adapter],
      visibility: manualVisibility(),
    });
    const received: {
      detail: Record<string, unknown>;
      meta: StreamMeta;
      current: StreamMeta | undefined;
    }[] = [];
    expect(partial.stream.now()).toBeGreaterThan(0);
    partial.stream.remember("queued-id");
    const off = partial.stream.on("room:1", "room:update", (detail, meta) => {
      received.push({ detail, meta, current: partial.stream.meta() });
    });
    partial.stream.on("room:1", "another", () => undefined);
    partial.stream.remember("live-id");
    expect(partial.stream.now()).toBeGreaterThan(0);
    partial.stream.scan(document);
    source.opened[0]!.message(
      JSON.stringify({
        version: "v1",
        ops: [{ op: "event", name: "room:update", detail: { count: 2 } }],
        assets: [],
        form: null,
        topic: "room:1",
        seq: 1,
        server_time: Date.now(),
      }),
    );
    expect(received[0]?.detail).toEqual({ count: 2 });
    expect(received[0]?.meta).toMatchObject({ topic: "room:1", seq: 1 });
    expect(received[0]?.meta.connection).toBeUndefined();
    expect(received[0]?.current).toEqual(received[0]?.meta);
    expect(partial.stream.meta()).toBeUndefined();
    off();
    partial._reset();
  });

  it("ignores a stream chunk that lands after its scan was reset", () => {
    const streamChunk = unloaded<SseFactory>("stream");
    const late = createPartial({
      ...chunkModules,
      stream: streamChunk,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    const source = playedTransport();
    late._configure({
      document,
      transports: [source.adapter],
      visibility: manualVisibility(),
    });
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    late.stream.scan(document);
    late._reset();
    streamChunk.land(createSse);
    expect(source.opened).toEqual([]);
  });

  it("ignores a stream listener whose lazy chunk lands after reset", () => {
    const stream = unloaded<SseFactory>("stream");
    const lazy = createPartial({
      ...chunkModules,
      stream,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    const seen: unknown[] = [];
    lazy.stream.on("room:1", "room:update", (...args) => seen.push(args));
    lazy._reset();
    stream.land(createSse);
    expect(seen).toEqual([]);
  });

  it("_configure swaps in the injected history seam", () => {
    const history: PartialAdapters["history"] = { push: vi.fn(), replace: vi.fn() };
    partial._configure({ document, history });
    expect(() => partial._configure({ document, history })).not.toThrow();
  });

  it("a surface built on a session of its own leaves the browser's alone", () => {
    sessionStorage.clear();
    const session = memorySession();
    const made = buildPartial(
      { ...chunkModules, dispatch: () => undefined, mergeContext: () => undefined },
      { session },
    );
    expect(session.get("next:left")).toBe("");
    expect(sessionStorage.getItem("next:left")).toBeNull();
    made.partial._reset();
  });

  it("_configure naming no seam at all rebuilds nothing", () => {
    const made = makeSurface();
    const seen: unknown[] = [];
    made.partial.defineOp("confetti", (patch) => seen.push(patch.origin));
    made.partial._configure({});
    made.partial.apply({
      version: "v1",
      ops: [{ op: "confetti", origin: "btn" }],
      assets: [],
      form: null,
    });
    expect(seen).toEqual(["btn"]);
    made.partial._reset();
  });

  it("a refresh op falls back to the global document path and query when none is injected", async () => {
    document.body.innerHTML = '<div data-next-zone="poll">old</div>';
    const calls: { url: string }[] = [];
    partial._configure({
      fetch: async (url) => {
        calls.push({ url });
        return patchesResponse();
      },
      navigate: () => {},
    });
    partial.apply({
      version: "v1",
      ops: [{ op: "refresh", zone: "poll" }],
      assets: [],
      form: null,
    });
    await Promise.resolve();
    expect(calls).toHaveLength(1);
    const { origin, pathname, search } = document.location;
    expect(calls[0]!.url).toBe(origin + pathname + search);
  });
});

describe("Next.partial.submit", () => {
  const FORM =
    '<div data-next-zone="z">old</div>' +
    '<form action="/_next/form/u/" data-next-action="u" data-next-target="z">' +
    '<input name="title" value="x"></form>';

  function answering(...bodies: string[]) {
    const made = makeSurface();
    const calls: { url: string; init: RequestInit }[] = [];
    const replies: ((r: Response) => void)[] = [];
    made.partial._configure({
      document,
      navigate: () => undefined,
      fetch: (url, init) => {
        calls.push({ url, init });
        const body = bodies.shift();
        return body === undefined
          ? new Promise<Response>((resolve) => replies.push(resolve))
          : Promise.resolve(patchesResponse(body));
      },
    });
    const fields = (n: number): [string, FormDataEntryValue][] => [
      ...(calls[n]!.init.body as FormData),
    ];
    return { ...made, calls, replies, fields };
  }

  beforeEach(() => {
    document.body.innerHTML = FORM;
  });

  it("resolves an applied form reply as ok and fires the usual events", async () => {
    const reply = JSON.stringify({
      version: "v1",
      ops: [{ op: "inner", target: { zone: "z" }, html: "new" }],
    });
    const s = answering(reply);
    const outcome = await s.partial.submit(document.querySelector("form")!);
    expect(outcome).toMatchObject({ status: "ok", applied: true, errors: undefined });
    expect(outcome.envelope?.ops).toHaveLength(1);
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");
    expect(s.calls[0]!.url).toBe(`${location.origin}/_next/form/u/`);
    expect(new Headers(s.calls[0]!.init.headers).get("X-Next-Zone")).toBe("z");
    expect(s.fields(0)).toEqual([["title", "x"]]);
    const events = s.dispatched.map((d) => d.event);
    expect(events).toEqual([
      "partial:submit-start",
      "partial:before-request",
      "partial:before-apply",
      "partial:applied",
      "partial:settled",
      "partial:submit-end",
    ]);
    const applied = s.dispatched[3]!.detail;
    expect(applied).toMatchObject({ envelope: outcome.envelope, ok: true });
    expect(s.dispatched[4]!.detail).toEqual({
      zones: ["z"],
      boundaries: [],
      status: "ok",
    });
    expect(s.dispatched[5]!.detail).toMatchObject({ submitter: null, status: "ok" });
  });

  it("announces a submit event's start and end on the bus around the request", async () => {
    const s = answering(ENVELOPE_OK);
    const form = document.querySelector("form")!;
    form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await flush();
    const events = s.dispatched.map((d) => d.event);
    expect(events[0]).toBe("partial:submit-start");
    expect(events.at(-1)).toBe("partial:submit-end");
    expect(s.dispatched.at(-1)!.detail).toEqual({
      form,
      submitter: null,
      status: "ok",
      applied: true,
      envelope: { version: "v1", ops: [], assets: [], form: null },
    });
    expect(form.hasAttribute("data-next-pending")).toBe(false);
  });

  it("marks the zone a submit targets busy until the reply settles", async () => {
    const s = answering();
    const zone = document.querySelector('[data-next-zone="z"]')!;
    const sent = s.partial.submit(document.querySelector("form")!);
    expect(zone.hasAttribute("data-next-busy")).toBe(true);
    expect(zone.getAttribute("aria-busy")).toBe("true");
    s.replies[0]!(patchesResponse(ENVELOPE_OK));
    await sent;
    expect(zone.hasAttribute("data-next-busy")).toBe(false);
    expect(zone.hasAttribute("aria-busy")).toBe(false);
  });

  it("resolves an invalid form with its errors", async () => {
    const errors = { title: ["Too short."] };
    const s = answering(
      JSON.stringify({
        version: "v1",
        ops: [],
        form: { uid: "u", valid: false, errors },
      }),
    );
    await expect(
      s.partial.submit(document.querySelector("form")!),
    ).resolves.toMatchObject({ status: "invalid", applied: true, errors });
  });

  it("resolves a reply the page refused to apply as not applied", async () => {
    const s = answering(ENVELOPE_OK);
    document.addEventListener("partial:before-apply", (e) => e.preventDefault(), {
      once: true,
    });
    await expect(
      s.partial.submit(document.querySelector("form")!),
    ).resolves.toMatchObject({ status: "ok", applied: false });
  });

  it("resolves a network failure as the error it fired", async () => {
    const made = makeSurface();
    made.partial._configure({
      document,
      fetch: async () => {
        throw new TypeError("offline");
      },
    });
    const outcome = await made.partial.submit(document.querySelector("form")!);
    expect(outcome).toMatchObject({ status: "error", applied: false });
    const error = made.dispatched.find((d) => d.event === "partial:error")!.detail;
    expect(outcome.error).toBe(error);
  });

  it("posts an action with its fields, the page origin and the zone", async () => {
    const s = answering(ENVELOPE_OK);
    const file = new Blob(["x"]);
    await expect(
      s.partial.submit({
        action: "/_next/form/move/",
        data: { card: 3, done: false, note: "n", file },
        zone: "board",
      }),
    ).resolves.toMatchObject({ status: "ok" });
    expect(s.calls[0]!.url).toBe(`${location.origin}/_next/form/move/`);
    expect(s.calls[0]!.init.method).toBe("POST");
    expect(new Headers(s.calls[0]!.init.headers).get("X-Next-Zone")).toBe("board");
    const fields = s.fields(0);
    expect(fields.slice(0, 3)).toEqual([
      ["card", "3"],
      ["done", "false"],
      ["note", "n"],
    ]);
    expect(fields[3]![1]).toBeInstanceOf(Blob);
    const { pathname, search } = document.location;
    expect(fields[4]).toEqual(["_next_form_origin", pathname + search]);
  });

  it("keeps the origin and every value of a FormData it is given", async () => {
    const s = answering(ENVELOPE_OK, ENVELOPE_OK);
    const data = new FormData();
    data.append("tag", "a");
    data.append("tag", "b");
    data.append("_next_form_origin", "/board/1/");
    await s.partial.submit({ action: "/_next/form/tag/", data });
    await s.partial.submit({ action: "/_next/form/tag/" });
    expect(s.fields(0)).toEqual([
      ["tag", "a"],
      ["tag", "b"],
      ["_next_form_origin", "/board/1/"],
    ]);
    expect(s.fields(1).map(([name]) => name)).toEqual(["_next_form_origin"]);
  });

  it("locks a form without an action uid on its url", async () => {
    document.body.innerHTML =
      '<form action="/plain/"><input name="a" value="1"></form>';
    const s = answering();
    const form = document.querySelector("form")!;
    void s.partial.submit(form);
    void s.partial.submit(form);
    await flush();
    expect(s.calls).toHaveLength(1);
    expect(s.dispatched[1]!.detail).toMatchObject({
      intent: { uid: `/plain/` },
    });
  });

  it("queues submits behind the busy form, each one sent in turn", async () => {
    const s = answering();
    const form = document.querySelector<HTMLFormElement>("form")!;
    const input = form.querySelector("input")!;
    const first = s.partial.submit(form);
    input.value = "second";
    const second = s.partial.submit(form);
    input.value = "third";
    const third = s.partial.submit(form);
    s.replies.shift()!(patchesResponse());
    await expect(first).resolves.toMatchObject({ status: "ok" });
    await flush();
    expect(s.fields(1)).toEqual([["title", "second"]]);
    s.replies.shift()!(patchesResponse());
    await expect(second).resolves.toMatchObject({ status: "ok" });
    await flush();
    expect(s.fields(2)).toEqual([["title", "third"]]);
    s.replies.shift()!(patchesResponse());
    await expect(third).resolves.toMatchObject({ status: "ok" });
  });

  it("sends every keyless action submit in order, none dropped", async () => {
    const s = answering();
    const create = (title: string) =>
      s.partial.submit({
        action: "/_next/form/create/",
        data: { title },
        navigate: false,
      });
    const outcomes = [create("A"), create("B"), create("C")];
    for (let n = 0; n < 3; n += 1) {
      await flush();
      s.replies.shift()!(patchesResponse());
      await expect(outcomes[n]).resolves.toMatchObject({ status: "ok" });
    }
    expect([0, 1, 2].map((n) => s.fields(n)[0])).toEqual([
      ["title", "A"],
      ["title", "B"],
      ["title", "C"],
    ]);
  });

  it("settles a reply whose mount throws behind a new stylesheet and frees the lock", async () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const made = makeSurface();
    const links: ((ok: boolean) => void)[] = [];
    let sent = 0;
    made.partial._configure({
      document,
      navigate: () => undefined,
      loadLink: (_url, _nonce, done) => links.push(done),
      fetch: async () => {
        sent += 1;
        return patchesResponse(
          JSON.stringify({
            version: "v1",
            assets: [{ kind: "css", url: `/sheet-${sent}.css`, load: "link" }],
            ops: [
              { op: "inner", target: { zone: "z" }, html: '<p class="boom">n</p>' },
            ],
          }),
        );
      },
    });
    made.partial.onMount(".boom", () => {
      throw new Error("user mount");
    });
    const move = () => made.partial.submit({ action: "/_next/form/a/", key: "k" });
    const first = move();
    await flush();
    expect(() => links.shift()!(true)).toThrow("user mount");
    await expect(first).resolves.toMatchObject({ status: "ok", applied: false });
    const second = move();
    await flush();
    expect(sent).toBe(2);
    expect(() => links.shift()!(true)).toThrow("user mount");
    await expect(second).resolves.toMatchObject({ status: "ok", applied: false });
  });

  it("resolves an action whose data cannot be read as an error", async () => {
    const s = answering(ENVELOPE_OK);
    const broken = {
      toString(): string {
        throw new Error("unreadable");
      },
    } as unknown as string;
    const outcome = await s.partial.submit({
      action: "/_next/form/x/",
      data: { a: broken },
    });
    expect(outcome).toMatchObject({ status: "error", applied: false });
    expect(outcome.error).toMatchObject({
      kind: "network",
      error: { message: "unreadable" },
    });
    expect(s.calls).toEqual([]);
  });

  describe("the forms of one action", () => {
    const row = (key: string): string =>
      `<form id="${key || "bare"}" action="/_next/form/done/" data-next-action="done" ` +
      `${key && `data-next-key="${key}"`}><button>Done</button></form>`;
    const press = (id: string): boolean =>
      document
        .getElementById(id)!
        .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    const events = (s: ReturnType<typeof answering>, name: string): unknown[] =>
      s.dispatched.filter((d) => d.event === name).map((d) => d.detail);

    it("post side by side when their keys differ", async () => {
      document.body.innerHTML = row("r1") + row("r2");
      const s = answering();
      press("r1");
      press("r2");
      await flush();
      expect(s.calls).toHaveLength(2);
      expect(events(s, "partial:submit-start")).toHaveLength(2);
      expect(events(s, "partial:submit-end")).toEqual([]);
      for (const reply of s.replies.splice(0)) reply(patchesResponse());
      await vi.waitFor(() =>
        expect(events(s, "partial:submit-end")).toMatchObject([
          { status: "ok" },
          { status: "ok" },
        ]),
      );
    });

    it.each([
      ["the form itself", "r1", 0],
      ["its twin under the same key", "r1", 1],
      ["a twin that carries no key either", "", 1],
    ])("send one request for a second press on %s", async (_name, key, twin) => {
      document.body.innerHTML = row(key) + row(key);
      const s = answering();
      const forms = [...document.querySelectorAll("form")];
      const submit = (form: Element | undefined): boolean =>
        form!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      submit(forms[0]);
      submit(forms[twin]);
      await flush();
      expect(s.calls).toHaveLength(1);
      expect(events(s, "partial:submit-start")).toHaveLength(1);
      expect(forms.map((form) => form.hasAttribute("data-next-pending"))).toEqual([
        true,
        false,
      ]);
      s.replies.shift()!(patchesResponse());
      await vi.waitFor(() => expect(events(s, "partial:submit-end")).toHaveLength(1));
      submit(forms[twin]);
      await flush();
      expect(s.calls).toHaveLength(2);
    });
  });

  it("locks an action on its key, so other keys never wait or drop", async () => {
    const s = answering();
    const move = (key: string) => s.partial.submit({ action: "/_next/form/m/", key });
    const first = move("card-1");
    const second = move("card-2");
    await flush();
    expect(s.calls).toHaveLength(2);
    const queued = move("card-1");
    const latest = move("card-1");
    await expect(queued).resolves.toEqual({ status: "dropped", applied: false });
    const sent = s.dispatched.filter((d) => d.event === "partial:before-request");
    expect(sent.map((d) => d.detail.intent)).toMatchObject([
      { uid: "/_next/form/m/" },
      { uid: "/_next/form/m/" },
    ]);
    s.replies.shift()!(patchesResponse());
    s.replies.shift()!(patchesResponse());
    await expect(first).resolves.toMatchObject({ status: "ok" });
    await expect(second).resolves.toMatchObject({ status: "ok" });
    await flush();
    expect(s.calls).toHaveLength(3);
    s.replies.shift()!(patchesResponse());
    await expect(latest).resolves.toMatchObject({ status: "ok" });
  });

  it("resolves a redirect with its location instead of navigating when asked", async () => {
    const made = makeSurface();
    const navigate = vi.fn();
    made.partial._configure({
      document,
      navigate,
      fetch: async () => {
        const response = new Response("<p>", {
          headers: { "content-type": "text/html" },
        });
        Object.defineProperties(response, {
          redirected: { value: true },
          url: { value: `${location.origin}/board/?created=9` },
        });
        return response;
      },
    });
    const create = (navigate = true) =>
      made.partial.submit({ action: "/_next/form/c/", navigate });
    await expect(create(false)).resolves.toEqual({
      status: "ok",
      applied: false,
      leaving: false,
      location: `${location.origin}/board/?created=9`,
    });
    expect(navigate).not.toHaveBeenCalled();
    await expect(create()).resolves.toEqual({
      status: "ok",
      applied: false,
      leaving: true,
      location: `${location.origin}/board/?created=9`,
    });
    expect(navigate).toHaveBeenCalledWith(`${location.origin}/board/?created=9`);
  });

  it("times a stalled submit out on the $timeout of the payload", async () => {
    vi.useFakeTimers();
    try {
      const made = makeSurface({ $timeout: 1000 });
      made.partial._configure({
        document,
        navigate: () => undefined,
        fetch: () => new Promise<Response>(() => undefined),
      });
      const outcome = made.partial.submit(document.querySelector("form")!);
      await vi.advanceTimersByTimeAsync(1000);
      await expect(outcome).resolves.toMatchObject({
        status: "error",
        error: { kind: "timeout" },
      });
      expect(made.dispatched.map((d) => d.event)).toContain("partial:error");
    } finally {
      vi.useRealTimers();
    }
  });

  it("drops a superseded envelope whose stylesheet finishes late", async () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const made = makeSurface();
    const links: ((ok: boolean) => void)[] = [];
    let sent = 0;
    made.partial._configure({
      document,
      navigate: () => undefined,
      loadLink: (_url, _nonce, done) => links.push(done),
      fetch: async () => {
        sent += 1;
        return patchesResponse(
          JSON.stringify({
            version: "v1",
            assets: [{ kind: "css", url: `/sheet-${sent}.css`, load: "link" }],
            ops: [
              {
                op: "inner",
                target: { zone: "z" },
                html: `<p>${sent === 1 ? "old" : "new"}</p>`,
              },
            ],
          }),
        );
      },
    });

    const first = made.partial.fetch({ url: "/page/", zone: "z" });
    await flush();
    expect(links).toHaveLength(1);
    const second = made.partial.fetch({ url: "/page/", zone: "z" });
    await flush();
    expect(links).toHaveLength(2);

    links[1]!(true);
    await expect(second).resolves.toMatchObject({ status: "ok", applied: true });
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");

    links[0]!(true);
    await expect(first).resolves.toEqual({ status: "dropped", applied: false });
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");
  });

  it("retries the deferred token through the production wire adapter", async () => {
    vi.useFakeTimers();
    try {
      const made = makeSurface({ $timeout: 1000 });
      let tokenCalls = 0;
      let mutationCalls = 0;
      made.partial._configure({
        document,
        navigate: () => undefined,
        fetch: (url, init) => {
          if (url.endsWith("/_next/csrf/")) {
            tokenCalls += 1;
            if (tokenCalls === 1) {
              return new Promise<Response>((_resolve, reject) => {
                init.signal?.addEventListener("abort", () => {
                  reject(new DOMException("aborted", "AbortError"));
                });
              });
            }
            return Promise.resolve(
              new Response(JSON.stringify({ header: "X-CSRFToken", token: "minted" }), {
                headers: { "content-type": "application/json" },
              }),
            );
          }
          mutationCalls += 1;
          return Promise.resolve(patchesResponse());
        },
      });
      made.partial.setCsrf({ header: "X-CSRFToken", url: "/_next/csrf/" });

      const first = made.partial.fetch({
        url: "/_next/form/u1/",
        method: "POST",
        uid: "u1",
      });
      await vi.advanceTimersByTimeAsync(1000);
      await expect(first).resolves.toMatchObject({
        status: "error",
        error: { kind: "csrf" },
      });

      await expect(
        made.partial.fetch({
          url: "/_next/form/u1/",
          method: "POST",
          uid: "u1",
        }),
      ).resolves.toMatchObject({ status: "ok" });
      expect(tokenCalls).toBe(2);
      expect(mutationCalls).toBe(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("still drops a declarative double submit while the form is busy", async () => {
    const s = answering();
    const form = document.querySelector("form")!;
    const event = (): Event => new Event("submit", { bubbles: true, cancelable: true });
    form.dispatchEvent(event());
    form.dispatchEvent(event());
    const queued = s.partial.submit(form);
    await flush();
    expect(s.calls).toHaveLength(1);
    s.replies.shift()!(patchesResponse());
    await flush();
    expect(s.calls).toHaveLength(2);
    s.replies.shift()!(patchesResponse());
    await expect(queued).resolves.toMatchObject({ status: "ok" });
  });
});

describe("the reason a submission failed", () => {
  type Answer = () => Promise<Response>;

  const FORM =
    '<form action="/_next/form/u/" data-next-action="u">' +
    '<input name="title" value="x"><button>Save</button></form>';
  const MARKS = [
    "data-next-state",
    "data-next-error",
    "data-next-busy",
    "data-next-pending",
    "aria-busy",
  ];
  const CLEAN = [null, null, null, null, null];

  const reply =
    (body: string, status: number, type: string): Answer =>
    () =>
      Promise.resolve(
        new Response(body, { status, headers: { "content-type": type } }),
      );
  const page = (status: number): Answer =>
    reply("<h1>broken</h1>", status, "text/html");
  const patches = (envelope: object = {}, status = 200): Answer =>
    reply(
      JSON.stringify({ version: "v1", ops: [], ...envelope }),
      status,
      "application/vnd.next.patches+json",
    );
  const offline: Answer = () => Promise.reject(new TypeError("offline"));

  function sending(html: string, ...answers: Answer[]) {
    document.body.innerHTML = html;
    const made = makeSurface();
    const navigate = vi.fn();
    made.partial._configure({
      document,
      navigate,
      fetch: () => answers.shift()!(),
    });
    const fired = (name: string) =>
      made.dispatched.filter((d) => d.event === name).map((d) => d.detail);
    const press = async (
      form: Element = document.querySelector("form")!,
      submitter?: Element | null,
    ) => {
      const count = fired("partial:submit-end").length + 1;
      form.dispatchEvent(
        new SubmitEvent("submit", {
          bubbles: true,
          cancelable: true,
          submitter: (submitter ?? null) as HTMLElement | null,
        }),
      );
      await vi.waitFor(() => expect(fired("partial:submit-end")).toHaveLength(count));
      return fired("partial:submit-end").at(-1)!;
    };
    return { ...made, navigate, fired, press };
  }

  const marks = (el: Element = document.querySelector("form")!) =>
    MARKS.map((name) => el.getAttribute(name));

  it.each<[string, Answer, object, string]>([
    ["a crash", page(500), { kind: "http", status: 500 }, "error"],
    ["a refusal", page(403), { kind: "http", status: 403 }, "error"],
    ["patches of a 409", patches({}, 409), { kind: "http", status: 409 }, "error"],
    ["patches of a 422", patches({}, 422), { kind: "http", status: 422 }, "error"],
    ["patches nothing can read", patches({ version: 1 }), { kind: "parse" }, "error"],
    ["a lost connection", offline, { kind: "network" }, "network"],
  ])(
    "is in the event and on the form after %s, until a send succeeds",
    async (_name, answer, error, mark) => {
      const s = sending(FORM, answer, patches());
      const form = document.querySelector("form")!;
      const failed = await s.press();
      expect(failed).toMatchObject({ form, submitter: null, status: "error", error });
      expect(marks()).toEqual(["error", mark, null, null, null]);
      const sent = await s.press();
      expect(sent).toMatchObject({ form, status: "ok", applied: true });
      expect(sent.error).toBeUndefined();
      expect(marks()).toEqual(CLEAN);
    },
  );

  it("is a deadline of its own on the form", async () => {
    vi.useFakeTimers();
    try {
      document.body.innerHTML = FORM;
      const made = makeSurface({ $timeout: 1000 });
      made.partial._configure({ document, fetch: () => new Promise(() => undefined) });
      const sent = made.partial.submit(document.querySelector("form")!);
      await vi.advanceTimersByTimeAsync(1000);
      const outcome = await sent;
      expect(made.dispatched.at(-1)).toEqual({
        event: "partial:submit-end",
        detail: { form: document.querySelector("form"), submitter: null, ...outcome },
      });
      expect(marks()).toEqual(["error", "timeout", null, null, null]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("is absent from a form sent and answered without one", async () => {
    const s = sending(FORM, patches());
    await s.press();
    expect(marks()).toEqual(CLEAN);
  });

  it("tells an op that failed inside an ok answer by applied alone", async () => {
    const s = sending(FORM, patches({ ops: [{ op: "nonsense" }] }));
    expect(await s.press()).toMatchObject({ status: "ok", applied: false });
    expect(marks()).toEqual(CLEAN);
  });

  it("leaves an invalid form to its own errors and applies what a 422 brings", async () => {
    const errors = { title: ["Too short."] };
    const invalid = {
      ops: [{ op: "inner", target: { zone: "z" }, html: "new" }],
      form: { uid: "u", valid: false, errors },
    };
    const s = sending(
      `<p data-next-zone="z">old</p>${FORM}`,
      offline,
      patches(invalid, 422),
    );
    await s.press();
    expect(s.fired("partial:error")).toHaveLength(1);
    expect(await s.press()).toMatchObject({
      status: "invalid",
      applied: true,
      errors,
      error: { kind: "http", status: 422 },
    });
    expect(document.querySelector("p")!.textContent).toBe("new");
    expect(s.fired("partial:error")).toHaveLength(1);
    expect(marks()).toEqual(CLEAN);
  });

  it("lands on the form the answer of the failure redrew", async () => {
    const redrawn = FORM.replace("Save", "Again");
    const s = sending(
      `<div data-next-zone="z">${FORM}</div>`,
      patches(
        {
          ops: [
            {
              op: "morph",
              target: { zone: "z" },
              html: `<div data-next-zone="z">${redrawn}</div>`,
            },
          ],
        },
        409,
      ),
    );
    await s.press();
    expect(document.querySelector("button")!.textContent).toBe("Again");
    expect(marks()).toEqual(["error", "error", null, null, null]);
  });

  it("goes with a later patch that redraws the form", async () => {
    const zone = `<div data-next-zone="z">${FORM}</div>`;
    const s = sending(zone, offline);
    const form = document.querySelector("form")!;
    await s.press();
    expect(marks()).toEqual(["error", "network", null, null, null]);
    s.partial.apply({
      version: "v1",
      ops: [{ op: "morph", target: { zone: "z" }, html: zone }],
    });
    expect(document.querySelector("form")).toBe(form);
    expect(marks()).toEqual(CLEAN);
  });

  it("names the sent form when a patch replaced it, marking no other", async () => {
    let answer: (r: Response) => void = () => undefined;
    const s = sending(
      `<div data-next-zone="z">${FORM}</div>`,
      () => new Promise((resolve) => (answer = resolve)),
    );
    const form = document.querySelector("form")!;
    const ended = s.press();
    s.partial.apply({
      version: "v1",
      ops: [{ op: "inner", target: { zone: "z" }, html: FORM }],
    });
    answer(await page(500)());
    expect((await ended).form).toBe(form);
    expect(form.isConnected).toBe(false);
    expect(form.getAttribute("data-next-error")).toBe("error");
    expect(marks()).toEqual(CLEAN);
  });

  it("marks the form of a button that stands outside it", async () => {
    const s = sending(
      FORM.replace("<form", '<form id="f"') + '<button id="out" form="f">Go</button>',
      page(500),
    );
    const out = document.querySelector("#out")!;
    expect(await s.press(undefined, out)).toMatchObject({ submitter: out });
    expect(marks()).toEqual(["error", "error", null, null, null]);
    expect(marks(out)).toEqual(CLEAN);
  });

  it("stays on the form it belongs to, a twin in a layer apart", async () => {
    const s = sending(
      `${FORM}<dialog data-next-dialog="layer:1">${FORM}</dialog>`,
      page(500),
    );
    const [under, over] = document.querySelectorAll("form");
    await s.press(over);
    expect(marks(over)).toEqual(["error", "error", null, null, null]);
    expect(marks(under)).toEqual(CLEAN);
  });

  it("marks a form and the zone it targets, each cleared by the next success", async () => {
    const s = sending(
      `<div data-next-zone="z">${FORM.replace("<form", '<form data-next-target="z"')}</div>`,
      offline,
      patches(),
    );
    const zone = document.querySelector("div")!;
    await s.press();
    expect(marks().slice(0, 2)).toEqual(["error", "network"]);
    expect(marks(zone).slice(0, 2)).toEqual(["error", "network"]);
    await s.press();
    expect(marks()).toEqual(CLEAN);
    expect(zone.hasAttribute("data-next-error")).toBe(false);
  });

  it("goes with an answer that is a whole page", async () => {
    const s = sending(FORM, offline, () => {
      const response = new Response("<p>", {
        headers: { "content-type": "text/html" },
      });
      Object.defineProperties(response, {
        redirected: { value: true },
        url: { value: `${location.origin}/done/` },
      });
      return Promise.resolve(response);
    });
    await s.press();
    expect(await s.press()).toMatchObject({
      status: "ok",
      applied: false,
      location: `${location.origin}/done/`,
    });
    expect(marks()).toEqual(CLEAN);
    expect(s.navigate).toHaveBeenCalledWith(`${location.origin}/done/`);
  });
});

describe("Next.partial integration", () => {
  beforeEach(async () => {
    await import("./next");
  });

  afterEach(() => {
    (
      globalThis as unknown as { Next: { partial: PartialSurface } }
    ).Next.partial._reset();
  });

  it("exposes the partial surface on the global Next", async () => {
    const win = globalThis as unknown as {
      Next: { partial: PartialSurface };
    };
    expect(typeof win.Next.partial.apply).toBe("function");
    expect(typeof win.Next.partial.fetch).toBe("function");
    expect(typeof win.Next.partial.defineOp).toBe("function");
    expect(typeof win.Next.partial._reset).toBe("function");
  });
});

describe("createPartial over an open WebSocket", () => {
  const MASKED = [
    "fw062o3AibVzOUYtJtC0uP0MIDbY3wEs5fxT6MItQLn5l3tNjTQBXB3Rs6p5X4VE",
    "QcrsoFV0mQwlcQhSwkUZBjSeSzOdaxTwGVYfs3ATUqYRJZMc6K8A45VjC22k45aI",
  ] as const;
  const OTHER = "eoRDP3uSdzGc7HxAfeekm21kauG5wYsEsI9i2xEzzqDRvSXf3rLt6xvz6W853mSy";
  const FORM =
    '<div data-next-stream="/stream/"></div><div data-next-zone="z">old</div>' +
    '<form action="/_next/form/u/" data-next-action="u" data-next-transport="any">' +
    '<input name="t" value="x"></form>';
  const REPLY = JSON.stringify({
    version: "v1",
    ops: [{ op: "inner", target: { zone: "z" }, html: "new" }],
  });

  function submit(): void {
    document
      .querySelector("form")!
      .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  }

  function connected(transports: string[], visibility = manualVisibility()) {
    const sent: string[] = [];
    const deliver: ((body: unknown) => void)[] = [];
    const opens: (() => void)[] = [];
    const closes: number[] = [];
    const websocket: WebSocketAdapter = {
      open(_url, onOpen, onMessage) {
        const index = opens.length;
        opens.push(() => onOpen((body) => sent.push(body)));
        deliver.push(onMessage);
        return { close: () => void closes.push(index) };
      },
    };
    const fetch = vi.fn(async (url: string) =>
      url.endsWith("/stream/")
        ? Response.json({
            protocol: 2,
            transport: "ws",
            ticket: "t",
            url: "/_next/ws/",
          })
        : patchesResponse(REPLY),
    );
    const partial = createPartial({
      ...chunkModules,
      context: () => ({ $realtime: { transports } }),
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    partial._configure({
      document,
      fetch,
      websocket,
      visibility,
    });
    document.body.innerHTML = FORM;
    partial.stream.scan(document);
    const message = (frame: Record<string, unknown>, socket = 0): void =>
      deliver[socket]!(JSON.stringify(frame));
    const last = (): Record<string, unknown> =>
      JSON.parse(sent[sent.length - 1]!) as Record<string, unknown>;
    return { partial, fetch, opens, message, last, sent, closes };
  }

  it("delivers a tunneled submit a hidden tab sent before it hid", async () => {
    const visibility = manualVisibility();
    const c = connected(["ws", "sse"], visibility);
    await flush();
    c.opens[0]!();
    c.message({ type: "hello", protocol: 2, topics: {}, tunnel: {} });
    const outcome = c.partial.submit(document.querySelector("form")!);
    await flush();
    const id = c.last().id;
    visibility.setHidden(true);
    expect(c.closes).toEqual([]);
    c.message({
      type: "http",
      id,
      status: 200,
      headers: { "content-type": "application/vnd.next.patches+json" },
      body: REPLY,
    });
    await expect(outcome).resolves.toMatchObject({ status: "ok", applied: true });
    expect(c.closes).toEqual([0]);
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");
    c.partial._reset();
  });

  it("opens one socket on the first show of a tab loaded in the background", async () => {
    const visibility = manualVisibility();
    visibility.setHidden(true);
    const c = connected(["ws", "sse"], visibility);
    await flush();
    expect(c.opens).toHaveLength(0);
    visibility.setHidden(false);
    visibility.setHidden(false);
    await flush();
    expect(c.opens).toHaveLength(1);
    expect(c.closes).toEqual([]);
    c.partial._reset();
  });

  it("sends upstream events once the socket has said hello", async () => {
    const c = connected(["ws", "sse"]);
    await expect(c.partial.stream.send("room", "typing", {})).resolves.toBe(false);
    await flush();
    c.opens[0]!();
    c.message({ type: "hello", protocol: 2, topics: { room: { epoch: "e", seq: 0 } } });
    const sent = c.partial.stream.send("room", "typing", { user: 1 });
    expect(c.last()).toMatchObject({ type: "up", topic: "room", name: "typing" });
    c.message({ type: "ack", id: c.last().id, ok: true });
    await expect(sent).resolves.toBe(true);
    c.partial._reset();
  });

  it("sends an event without waiting for an ack when asked to", async () => {
    const c = connected(["ws", "sse"]);
    await flush();
    c.opens[0]!();
    c.message({ type: "hello", protocol: 2, topics: { room: { epoch: "e", seq: 0 } } });
    await expect(
      c.partial.stream.send("room", "typing", { user: 1 }, { ack: false }),
    ).resolves.toBe(true);
    expect(c.last()).toEqual({
      type: "up",
      topic: "room",
      name: "typing",
      data: { user: 1 },
    });
    const acked = c.partial.stream.send("room", "typing", null, { ack: true });
    expect(c.last().id).toEqual(expect.any(String));
    c.message({ type: "ack", id: c.last().id, ok: true });
    await expect(acked).resolves.toBe(true);
    c.partial._reset();
  });

  it("reconnects the socket when a reply or the page rotates the CSRF token", async () => {
    const c = connected(["ws", "sse"]);
    const negotiations = (): number =>
      c.fetch.mock.calls.filter(([url]) => url.endsWith("/stream/")).length;
    await flush();
    c.opens[0]!();
    c.message({
      type: "hello",
      protocol: 2,
      topics: { room: { epoch: "e", seq: 0 } },
      tunnel: {},
    });
    submit();
    await flush();
    c.message({
      type: "http",
      id: c.last().id,
      status: 200,
      headers: { "content-type": "application/vnd.next.patches+json" },
      body: JSON.stringify({
        version: "v1",
        ops: [],
        csrf: { header: "X-CSRFToken", token: MASKED[0] },
      }),
    });
    await flush();
    await flush();
    expect(negotiations()).toBe(2);
    c.opens[1]!();
    c.message({ type: "hello", protocol: 2, topics: {} }, 1);
    c.partial.setCsrf({ header: "X-CSRFToken", token: MASKED[1] });
    await flush();
    expect(negotiations()).toBe(2);
    c.partial.setCsrf({ header: "X-CSRFToken", token: OTHER });
    await flush();
    expect(negotiations()).toBe(3);
    c.opens[2]!();
    c.message({ type: "hello", protocol: 2, topics: {} }, 2);
    c.partial.setCsrf({ header: "X-CSRFToken", url: "/csrf/" });
    c.partial.setCsrf(undefined);
    await flush();
    expect(negotiations()).toBe(3);
    c.partial._reset();
  });

  it("keeps the socket when a reply re-masks the token the page started with", async () => {
    const c = connected(["ws", "sse"]);
    c.partial.setCsrf({ header: "X-CSRFToken", token: MASKED[0] });
    await flush();
    c.opens[0]!();
    c.message({ type: "hello", protocol: 2, topics: {}, tunnel: {} });
    c.partial.setCsrf({ header: "X-CSRFToken", token: MASKED[1] });
    await flush();
    expect(c.fetch.mock.calls.filter(([url]) => url.endsWith("/stream/"))).toHaveLength(
      1,
    );
    c.partial._reset();
  });

  it("resolves a submit through the socket tunnel and an undelivered one", async () => {
    const c = connected(["ws", "sse"]);
    await flush();
    c.opens[0]!();
    c.message({ type: "hello", protocol: 2, topics: {}, tunnel: {} });
    const form = document.querySelector("form")!;
    const tunneled = c.partial.submit(form);
    await flush();
    expect(c.last()).toMatchObject({ type: "http", method: "POST", body: "t=x" });
    c.message({
      type: "http",
      id: c.last().id,
      status: 200,
      headers: { "content-type": "application/vnd.next.patches+json" },
      body: REPLY,
    });
    await expect(tunneled).resolves.toMatchObject({ status: "ok", applied: true });
    const refused = c.partial.submit({
      action: "/_next/form/u/",
      data: { t: "y" },
      transport: "any",
    });
    await flush();
    expect(c.last()).toMatchObject({ type: "http", method: "POST" });
    c.message({ type: "http", id: c.last().id, status: 0, error: "limit" });
    await expect(refused).resolves.toMatchObject({
      status: "error",
      applied: false,
      error: { kind: "undelivered", reason: "limit" },
    });
    expect(c.fetch).toHaveBeenCalledOnce();
    c.partial._reset();
  });

  it("resolves a tunneled redirect with its location when asked", async () => {
    const c = connected(["ws", "sse"]);
    await flush();
    c.opens[0]!();
    c.message({ type: "hello", protocol: 2, topics: {}, tunnel: {} });
    const created = c.partial.submit({
      action: "/_next/form/c/",
      transport: "any",
      navigate: false,
    });
    await flush();
    c.message({
      type: "http",
      id: c.last().id,
      status: 302,
      headers: { location: "/board/?created=9" },
    });
    await expect(created).resolves.toEqual({
      status: "ok",
      applied: false,
      leaving: false,
      location: `${location.origin}/board/?created=9`,
    });
    expect(c.fetch).toHaveBeenCalledOnce();
    c.partial._reset();
  });

  it("names the socket connection in the metadata of a topic event", async () => {
    const c = connected(["ws", "sse"]);
    const seen: (string | undefined)[] = [];
    c.partial.stream.on("room", "moved", (_detail, meta) => {
      seen.push(meta.connection, c.partial.stream.meta()?.connection);
    });
    await flush();
    c.opens[0]!();
    c.message({
      type: "hello",
      protocol: 2,
      topics: { room: { epoch: "e", seq: 0 } },
      connection: "c-7",
    });
    c.message({
      type: "patches",
      data: {
        version: "v1",
        topic: "room",
        seq: 1,
        epoch: "e",
        ops: [{ op: "event", name: "moved" }],
      },
    });
    expect(seen).toEqual(["c-7", "c-7"]);
    expect(c.partial.stream.meta()).toBeUndefined();
    c.partial._reset();
  });

  it("applies a form reply from the socket as the fetched reply", async () => {
    const c = connected(["ws", "sse"]);
    await flush();
    c.opens[0]!();
    c.message({
      type: "hello",
      protocol: 2,
      topics: { room: { epoch: "e", seq: 0 } },
      tunnel: {},
    });
    submit();
    await flush();
    expect(c.last()).toMatchObject({ type: "http", method: "POST", body: "t=x" });
    c.message({
      type: "http",
      id: c.last().id,
      status: 200,
      headers: { "content-type": "application/vnd.next.patches+json" },
      body: REPLY,
    });
    await flush();
    const tunneled = document.querySelector('[data-next-zone="z"]')!.textContent;
    expect(c.fetch).toHaveBeenCalledOnce();
    c.partial._reset();

    const plain = connected(["sse"]);
    submit();
    await flush();
    expect(plain.fetch.mock.calls.map(([url]) => url)).toEqual([
      resolved("/stream/"),
      resolved("/_next/form/u/"),
    ]);
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe(tunneled);
    expect(tunneled).toBe("new");
    await expect(plain.partial.stream.send("room", "typing", {})).resolves.toBe(false);
    plain.partial._reset();
  });
});

describe("createPartial after a mutation that got no reply", () => {
  const zoneGets = (fetch: { mock: { calls: unknown[][] } }): number =>
    fetch.mock.calls.filter(([, init]) =>
      new Headers((init as RequestInit).headers).has("X-Next-Zone"),
    ).length;

  const echo = (id: string | null, seq: number) => ({
    version: "v1",
    topic: "room",
    epoch: "e",
    seq,
    request_id: id,
    ops: [{ op: "refresh", zone: "z" }],
  });

  it("refreshes zones on the echo of a tunneled mutation a hidden tab's socket cut off", async () => {
    const sent: string[][] = [];
    const deliver: ((body: unknown) => void)[] = [];
    const opens: (() => void)[] = [];
    const drops: ((code: number) => void)[] = [];
    const websocket: WebSocketAdapter = {
      open(_url, onOpen, onMessage, onClose) {
        const mine: string[] = [];
        sent.push(mine);
        opens.push(() => onOpen((body) => mine.push(body)));
        deliver.push(onMessage);
        drops.push(onClose);
        return { close: () => undefined };
      },
    };
    const fetch = vi.fn(async (url: string) =>
      url.endsWith("/stream/")
        ? Response.json({
            protocol: 2,
            transport: "ws",
            ticket: "t",
            url: "/_next/ws/",
          })
        : patchesResponse(ENVELOPE_OK),
    );
    const visibility = manualVisibility();
    const partial = createPartial({
      ...chunkModules,
      context: () => ({ $realtime: { transports: ["ws", "sse"] } }),
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    partial._configure({
      document,
      fetch,
      websocket,
      visibility,
    });
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="z">old</div>';
    partial.stream.scan(document);
    await flush();
    opens[0]!();
    const hello = (seq: number): string =>
      JSON.stringify({
        type: "hello",
        protocol: 2,
        topics: { room: { epoch: "e", seq } },
        tunnel: {},
      });
    deliver[0]!(hello(0));
    const outcome = partial.submit({
      action: "/_next/form/u/",
      data: { t: "x" },
      transport: "any",
    });
    await flush();
    const frame = JSON.parse(sent[0]!.at(-1)!) as { headers: Record<string, string> };
    const id = frame.headers["x-next-request-id"]!;
    visibility.setHidden(true);
    drops[0]!(1006);
    await expect(outcome).resolves.toMatchObject({
      status: "error",
      error: { kind: "undelivered", reason: "closed" },
    });
    visibility.setHidden(false);
    await flush();
    opens[1]!();
    deliver[1]!(JSON.stringify({ type: "patches", data: echo(id, 1) }));
    deliver[1]!(hello(1));
    await flush();
    expect(zoneGets(fetch)).toBe(1);
    partial._reset();
  });

  it("refreshes zones on the echo of an HTTP mutation that failed on the network", async () => {
    const fetch = vi.fn(async (_url: string, init: RequestInit) => {
      if (init.method === "POST") throw new TypeError("network down");
      return patchesResponse(ENVELOPE_OK);
    });
    const source = playedTransport();
    const partial = createPartial({
      ...chunkModules,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    partial._configure({ document, fetch, transports: [source.adapter] });
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="z">old</div>';
    partial.stream.scan(document);
    const outcome = await partial.submit({
      action: "/_next/form/u/",
      data: { t: "x" },
    });
    expect(outcome).toMatchObject({ status: "error", error: { kind: "network" } });
    const id = new Headers(fetch.mock.calls[0]![1].headers).get("X-Next-Request-Id");
    expect(id).toEqual(expect.any(String));
    source.opened[0]!.message(JSON.stringify(echo(id, 1)));
    await flush();
    expect(zoneGets(fetch)).toBe(1);
    partial._reset();
  });

  it("forgets an id sent before the bridge was built", async () => {
    const stream = unloaded<SseFactory>("stream");
    const fetch = vi.fn(async (_url: string, init: RequestInit) => {
      if (init.method === "POST") throw new TypeError("network down");
      return patchesResponse(ENVELOPE_OK);
    });
    const source = playedTransport();
    const partial = createPartial({
      ...chunkModules,
      stream,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    partial._configure({ document, fetch, transports: [source.adapter] });
    document.head.innerHTML = "";
    document.body.innerHTML =
      '<div data-next-stream="/stream/"></div><div data-next-zone="z">old</div>';
    partial.stream.scan(document);
    await partial.submit({ action: "/_next/form/u/", data: { t: "x" } });
    const id = new Headers(fetch.mock.calls[0]![1].headers).get("X-Next-Request-Id");
    stream.land(createSse);
    source.opened[0]!.message(JSON.stringify(echo(id, 1)));
    await flush();
    expect(zoneGets(fetch)).toBe(1);
    partial._reset();
  });

  it("fetches the ws and stream chunks together on a WebSocket page", () => {
    const ws = unloaded<WsTransportFactory>("ws");
    const stream = unloaded<SseFactory>("stream");
    const lazy = createPartial({
      ...chunkModules,
      context: () => ({ $realtime: { transports: ["ws", "sse"] } }),
      ws,
      stream,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    lazy._configure({ document, transports: [playedTransport().adapter] });
    document.head.innerHTML = "";
    document.body.innerHTML = '<div data-next-stream="/stream/"></div>';
    lazy.stream.scan(document);
    expect(ws.tags()).toBe(1);
    expect(stream.tags()).toBe(1);
    lazy._reset();
  });
});

describe("createPartial zone batches", () => {
  const inner = (...pairs: [string, string][]): Response =>
    patchesResponse(
      JSON.stringify({
        version: "v1",
        ops: pairs.map(([zone, html]) => ({ op: "inner", target: { zone }, html })),
      }),
    );

  it("keeps a newer GET's answer for a zone a late batch also carries", async () => {
    document.body.innerHTML =
      '<div data-next-zone="a">a0</div><div data-next-zone="b">b0</div>';
    const { partial, dispatched } = makeSurface();
    const replies: ((r: Response) => void)[] = [];
    partial._configure({
      document,
      navigate: () => undefined,
      fetch: () => new Promise<Response>((resolve) => replies.push(resolve)),
    });
    const text = (name: string): string | null =>
      document.querySelector(`[data-next-zone="${name}"]`)!.textContent;
    const batch = partial.fetch({ url: "/p/", zone: "a,b" });
    const single = partial.fetch({ url: "/p/", zone: "a" });
    replies[1]!(inner(["a", "a2"]));
    await single;
    replies[0]!(inner(["a", "a1"], ["b", "b1"]));
    await expect(batch).resolves.toMatchObject({ status: "ok", applied: true });
    expect(text("a")).toBe("a2");
    expect(text("b")).toBe("b1");
    expect(document.querySelectorAll("[data-next-busy]")).toHaveLength(0);
    const settled = dispatched.filter((d) => d.event === "partial:settled");
    expect(settled.map((d) => d.detail)).toEqual([
      { zones: ["a"], boundaries: [], status: "ok" },
      { zones: ["b"], boundaries: [], status: "ok" },
    ]);
  });
});

describe("createPartial polling a zone its reply re-times", () => {
  // A zone reply whose wrapper carries the given poll interval, or none.
  const reply = (poll?: string): Response =>
    patchesResponse(
      JSON.stringify({
        version: "v1",
        ops: [
          {
            op: "morph",
            target: { zone: "t" },
            html:
              poll === undefined
                ? '<div data-next-zone="t">new</div>'
                : `<div data-next-zone="t" data-next-poll="${poll}">new</div>`,
          },
        ],
        assets: [],
        form: null,
      }),
    );

  // A zero $timeout arms no request deadline, so the clock holds only poll timers.
  function polled(html: string, answer: () => Response) {
    document.body.innerHTML = html;
    const { partial, dispatched } = makeSurface({ $timeout: 0 });
    const clock = manualPollClock();
    const calls: string[] = [];
    partial._configure({
      document,
      clock,
      navigate: () => undefined,
      fetch: async (url) => {
        calls.push(url);
        return answer();
      },
    });
    partial.ready();
    const settled = (count: number): Promise<void> =>
      vi.waitFor(() =>
        expect(dispatched.filter((d) => d.event === "partial:settled")).toHaveLength(
          count,
        ),
      );
    return { partial, clock, calls, settled };
  }

  it("stops polling once a tick's reply drops the poll attribute", async () => {
    const { clock, calls, settled } = polled(
      '<div data-next-zone="t" data-next-poll="5000">old</div>',
      () => reply(),
    );
    clock.tick();
    await settled(1);
    expect(document.querySelector("[data-next-poll]")).toBeNull();
    clock.tick();
    expect(calls).toHaveLength(1);
    expect(clock.pending()).toBe(0);
  });

  it("starts polling once a fetched reply adds the poll attribute", async () => {
    const { partial, clock, calls, settled } = polled(
      '<div data-next-zone="t">old</div>',
      () => reply("5000"),
    );
    expect(clock.pending()).toBe(0);
    await partial.fetch({ url: "/p/", zone: "t" });
    expect(clock.intervals).toEqual([5000]);
    clock.tick();
    await settled(2);
    expect(calls).toHaveLength(2);
  });

  it("re-times polling at once when a fetched reply changes the interval", async () => {
    const { partial, clock, calls, settled } = polled(
      '<div data-next-zone="t" data-next-poll="5000">old</div>',
      () => reply("9000"),
    );
    await partial.fetch({ url: "/p/", zone: "t" });
    expect(clock.pending()).toBe(1);
    expect(clock.intervals).toEqual([5000, 9000]);
    clock.tick();
    await settled(2);
    expect(calls).toHaveLength(2);
  });
});

describe("Next.partial.fetch with an element", () => {
  it("resolves as dropped without the defer chunk, sending nothing", async () => {
    const fetch = vi.fn(() => Promise.resolve(patchesResponse()));
    const partial = createPartial({
      ...chunkModules,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    partial._configure({ fetch });
    await expect(partial.fetch(document.createElement("div"))).resolves.toEqual({
      status: "dropped",
      applied: false,
    });
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("the router seams of the surface", () => {
  afterEach(() => {
    window.history.replaceState(null, "", "/");
    document.body.innerHTML = "";
  });

  it("asks the router for the last answer of a pop while one is set", () => {
    const { partial } = makeSurface();
    const reload = vi.fn();
    partial._configure({ reload });
    window.history.replaceState(null, "", "/x/");
    window.dispatchEvent(new PopStateEvent("popstate"));
    const then = vi.fn();
    const answer = vi.fn((): [string, () => void] => ["/x/", then]);
    kernelOf(partial).serve("pop", answer);
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(answer).toHaveBeenCalledTimes(1);
    expect(then).toHaveBeenCalledTimes(1);
    expect(reload).not.toHaveBeenCalled();
  });

  it("resolves a slot through the router while one is set", () => {
    const { partial } = makeSurface();
    document.body.innerHTML = "<!--a--><p>old</p><!--b-->";
    const morph = { op: "morph", target: { slot: "L1" }, html: "<p>new</p>" };
    partial.apply({ version: "", ops: [morph] });
    expect(document.body.innerHTML).toBe("<!--a--><p>old</p><!--b-->");
    const [start, , end] = [...document.body.childNodes];
    kernelOf(partial).serve("slot", (target) =>
      target.slot === "L1" ? [document.body, start!, end!] : undefined,
    );
    partial.apply({ version: "", ops: [morph] });
    expect(document.body.innerHTML).toBe("<!--a--><p>new</p><!--b-->");
  });

  it("sends a pagination link itself until a pager serves, then through the pager", async () => {
    const { partial } = makeSurface();
    const fetch = vi.fn(() => Promise.resolve(patchesResponse()));
    partial._configure({ fetch });
    document.body.innerHTML =
      '<a href="/list/?page=2" data-next-merge="append" data-next-target="list">x</a>';
    const link = document.querySelector("a")!;
    link.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    const page = vi.fn<Handlers["page"]>(async () => ({ status: "ok", applied: true }));
    kernelOf(partial).serve("page", page);
    link.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    const request = {
      url: resolved("/list/?page=2"),
      zone: "list",
      headers: { "X-Next-Merge": "append" },
      turn: "zone",
      from: link,
    };
    expect(page).toHaveBeenCalledWith(link, request, expect.any(Function));
    expect(fetch).toHaveBeenCalledTimes(1);
    await page.mock.calls[0]![2]();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("guards the leave of a chunk and the fallback of the wire as one", async () => {
    const session = memorySession();
    window.history.replaceState(null, "", "/x/");
    const reload = vi.fn();
    const first = makeSurface().partial;
    first._configure({ session, reload });
    expect(kernelOf(first).once(location.href)).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
    const navigate = vi.fn();
    const looped = vi.fn();
    const reloaded = makeSurface();
    reloaded.partial._configure({
      session,
      navigate,
      reload,
      fetch: () => Promise.resolve(new Response("", { status: 409 })),
    });
    const outcome = await reloaded.partial.fetch({ url: "/x/", zone: "z" });
    expect(outcome.status).toBe("error");
    expect(navigate).not.toHaveBeenCalled();
    kernelOf(reloaded.partial).once(location.href, undefined, looped);
    expect(looped).toHaveBeenCalledTimes(1);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("tells once of the release its polls meet, on the page an old server answered", async () => {
    const session = memorySession();
    const polled = '<div data-next-zone="feed" data-next-poll="5000">rows</div>';
    const refused = async (): Promise<LivePage> => {
      const page = feedPage({ session }, { context: () => ({ $version: "v1" }) });
      page.show(polled);
      for (let polls = 1; polls < 4; polls += 1) {
        while (page.sent.length < polls) await page.clock.advance(1000);
        await page.last().reply(409, "", { "X-Next-Version": "v2" });
      }
      closePage(page);
      return page;
    };
    const first = await refused();
    expect(first.loads.at(0)).toBe("reload");
    const second = await refused();
    expect(second.loads).toEqual([]);
    expect(second.details("partial:error")).toMatchObject([{ kind: "asset" }]);
  });

  it("lets a stream move the page as often as it likes, after the actions open", () => {
    const loads: string[] = [];
    const later = vi.spyOn(performance, "now");
    const { partial } = makeSurface();
    partial._configure({
      session: memorySession(),
      navigate: (url) => loads.push(url),
    });
    const act = kernelOf(partial).act();
    const visit = (href: string): unknown =>
      partial.apply({ version: "", ops: [{ op: "visit", href }] });
    visit("/screen/");
    expect(loads).toEqual([]);
    act.end();
    for (const href of ["/screen/", "/screen/", "/next/"]) {
      later.mockReturnValue(performance.now() + REQUEST_TIMEOUT_MS);
      visit(href);
    }
    const screen = `${location.origin}/screen/`;
    expect(loads).toEqual([screen, screen, screen, `${location.origin}/next/`]);
  });

  it("submits in the background without a turn of its own", async () => {
    const { partial } = makeSurface();
    partial._configure({ fetch: () => Promise.resolve(patchesResponse()) });
    const mutation = vi.fn(() => () => undefined);
    kernelOf(partial).serve("mutation", mutation);
    const action = "/_next/form/save/";
    await partial.submit({ action, background: true });
    await partial.submit({ action });
    expect(mutation.mock.calls).toEqual([
      [undefined],
      [expect.objectContaining({ leads: expect.any(Function) })],
    ]);
  });

  it("amends the address for a chunk without announcing a page view", () => {
    const { partial } = makeSurface();
    const navigated = vi.fn();
    document.addEventListener("next:navigated", navigated, { once: true });
    kernelOf(partial).amend(resolved("/x/?page=2"), "replace");
    document.removeEventListener("next:navigated", navigated);
    expect(location.pathname + location.search).toBe("/x/?page=2");
    expect(navigated).not.toHaveBeenCalled();
  });
});

describe("the kernel the chunks install against", () => {
  function lazyLayers() {
    const navigated: string[] = [];
    const surface = createPartial({
      ...chunkModules,
      layers: unloaded("layers"),
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    surface._configure({ navigate: (url) => void navigated.push(url) });
    return { surface, navigated, kernel: kernelOf(surface) };
  }

  it("rejects the scripts chunk without a facade to fetch it", async () => {
    const { kernel } = lazyLayers();
    await expect(kernel.scripts()).rejects.toThrow("no scripts");
    await expect(kernel.load("intent")).resolves.toBeUndefined();
    expect(kernel.module("intent")).toBeUndefined();
  });

  it("aborts the request in flight on a queue", async () => {
    const { surface, kernel } = lazyLayers();
    const signals: AbortSignal[] = [];
    surface._configure({
      fetch: (_url, init) => {
        signals.push(init.signal!);
        return new Promise<Response>(() => undefined);
      },
    });
    void surface.fetch({ url: "/", zone: "z", queue: "q" });
    await vi.waitFor(() => expect(signals).toHaveLength(1));
    kernel.abort("q");
    expect(signals[0]!.aborted).toBe(true);
  });

  it("watches an element into view through the triggers", () => {
    const { surface, kernel } = lazyLayers();
    surface._configure({
      observer: { observe: (_el, onView) => (onView(true), () => undefined) },
    });
    document.body.innerHTML = '<div id="w"></div>';
    const send = vi.fn();
    kernel.watch(document.getElementById("w")!, send);
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("visits a layer link in full once its chunk fails to load", async () => {
    const { surface, navigated } = lazyLayers();
    const opened = surface.layers.open(null, "/m/", "m");
    document.head
      .querySelector('script[src$="next.layers.min.js"]')!
      .dispatchEvent(new Event("error"));
    await opened;
    expect(navigated).toEqual([`${location.origin}/m/`]);
  });

  it("answers a popstate before the layers chunk loads", () => {
    const { surface } = lazyLayers();
    const answer = vi.fn(() => undefined);
    kernelOf(surface).serve("pop", answer);
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(answer).toHaveBeenCalledTimes(1);
  });

  it("runs a ready listener at once on a mounted page and on every ready after", () => {
    const { surface, kernel } = lazyLayers();
    const listener = vi.fn();
    kernel.onReady(listener);
    expect(listener).not.toHaveBeenCalled();
    surface.ready();
    expect(listener).toHaveBeenCalledTimes(1);
    kernel.onReady(listener);
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("keeps the handler served first and runs the hooks in their order", () => {
    const { surface, kernel } = lazyLayers();
    const first = vi.fn(() => undefined);
    kernel.serve("pop", first);
    kernel.serve("pop", vi.fn());
    expect(kernel.served("pop")).toBe(first);
    const order: string[] = [];
    kernel.hook("applied", 5, () => void order.push("late"));
    kernel.hook("applied", 1, () => void order.push("early"));
    kernel.hook("applied", 5, () => void order.push("later"));
    surface.apply({ version: "", ops: [] });
    expect(order).toEqual(["early", "late", "later"]);
  });
});

describe("a request and the page it was sent from", () => {
  const URL_ACTION = "/_next/form/u/";

  let sent: HeldRequest[];
  let partial: PartialSurface;
  let clock: ReturnType<typeof manualPollClock>;

  const byId = (id: string): HTMLElement => document.getElementById(id)!;
  const zone = (name: string, body = "old", attrs = ""): string =>
    `<div data-next-zone="${name}" ${attrs}>${body}</div>`;
  const form = (id: string, body = "", attrs = ""): string =>
    `<form id="${id}" data-next-action="u" action="${URL_ACTION}" ${attrs}>${body}</form>`;
  const texts = (name: string): string[] =>
    [...document.querySelectorAll(`[data-next-zone="${name}"]`)].map(
      (el) => `${el.closest("dialog") ? "layer" : "page"}: ${el.textContent}`,
    );
  const errors = (): string[] =>
    [...document.querySelectorAll("i")].map(
      (el) => `${el.closest("form")!.id}: ${el.textContent}`,
    );
  const submit = (el: Element): boolean =>
    el.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  const blur = (id: string): boolean =>
    byId(id).querySelector("input")!.dispatchEvent(new FocusEvent("blur"));
  const change = (selector: string): boolean =>
    document
      .querySelector(selector)!
      .dispatchEvent(new Event("change", { bubbles: true }));
  const refused = (id: string, text: string, attrs = "") => ({
    op: "morph",
    target: { form: "u" },
    html: form(id, `${FIELD}<i>${text}</i>`, attrs),
  });
  const filled = (name: string, html: string) => ({
    op: "inner",
    target: { zone: name },
    html,
  });
  const titled = (title: string) => ({ op: "meta", title });
  const close = { op: "layer.close", result: 1 };
  const FIELD = '<input name="t" value="v">';
  const VALIDATED = 'data-next-validate="blur"';

  beforeEach(() => {
    window.history.replaceState(null, "", "/feed/");
    document.title = "Feed";
    document.body.innerHTML = "";
    sent = [];
    clock = manualPollClock();
    partial = makeSurface({ $timeout: 0 }).partial;
    partial._configure({
      document,
      clock,
      visibility: manualVisibility(),
      navigate: () => undefined,
      dialog: markingDialog,
      fetch: heldFetch(sent),
    });
    partial.ready();
  });

  afterEach(() => {
    dropLayers(partial);
    window.history.replaceState(null, "", "/");
    document.body.innerHTML = "";
  });

  // A layer whose body is html, on an address of its own or bare without one.
  async function open(href: string | undefined, html: string): Promise<void> {
    const opened = partial.layers.open(null, href, "body");
    const ops = [{ op: "inner", target: { zone: "body" }, html }];
    await flush();
    if (href === undefined) partial.apply({ version: "v1", ops });
    else await sent.at(-1)!.answer(...ops);
    await opened;
    sent.length = 0;
  }

  const refresh = (name: string): unknown =>
    partial.apply({ version: "v1", ops: [{ op: "refresh", zone: name }] });

  describe("in a list of one repeated form", () => {
    const row = (key: string, attrs = ""): string =>
      form(`r${key}`, FIELD, `data-next-key="${key}" ${attrs}`);
    const rows = (...keys: string[]): void => {
      document.body.innerHTML = keys.map((key) => row(key, VALIDATED)).join("");
    };
    const required = (key: string, text = "required") =>
      refused(`r${key}`, text, `data-next-key="${key}" ${VALIDATED}`);

    it("puts the error of a validation into the row it was sent from", async () => {
      rows("1", "2", "3");
      const elements = [...document.querySelectorAll("form")];
      blur("r3");
      await sent[0]!.answer(required("3"));
      expect(elements.map((el) => el.id)).toEqual(["r1", "r2", "r3"]);
      expect(elements.map((el) => el.querySelector("i")?.textContent)).toEqual([
        undefined,
        undefined,
        "required",
      ]);
    });

    it("validates two rows side by side, a second blur of one replacing its first", async () => {
      rows("1", "2");
      for (const id of ["r1", "r2", "r2"]) blur(id);
      await flush();
      expect(sent.map(({ signal }) => signal.aborted)).toEqual([false, true, false]);
      await sent[2]!.answer(required("2", "second"));
      await sent[1]!.answer(required("2", "stale"));
      await sent[0]!.answer(required("1", "first"));
      expect(errors()).toEqual(["r1: first", "r2: second"]);
    });

    it("hands the refusal of a row removed meanwhile to no other row", async () => {
      rows("1", "2", "3");
      submit(byId("r3"));
      await flush();
      byId("r3").remove();
      await sent[0]!.answer(required("3"));
      expect(errors()).toEqual([]);
      expect([...document.querySelectorAll("form")].map((el) => el.id)).toEqual([
        "r1",
        "r2",
      ]);
    });

    it("hands the refusal of a removed form without a key to the first one left", async () => {
      document.body.innerHTML = form("a") + form("b") + form("c");
      submit(byId("c"));
      await flush();
      byId("c").remove();
      await sent[0]!.answer(refused("a", "required"));
      expect(errors()).toEqual(["a: required"]);
      expect(byId("b").childElementCount).toBe(0);
    });
  });

  describe("of a form that names its record", () => {
    const of = (record: string, attrs = ""): string =>
      form(`r${record}`, FIELD, `data-next-record="${record}" ${attrs}`);
    const required = (record: string) =>
      refused(`r${record}`, "required", `data-next-record="${record}"`);
    const SENDS: [string, (id: string) => void][] = [
      ["submit", (id) => void submit(byId(id))],
      ["validation", blur],
    ];

    it.each(SENDS)("reaches that record among others of a %s", async (_name, send) => {
      document.body.innerHTML = form("new", FIELD) + of("a") + of("b", VALIDATED);
      send("rb");
      await flush();
      await sent[0]!.answer(required("b"));
      expect(errors()).toEqual(["rb: required"]);
      expect(byId("new").querySelector("i")).toBeNull();
    });

    it.each(SENDS)(
      "leaves another record alone that took its place after a %s",
      async (_name, send) => {
        document.body.innerHTML = of("a", VALIDATED);
        send("ra");
        await flush();
        document.body.innerHTML = of("b");
        const input = byId("rb").querySelector("input")!;
        input.value = "typed for b";
        await sent[0]!.answer(required("a"));
        expect(byId("rb").querySelector("input")).toBe(input);
        expect(input.value).toBe("typed for b");
        expect(errors()).toEqual([]);
      },
    );

    it.each([
      ["a create form alone", of("a"), form("f", FIELD)],
      ["the form of a record alone", form("f", FIELD), of("a")],
      [
        "the form of a record without a key",
        form("k", FIELD, 'data-next-key="k" data-next-record="a"'),
        of("b"),
      ],
    ])("leaves %s that took the place of the other", async (_name, first, then) => {
      document.body.innerHTML = first;
      submit(document.querySelector("form")!);
      await flush();
      document.body.innerHTML = then;
      const input = document.querySelector("input")!;
      input.value = "typed later";
      await sent[0]!.answer({ op: "morph", target: { form: "u" }, html: first });
      expect(document.querySelector("input")).toBe(input);
      expect(input.value).toBe("typed later");
    });

    it("reaches the create form past the form of a record", async () => {
      document.body.innerHTML = of("a") + form("f", FIELD);
      submit(byId("f"));
      await flush();
      await sent[0]!.answer(refused("f", "required"));
      expect(errors()).toEqual(["f: required"]);
    });

    // The ways an answer brings all the forms around the one it is for.
    const AROUND: [string, (html: string) => object][] = [
      [
        "its page",
        (html) => ({ op: "morph", target: { form: "u" }, html, extract: true }),
      ],
      [
        "its zone",
        (html) => ({ op: "morph", target: { zone: "z" }, html: zone("z", html) }),
      ],
    ];
    const NEW = form("f", FIELD);
    // A form with a key, for a place that shows a record or none.
    const slot = (key: string, record = "", body = FIELD): string =>
      form(
        key,
        body,
        `data-next-key="${key}" ${record && `data-next-record="${record}"`}`,
      );

    describe.each(AROUND)("answered by %s", (_name, op) => {
      // The forms after the one of an id was sent and answered.
      const answered = async (html: string, id: string, by = html) => {
        document.body.innerHTML = zone("z", html);
        submit(byId(id));
        await flush();
        await sent[0]!.answer(op(by));
        return [...document.querySelectorAll("form")].map((el) => el.id);
      };

      it.each([
        ["a create form after the form of a record", of("a") + NEW, "f", ["ra", "f"]],
        ["a create form before the form of a record", NEW + of("a"), "f", ["f", "ra"]],
        ["the form of the second record", of("a") + of("b"), "rb", ["ra", "rb"]],
      ])("keeps %s", async (_case, html, id, wanted) => {
        expect(await answered(html, id)).toEqual(wanted);
      });

      it.each([
        ["emptied beside an empty one", ["a", ""], ["", ""]],
        ["emptied beside a filled one", ["a", "b"], ["", "b"]],
        ["filled beside an empty one", ["", ""], ["a", ""]],
        ["given the record of the other", ["a", "b"], ["b", "a"]],
        ["kept", ["a", "b"], ["a", "b"]],
      ])("shows a place with a key as the server does, %s", async (_case, was, now) => {
        const input = '<input name="t" value="of the server">';
        const [mon, tue] = was;
        document.body.innerHTML = zone("z", slot("mon", mon) + slot("tue", tue));
        submit(byId("mon"));
        await flush();
        await sent[0]!.answer(op(slot("mon", now[0], input) + slot("tue", now[1])));
        const form = byId("mon");
        expect(form.getAttribute("data-next-record") ?? "").toBe(now[0]);
        expect(form.querySelector("input")!.value).toBe("of the server");
        expect(document.querySelectorAll("form")).toHaveLength(2);
      });

      it("keeps nothing typed for the record a place with a key gave away", async () => {
        document.body.innerHTML = zone("z", slot("mon", "a"));
        submit(byId("mon"));
        await flush();
        const input = byId("mon").querySelector("input")!;
        input.value = "typed for a";
        input.dispatchEvent(new Event("input", { bubbles: true }));
        await sent[0]!.answer(op(slot("mon", "b")));
        expect(byId("mon").querySelector("input")!.value).toBe("v");
      });

      it.each([
        ["alone", NEW, of("b"), ["rb"]],
        ["after another", of("a") + NEW, of("a") + of("b"), ["ra", "rb"]],
        ["before another", NEW + of("a"), of("b") + of("a"), ["ra", "rb"]],
        ["listed past another", NEW + of("a"), of("a") + of("b"), ["ra", "rb"]],
        ["listed with a key", NEW, slot("rb", "b"), ["rb"]],
      ])("becomes the form of the record it made, %s", async (_, html, by, wanted) => {
        const ids = await answered(html, "f", by);
        expect(ids.sort()).toEqual(wanted);
        submit(byId("rb"));
        await flush();
        expect(sent).toHaveLength(2);
      });

      it.each([
        ["a record", of("a")],
        ["a key", slot("one")],
      ])("shows its errors in a create form beside one with %s", async (_, html) => {
        await answered(html + NEW, "f", html + refused("f", "required").html);
        expect(errors()).toEqual(["f: required"]);
      });

      it("becomes the form of the next record", async () => {
        expect(await answered(of("a"), "ra", of("b"))).toEqual(["rb"]);
      });
    });

    it.each([
      ["no new form", of("a")],
      ["two new ones", of("a") + of("b") + of("c")],
    ])("keeps its text where its page brings %s in its place", async (_name, html) => {
      document.body.innerHTML = of("a") + NEW;
      submit(byId("f"));
      await flush();
      const input = byId("f").querySelector("input")!;
      input.value = "typed later";
      await sent[0]!.answer({
        op: "morph",
        target: { form: "u" },
        html,
        extract: true,
      });
      expect(byId("f").querySelector("input")).toBe(input);
      expect(input.value).toBe("typed later");
      expect(document.querySelectorAll("form")).toHaveLength(2);
    });

    it("becomes the form of the record it made, answered by itself", async () => {
      document.body.innerHTML = NEW;
      submit(byId("f"));
      await flush();
      await sent[0]!.answer({ op: "morph", target: { form: "u" }, html: of("a") });
      expect(document.querySelector("form")!.id).toBe("ra");
      submit(byId("ra"));
      await flush();
      await sent[1]!.answer(required("a"));
      expect(errors()).toEqual(["ra: required"]);
    });

    it("finds the form of another action whatever record that one names", async () => {
      const other = '<form id="v" data-next-action="v" data-next-record="b"></form>';
      document.body.innerHTML = of("a") + other;
      submit(byId("ra"));
      await flush();
      await sent[0]!.answer({ op: "inner", target: { form: "v" }, html: "<i>new</i>" });
      expect(errors()).toEqual(["v: new"]);
    });
  });

  it("shows the newer validation of a replaced form, the older one landing late", async () => {
    document.body.innerHTML = form("f", FIELD, VALIDATED);
    blur("f");
    await flush();
    const op = {
      op: "replace",
      target: { form: "u" },
      html: form("f", FIELD, VALIDATED),
    };
    partial.apply({ version: "v1", ops: [op] });
    blur("f");
    await flush();
    await sent[1]!.answer(refused("f", "newer", VALIDATED));
    await sent[0]!.answer(refused("f", "older", VALIDATED));
    expect(errors()).toEqual(["f: newer"]);
  });

  describe("with one form on the page and in a layer", () => {
    beforeEach(async () => {
      document.body.innerHTML = form("page", FIELD);
      await open("/feed/?item=1", form("layer", FIELD));
    });

    it("sends each of them once and answers each in its place", async () => {
      for (const id of ["page", "page", "layer", "layer"]) submit(byId(id));
      await flush();
      expect(sent.map(({ headers }) => headers.get("X-Next-Origin"))).toEqual([
        null,
        "/feed/",
      ]);
      await sent[0]!.answer(refused("page", "of the page"));
      await sent[1]!.answer(refused("layer", "of the layer"));
      expect(errors()).toEqual(["page: of the page", "layer: of the layer"]);
    });

    it("reaches the form of the other page only by closing the layer", async () => {
      byId("layer").insertAdjacentHTML("afterend", "<b></b>");
      const from = document.querySelector("b")!;
      byId("layer").remove();
      const first = partial.submit({ action: URL_ACTION, from });
      await flush();
      await sent[0]!.answer(refused("page", "lost"));
      await first;
      expect(errors()).toEqual([]);
      const second = partial.submit({ action: URL_ACTION, from });
      await flush();
      await sent[1]!.answer(refused("page", "under it"), close);
      await second;
      expect(errors()).toEqual(["page: under it"]);
    });
  });

  it("takes no key from the element a script names, so two rows go in turn", async () => {
    document.body.innerHTML = '<li data-next-key="1"></li><li data-next-key="2"></li>';
    for (const from of document.querySelectorAll("li"))
      void partial.submit({ action: URL_ACTION, from });
    await flush();
    expect(sent).toHaveLength(1);
    await sent[0]!.answer();
    expect(sent).toHaveLength(2);
  });

  it.each([
    ["the page at its url", "/feed/", undefined, ["page: new", "layer: old"]],
    ["the page of its element", "/feed/?q=x", "body", ["page: new", "layer: old"]],
    ["the layer of its element", "/feed/?q=x", "dialog b", ["page: old", "layer: new"]],
    [
      "the top layer without either",
      "/feed/?q=x",
      undefined,
      ["page: old", "layer: new"],
    ],
  ])("a fetch of a script fills %s", async (_name, url, from, wanted) => {
    document.body.innerHTML = zone("list");
    await open("/item/1/", `${zone("list")}<b></b>`);
    const reply = partial.fetch({
      url,
      zone: "list",
      from: from === undefined ? undefined : document.querySelector(from)!,
    });
    await flush();
    await sent[0]!.answer({ op: "inner", target: { zone: "list" }, html: "new" });
    await reply;
    expect(texts("list")).toEqual(wanted);
  });

  it("fills what is left of a batch once another path took one zone of it", async () => {
    document.body.innerHTML = zone("a") + zone("b");
    void partial.fetch({ url: "/x/", zone: "a,b" });
    void partial.fetch({ url: "/y/", zone: "a" });
    await flush();
    await sent[1]!.answer(filled("a", "y"));
    await sent[0]!.answer(filled("a", "x"), filled("b", "x"));
    expect([...texts("a"), ...texts("b")]).toEqual(["page: y", "page: x"]);
  });

  it("changes no zone of the page after waiting for the lock of a closed layer", async () => {
    document.body.innerHTML = zone("record");
    await open("/item/1/", `${zone("record")}<b></b>`);
    const from = document.querySelector("b")!;
    const submits = [1, 2].map(() =>
      partial.submit({ action: URL_ACTION, zone: "record", from }),
    );
    await flush();
    partial.layers.close({ dismiss: true });
    await sent[0]!.answer();
    expect(sent).toHaveLength(2);
    expect(document.querySelector("[data-next-busy]")).toBeNull();
    await sent[1]!.answer(filled("record", "new"));
    await Promise.all(submits);
    expect(texts("record")).toEqual(["page: old"]);
  });

  it.each([
    [
      "the page once the layer on top closed",
      () => open("/item/1/", zone("list")),
      () => partial.layers.close({ dismiss: true }),
      ["page: new"],
    ],
    [
      "a layer opened meanwhile",
      () => undefined,
      () => open("/item/1/", zone("list")),
      ["page: old", "layer: new"],
    ],
  ])(
    "a submit of no page that waited for its lock fills %s",
    async (_name, before, meanwhile, expected) => {
      document.body.innerHTML = zone("list");
      await before();
      const submits = [1, 2].map(() =>
        partial.submit({ action: URL_ACTION, zone: "list" }),
      );
      await flush();
      const first = sent[0]!;
      sent.length = 0;
      await meanwhile();
      sent.length = 0;
      await first.answer();
      await flush();
      expect(sent).toHaveLength(1);
      await sent[0]!.answer(filled("list", "new"));
      await Promise.all(submits);
      expect(texts("list")).toEqual(expected);
    },
  );

  it("a submit of the page that waited for its lock fills no layer opened meanwhile", async () => {
    document.body.innerHTML = `${zone("cart")}<b></b>`;
    const from = document.querySelector("b")!;
    const submits = [1, 2].map(() =>
      partial.submit({ action: URL_ACTION, zone: "cart", from }),
    );
    await flush();
    void partial.layers.open(null, undefined, "cart");
    await sent[0]!.answer();
    await sent[1]!.answer(filled("cart", "new"));
    await Promise.all(submits);
    expect(texts("cart")).toEqual(["page: new", "layer: "]);
  });

  it("fills the zone a layer found on the page, a layer with its twin opened since", async () => {
    document.body.innerHTML = zone("list");
    await open("/item/1/", '<b id="from"></b>');
    void partial.submit({ action: URL_ACTION, zone: "list", from: byId("from") });
    await flush();
    const [first] = sent.splice(0);
    await open("/item/2/", zone("list"));
    await first!.answer(filled("list", "new"));
    expect(texts("list")).toEqual(["page: new", "layer: old"]);
  });

  describe("beside a layer a script opened over a zone of the page", () => {
    const FULL = ["page: old", "layer: new"];
    const PAGE = ["page: new", "layer: "];
    const submitFrom = (from?: Element | null): void =>
      void partial.submit({
        action: URL_ACTION,
        zone: "cart",
        ...(from ? { from } : {}),
      });

    beforeEach(() => {
      document.body.innerHTML = zone("cart", "old", 'data-next-poll="5000"');
      partial.mount([...document.body.children]);
      void partial.layers.open(null, undefined, "cart");
    });

    it.each([
      ["the page", "an element of the page", () => submitFrom(document.body), PAGE],
      ["the page", "its poll", () => clock.tick(), PAGE],
      [
        "the layer",
        "an element of the layer",
        () => submitFrom(document.querySelector("dialog")),
        FULL,
      ],
      ["the layer", "a script that names no element", () => submitFrom(), FULL],
    ])("fills %s with the answer to %s", async (_where, _who, ask, expected) => {
      ask();
      await flush();
      await sent[0]!.answer(filled("cart", "new"));
      expect(texts("cart")).toEqual(expected);
    });
  });

  describe("under a layer its answer opens bare", () => {
    const shell = (name: string) => ({ op: "layer.open", zone: name });
    const apply = (...ops: unknown[]): void =>
      void partial.apply({ version: "v1", ops }, { page: document.body });

    it("fills a zone inside that layer", () => {
      document.body.innerHTML = zone("rows");
      apply(shell("cart"), filled("cart", zone("rows")), filled("rows", "new"));
      expect(texts("rows")).toEqual(["page: old", "layer: new"]);
    });

    it("fills the container of the layer for a zone, not its twin inside another", () => {
      document.body.innerHTML = zone("a");
      apply(shell("a"), shell("b"), filled("b", zone("a")), filled("a", "full"));
      expect(texts("a")).toEqual(["page: old", "layer: full", "layer: old"]);
    });

    it("fills a zone several of them hold in the one opened last", () => {
      const rows = (name: string) => [shell(name), filled(name, zone("rows"))];
      apply(...rows("a"), ...rows("b"), ...rows("a"), filled("rows", "new"));
      expect(texts("rows")).toEqual(["layer: old", "layer: old", "layer: new"]);
    });

    it("answers the form of the page and not its twin inside that layer", () => {
      document.body.innerHTML = form("page");
      const answer = { op: "inner", target: { form: "u" }, html: "new" };
      apply(shell("cart"), filled("cart", form("modal")), answer);
      expect(byId("page").textContent).toBe("new");
      expect(byId("modal").textContent).toBe("");
    });

    it("fills the page again once the envelope has closed that layer", () => {
      document.body.innerHTML = zone("cart");
      const close = { op: "layer.close", dismiss: true };
      const ops = [
        shell("cart"),
        filled("cart", "full"),
        close,
        filled("cart", "after"),
      ];
      partial.apply({ version: "v1", ops });
      expect(texts("cart")).toEqual(["page: after"]);
    });

    it("takes nothing from the layer of the visitor when it stayed shut", async () => {
      document.body.innerHTML = zone("rows");
      await open("/item/1/", zone("cart") + zone("rows"));
      partial.apply(
        {
          version: "v1",
          ops: [shell("cart"), filled("cart", "x"), filled("rows", "new")],
        },
        { leads: () => false, page: document.body },
      );
      expect(texts("cart")).toEqual(["layer: old"]);
      expect(texts("rows")).toEqual(["page: new", "layer: old"]);
    });
  });

  it("changes no zone of the page for a submit sent after its layer closed", async () => {
    document.body.innerHTML = zone("record");
    await open("/item/1/", `${zone("record")}<b></b>`);
    const from = document.querySelector("b")!;
    partial.layers.close({ dismiss: true });
    const reply = partial.submit({ action: URL_ACTION, zone: "record", from });
    await flush();
    expect(document.querySelector("[data-next-busy]")).toBeNull();
    await sent[0]!.answer(filled("record", "new"));
    await reply;
    expect(texts("record")).toEqual(["page: old"]);
  });

  it("fills a zone only the page has for a submit sent after its layer closed", async () => {
    document.body.innerHTML = zone("list");
    await open("/item/1/", `${zone("record")}<b></b>`);
    const from = document.querySelector("b")!;
    partial.layers.close({ dismiss: true });
    const reply = partial.submit({ action: URL_ACTION, zone: "list", from });
    await flush();
    await sent[0]!.answer(filled("list", "new"));
    await reply;
    expect(texts("list")).toEqual(["page: new"]);
  });

  it("fills each of the bare layers one envelope opens and no zone of the page", () => {
    document.body.innerHTML = zone("a") + zone("b");
    const bare = (name: string) => ({ op: "layer.open", zone: name });
    const ops = [bare("a"), bare("b"), filled("a", "one"), filled("b", "two")];
    partial.apply({ version: "v1", ops }, { page: document.body });
    expect([...texts("a"), ...texts("b")]).toEqual([
      "page: old",
      "layer: one",
      "page: old",
      "layer: two",
    ]);
  });

  it("changes no zone of the page for a bare layer a later action kept shut", () => {
    document.body.innerHTML = zone("cart");
    const ops = [{ op: "layer.open", zone: "cart" }, filled("cart", "full")];
    partial.apply({ version: "v1", ops }, { leads: () => false });
    expect(partial.layers.size()).toBe(0);
    expect(texts("cart")).toEqual(["page: old"]);
  });

  it("fills a zone of the page a patch replaced, a layer closed meanwhile", async () => {
    document.body.innerHTML = zone("list");
    await open("/item/1/", "");
    void partial.fetch({ url: "/feed/?q=x", zone: "list", from: document.body });
    await flush();
    const op = { op: "replace", target: { zone: "list" }, html: zone("list", "live") };
    partial.apply({ version: "v1", ops: [op] });
    partial.layers.close({ dismiss: true });
    expect(sent[0]!.signal.aborted).toBe(false);
    await sent[0]!.answer(filled("list", "found"));
    expect(texts("list")).toEqual(["page: found"]);
  });

  it("fills the zone of the page and not its twin a script opened bare meanwhile", async () => {
    document.body.innerHTML = zone("cart");
    void partial.fetch({ url: "/feed/", zone: "cart" });
    await flush();
    void partial.layers.open(null, undefined, "cart");
    await sent[0]!.answer(filled("cart", "summary"));
    expect(texts("cart")).toEqual(["page: summary", "layer: "]);
  });

  describe("brings a title", () => {
    const filter = (action: string): string =>
      `<form action="${action}" data-next-target="rows" data-next-trigger="change">` +
      '<input name="q" value="x"></form>';

    it.each([
      ["by the element of a script", '<b id="from"></b>'],
      ["by a form", form("from")],
    ])("to the page under a bare layer it closes, sent %s", async (_name, html) => {
      await open(undefined, html);
      const from = byId("from");
      if (from instanceof HTMLFormElement) submit(from);
      else void partial.submit({ action: URL_ACTION, from });
      await flush();
      await sent[0]!.answer(close, titled("Feed (2)"));
      expect(partial.layers.size()).toBe(0);
      expect(document.title).toBe("Feed (2)");
    });

    it("to the page under a bare layer dismissed while it ran", async () => {
      await open(undefined, form("cart"));
      submit(byId("cart"));
      await flush();
      partial.layers.close({ dismiss: true });
      await sent[0]!.answer(titled("Feed (2)"));
      expect(document.title).toBe("Feed (2)");
    });

    it("to the layer under a bare one it closes", async () => {
      await open("/item/1/", "");
      await open(undefined, form("cart"));
      submit(byId("cart"));
      await flush();
      await sent[0]!.answer(close, titled("Item (2)"));
      expect(partial.layers.size()).toBe(1);
      expect(document.title).toBe("Item (2)");
      partial.layers.close({ dismiss: true });
      expect(document.title).toBe("Feed");
    });

    it("to nobody once the layer on its own address closed", async () => {
      await open("/item/1/", form("item"));
      submit(byId("item"));
      await flush();
      await sent[0]!.answer(close, titled("Item (2)"));
      expect(partial.layers.size()).toBe(0);
      expect(document.title).toBe("Feed");
    });

    it.each([
      ["a refresh", (): unknown => refresh("side")],
      ["a poll tick", (): unknown => clock.tick()],
    ])("to nobody from %s the filter of its layer outran", async (_name, ask) => {
      const side = zone("side", "", 'data-next-poll="5000"');
      await open("/item/1/", side + zone("rows") + filter("/item/1/"));
      ask();
      await flush();
      change("dialog input");
      await flush();
      expect(sent.map(({ get }) => get)).toEqual([
        "GET /item/1/ side",
        "GET /item/1/?q=x rows",
      ]);
      await sent[1]!.answer(titled("Item, x"));
      await sent[0]!.answer(titled("Item"));
      expect(document.title).toBe("Item, x");
    });

    it("to nobody from a zone of a bare layer the filter under it outran", async () => {
      document.body.innerHTML = zone("rows") + filter("/feed/");
      await open(undefined, zone("cart"));
      refresh("cart");
      await flush();
      change("input");
      await flush();
      expect(sent.map(({ get }) => get)).toEqual([
        "GET /feed/ cart",
        "GET /feed/?q=x rows",
      ]);
      await sent[1]!.answer(titled("Feed, x"));
      await sent[0]!.answer(titled("Feed"));
      partial.layers.close({ dismiss: true });
      expect(document.title).toBe("Feed, x");
    });

    it("to nobody from a filter in a layer over the list of the page", async () => {
      document.body.innerHTML = zone("rows");
      await open("/item/1/", filter("/feed/"));
      document.title = "Item";
      change("dialog input");
      await flush();
      await sent[0]!.answer(titled("Feed, x"));
      expect(document.title).toBe("Item");
      partial.layers.close({ dismiss: true });
      expect(document.title).toBe("Feed");
    });

    it("to the page under a layer on the very address of that page", async () => {
      document.body.innerHTML = form("page");
      await open("/feed/", "");
      document.title = "Layer";
      submit(byId("page"));
      await flush();
      await sent[0]!.answer(titled("Feed (2)"));
      partial.layers.close({ dismiss: true });
      expect(document.title).toBe("Feed (2)");
    });
  });
});

describe("the answers that write one zone", () => {
  const AGES = 600_000;
  const boundary = (id: string, mode: string): string =>
    `<div id="${id}" data-next-boundary="${id}" data-next-token="t-${id}" ` +
    `data-next-state="idle" data-next-defer="${mode}">Counting</div>`;
  const filled = (id: string, html: string) => ({
    op: "inner",
    target: { boundary: id },
    html,
  });
  const at = (op: string, css: string, html?: string) => ({
    op,
    target: { css },
    html,
  });
  const row = (html: string, id = "r1"): string => `<p id="${id}">${html}</p>`;
  const PARTS: [string, Record<string, unknown>][] = [
    ["morph", at("morph", "#r1", row("mine"))],
    ["replace", at("replace", "#r1", row("mine"))],
    ["inner", at("inner", "#r1", "mine")],
    ["remove", at("remove", "#r1")],
    ["append", { op: "append", target: { zone: "feed" }, html: row("mine", "r9") }],
  ];
  let page: LivePage;
  let controller: AbortController;

  beforeEach(() => {
    page = feedPage();
    controller = new AbortController();
    createDefer(page.kernel, controller);
    createMore(page.kernel);
  });

  afterEach(() => {
    controller.abort();
    closePage(page);
  });

  const byId = (id: string): HTMLElement => document.getElementById(id)!;

  it("ask once more after a reply that lands over a newer GET", async () => {
    page.show(zoneHtml("feed", "0"));
    page.send();
    await flush();
    await page.refresh("feed");
    await page.answer(page.sent[1]!, zoneOp("feed", "one two"));
    await page.answer(page.sent[0]!, zoneOp("feed", "one"));
    expect(page.gets()[2]).toBe("GET /feed/ feed");
    await page.answer(page.sent[2]!, zoneOp("feed", "one two"));
    expect(page.text("feed")).toBe("one two");
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(3);
  });

  it("take the zone from a GET that left before the reply came", async () => {
    page.show(zoneHtml("feed", "0"));
    await page.refresh("feed");
    page.send();
    await flush();
    await page.answer(page.sent[1]!, zoneOp("feed", "one two"));
    expect(page.aborted()).toEqual([true, false]);
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(2);
    expect(page.text("feed")).toBe("one two");
  });

  it("take the zone from a GET that left while the action ran, then ask anew", async () => {
    page.show(zoneHtml("feed", "0"));
    page.send();
    await flush();
    await page.refresh("feed");
    await page.answer(page.sent[0]!, zoneOp("feed", "one"));
    expect(page.aborted()).toEqual([false, true, false]);
    expect(page.gets().slice(2)).toEqual(["GET /feed/ feed"]);
  });

  it("take one zone from a GET of two, which goes on for the other", async () => {
    page.show(zoneHtml("a", "0") + zoneHtml("b", "0"));
    await page.refresh("a,b");
    await page.act(zoneOp("a", "mine"));
    expect(page.aborted()).toEqual([false, false]);
    await page.answer(page.sent[0]!, zoneOp("a", "old"), zoneOp("b", "1"));
    await page.clock.advance(AGES);
    expect([page.text("a"), page.text("b")]).toEqual(["mine", "1"]);
    expect(page.sent).toHaveLength(2);
  });

  describe.each<[string, Record<string, unknown>]>([
    ["the whole zone", zoneOp("feed", row("mine"))],
    ["a part of it", at("morph", "#r1", row("mine"))],
  ])("cost no GET without a refresh, a reply to %s", (_name, op) => {
    const search = { url: "/search/?q=pear", zone: "feed", turn: "zone" } as const;
    const settled = async () => {
      await page.clock.advance(AGES);
      return { text: page.text("feed"), aborted: page.aborted() };
    };
    const aborted = [false, false];

    it("over the one of a newer action", async () => {
      page.show(zoneHtml("feed", row("1")));
      page.send(null);
      page.send(null, "/other/");
      await flush();
      await page.answer(page.sent[1]!, zoneOp("feed", row("newer")));
      await page.answer(page.sent[0]!, op);
      await expect(settled()).resolves.toEqual({ text: "mine", aborted });
    });

    it("ahead of a filter", async () => {
      page.show(zoneHtml("feed", row("1")));
      const got = page.partial.fetch(search);
      await page.act(op);
      const zone = document.querySelector("[data-next-zone]")!;
      expect(zone.getAttribute("aria-busy")).toBe("true");
      await page.answer(page.sent[0]!, zoneOp("feed", row("pears")));
      await expect(got).resolves.toMatchObject({ status: "ok", zones: ["feed"] });
      await expect(settled()).resolves.toEqual({ text: "pears", aborted });
    });

    it("over a filter sent after its action", async () => {
      page.show(zoneHtml("feed", row("1")));
      page.send(null);
      void page.partial.fetch(search);
      await flush();
      await page.answer(page.sent[1]!, zoneOp("feed", row("pears")));
      await page.answer(page.sent[0]!, op);
      await expect(settled()).resolves.toEqual({ text: "mine", aborted });
    });

    it("ahead of a batch", async () => {
      page.show(listHtml(row("1"), moreHtml(2)));
      document.querySelector("a")!.click();
      await page.act(op);
      await page.answer(page.sent[0]!, ...batchOps(row("2", "r2"), moreHtml(3)));
      await expect(settled()).resolves.toEqual({ text: "mine2", aborted });
    });
  });

  it("cost no GET as an older answer lands around a zone a newer one wrote", async () => {
    page.show(zoneHtml("outer", `x${zoneHtml("inner", "0")}`));
    void page.partial.fetch({ url: "/feed/", zone: "outer" });
    void page.partial.fetch({ url: "/feed/?q=x", zone: "inner", turn: "zone" });
    await flush();
    await page.answer(page.sent[1]!, zoneOp("inner", "newer"));
    await page.answer(page.sent[0]!, zoneOp("outer", `x${zoneHtml("inner", "older")}`));
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(2);
  });

  it.each<[string, Record<string, unknown>]>([
    ["adds a row", { op: "append", target: { zone: "feed" }, html: row("2", "r2") }],
    ["takes one out", at("remove", "#r1")],
  ])("write a zone whole in a reply that also %s", async (_name, op) => {
    page.show(zoneHtml("feed", row("1")));
    await page.refresh("feed");
    await page.act(zoneOp("feed", row("mine")), op);
    expect(page.aborted()).toEqual([true, false]);
    const zone = document.querySelector("[data-next-zone]");
    expect(page.kernel.order().written(zone!)).toBeGreaterThan(0);
  });

  describe.each<[string, () => Promise<void>]>([
    ["a refresh", () => page.refresh("outer")],
    ["a poll", () => page.clock.advance(5_000)],
  ])("leave what the visitor asked for inside the zone of %s", (_name, ask) => {
    const attrs = 'data-next-poll="5000"';
    const list = listHtml(row("1"), moreHtml(2));

    it("where it is a batch", async () => {
      page.show(zoneHtml("outer", list, attrs));
      document.querySelector("a")!.click();
      await ask();
      await page.answer(page.sent[1]!, zoneOp("outer", list, attrs));
      await page.answer(page.sent[0]!, ...batchOps(row("2", "r2"), moreHtml(3)));
      expect(byId("r2").textContent).toBe("2");
    });

    it("where it is a filter", async () => {
      page.show(zoneHtml("outer", list, attrs) + filterHtml());
      await page.filter();
      await ask();
      await page.answer(page.sent[1]!, zoneOp("outer", list, attrs));
      await page.answer(page.sent[0]!, ...listOps("pears"));
      expect(page.text("feed")).toBe("pears");
    });
  });

  it.each<[string, Record<string, unknown>, string[]]>([
    ["pays for it, writing the zone whole", zoneOp("feed", "m"), []],
    [
      "leaves it owed, writing a part",
      at("morph", "#r1", row("mine")),
      ["GET /feed/ feed"],
    ],
  ])("end a refresh that is older, which %s", async (_name, op, owed) => {
    page.show(zoneHtml("feed", row("1")));
    await page.refresh("feed");
    await page.act(op);
    expect(page.aborted()[0]).toBe(true);
    await page.clock.advance(1_000);
    expect(page.gets().slice(2)).toEqual(owed);
  });

  it.each<[string, Record<string, unknown>]>([
    ["the whole zone", zoneOp("feed", row("checked"))],
    ["a part of it", at("morph", "#r1", row("checked"))],
  ])("order nothing by an inline validation that writes %s", async (_name, op) => {
    page.show(zoneHtml("feed", row("1")));
    const check = (): void =>
      void page.partial.fetch({ url: "/act/", method: "POST", abortable: true });
    check();
    await flush();
    await page.refresh("feed");
    await page.answer(page.sent[1]!, zoneOp("feed", row("newer")));
    await page.answer(page.sent[0]!, op);
    await page.refresh("feed");
    check();
    await flush();
    await page.answer(page.sent[3]!, op);
    expect(page.aborted()).not.toContain(true);
    await page.answer(page.sent[2]!, zoneOp("feed", row("newest")));
    await page.clock.advance(AGES);
    expect(page.text("feed")).toBe("newest");
    expect(page.sent).toHaveLength(4);
  });

  it("cost no GET for a reply alone, which its echo would ask about", async () => {
    page.show(zoneHtml("feed", "0"));
    page.send();
    await flush();
    await page.answer(page.sent[0]!, zoneOp("feed", "one"));
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(1);
  });

  describe("of two actions that crossed on their way", () => {
    const VOTES = '<b id="votes">0</b><i id="other">0</i><ul id="rows"></ul>';
    const inner = (id: string, html: string) => at("inner", `#${id}`, html);
    const text = (id: string): string => byId(id).textContent;

    // Post one action per reply, then answer them by turns, each with the time the server
    // began to render it.
    async function cross(
      ...replies: [turn: number, rendered: number, ...ops: unknown[]][]
    ): Promise<void> {
      for (const index of replies.keys()) page.send(null, `/act${index}/`);
      await flush();
      const held = page.sent.slice(-replies.length);
      const order = [...replies.keys()].sort((a, b) => replies[a]![0] - replies[b]![0]);
      for (const index of order) {
        const [, rendered, ...ops] = replies[index]!;
        await held[index]!.reply(200, { ops, rendered });
      }
    }

    beforeEach(() => {
      page.show(zoneHtml("feed", VOTES) + '<b id="free">0</b>');
    });

    it.each<[string, older: unknown, newer: unknown, id: string]>([
      ["a value", inner("votes", "1"), inner("votes", "2"), "votes"],
      [
        "a value in a zone",
        inner("votes", "1"),
        zoneOp("feed", '<b id="votes">2</b>'),
        "votes",
      ],
      ["a value in no zone", inner("free", "1"), inner("free", "2"), "free"],
      [
        "an element in the place of another",
        at("replace", "#votes", '<b id="votes">1</b>'),
        at("replace", "#votes", '<b id="votes">2</b>'),
        "votes",
      ],
    ])("keep %s of the one rendered later", async (_name, older, newer, id) => {
      await cross([2, 100, older], [1, 200, newer]);
      expect(text(id)).toBe("2");
      await cross([2, 400, newer], [1, 300, older]);
      expect(text(id)).toBe("2");
    });

    it("bring the zone of the older one around a value of the newer", async () => {
      const zone = zoneOp("feed", '<b id="votes">1</b><i id="other">1</i>');
      await cross([2, 100, zone], [1, 200, inner("votes", "2")]);
      expect([text("votes"), text("other")]).toEqual(["2", "1"]);
    });

    it("both add their rows and tell their toasts", async () => {
      const add = (name: string) => [
        at("append", "#rows", `<li id="${name}">${name} </li>`),
        { op: "toast", text: `saved ${name}` },
      ];
      await cross([2, 100, ...add("older")], [1, 200, ...add("newer")]);
      expect(text("rows")).toBe("newer older ");
      expect(document.body.textContent).toContain("saved older");
    });

    it.each([
      [0, 1, 2],
      [0, 2, 1],
      [1, 0, 2],
      [1, 2, 0],
      [2, 0, 1],
      [2, 1, 0],
    ])("end on the newest of three that land as %i, %i, %i", async (...turns) => {
      await cross(
        ...turns.map((turn, index): [number, number, unknown] => [
          turn,
          100 + index,
          zoneOp("feed", `<b id="votes">${index}</b>`),
        ]),
      );
      expect(text("votes")).toBe("2");
    });

    it("ask nothing by themselves, and once for a refresh told between them", async () => {
      const wrote = (html: string) => zoneOp("feed", `<b id="votes">${html}</b>`);
      await cross([2, 100, wrote("1")], [1, 200, wrote("2")]);
      await page.clock.advance(AGES);
      expect(page.sent).toHaveLength(2);
      page.send(null, "/a/");
      page.send(null, "/b/");
      await flush();
      const [older, newer] = page.sent.slice(-2);
      await newer!.reply(200, { ops: [wrote("4")], rendered: 400 });
      await page.refresh("feed");
      await older!.reply(200, { ops: [wrote("3")], rendered: 300 });
      expect(text("votes")).toBe("4");
      expect(page.gets().slice(4)).toEqual(["GET /feed/ feed"]);
    });
  });

  describe("leave the errors of an invalid form", () => {
    const form = (id: number, error = ""): string =>
      `<form method="post" action="/act/" data-next-action="u" data-next-key="${id}">` +
      `<input name="t" value="${error && "typed"}"><em>${error}</em></form>`;
    const invalid = (op: unknown) => ({
      ops: [op],
      form: { uid: "u", valid: false, errors: { t: ["wrong"] } },
    });
    const errors = (): string[] =>
      Array.from(document.querySelectorAll("em"), (el) => el.textContent);
    const press = async (index: number): Promise<void> => {
      submit(document.querySelectorAll("form")[index]!);
      await flush();
    };

    it("beside those of another form of the zone", async () => {
      page.show(zoneHtml("feed", form(1) + form(2)));
      await press(0);
      await press(1);
      for (const id of [1, 2]) {
        const op = { op: "morph", target: { form: "u" }, html: form(id, "wrong") };
        await page.sent[id - 1]!.reply(200, invalid(op));
      }
      await page.clock.advance(AGES);
      expect(errors()).toEqual(["wrong", "wrong"]);
      expect(page.sent).toHaveLength(2);
    });

    it("over a reply the server rendered later", async () => {
      page.show(zoneHtml("feed", form(1)));
      await press(0);
      page.send(null, "/other/");
      await flush();
      await page.sent[1]!.reply(200, { ops: [zoneOp("feed", form(1))], rendered: 200 });
      const wrong = invalid(zoneOp("feed", form(1, "wrong")));
      await page.sent[0]!.reply(200, { ...wrong, rendered: 100 });
      expect(errors()).toEqual(["wrong"]);
    });

    it.each([
      ["its form", { op: "morph", target: { form: "u" }, html: form(1, "wrong") }],
      ["the whole zone", zoneOp("feed", form(1, "wrong"))],
    ])("after a refresh that came as it ran, in %s", async (_name, op) => {
      page.show(zoneHtml("feed", form(1)));
      await press(0);
      await page.refresh("feed");
      await page.answer(page.sent[1]!, zoneOp("feed", form(1)));
      await page.sent[0]!.reply(200, invalid(op));
      await page.clock.advance(AGES);
      expect(errors()).toEqual(["wrong"]);
      expect(page.sent).toHaveLength(2);
    });

    it("until the GET of an older refresh lands, which it leaves on its way", async () => {
      page.show(zoneHtml("feed", form(1)));
      await page.refresh("feed");
      await press(0);
      await page.sent[1]!.reply(200, invalid(zoneOp("feed", form(1, "wrong"))));
      expect(errors()).toEqual(["wrong"]);
      expect(page.aborted()).toEqual([false, false]);
      await page.answer(page.sent[0]!, zoneOp("feed", form(1)));
      await page.clock.advance(AGES);
      expect(page.sent).toHaveLength(2);
    });
  });

  it("cost a topic that never stops no endless GETs beside a reply", async () => {
    page.show(zoneHtml("feed", "0"));
    for (let i = 0; i < 20; i += 1) {
      await page.refresh("feed");
      if (i === 5) page.send();
      await flush();
      if (i === 8) await page.answer(page.sent[1]!, zoneOp("feed", "p"));
    }
    const asked = () => page.gets().filter((get) => get.startsWith("GET")).length;
    expect(asked()).toBe(2);
    await page.answer(page.last(), zoneOp("feed", "a"));
    await page.answer(page.last(), zoneOp("feed", "b"));
    await page.clock.advance(AGES);
    expect(asked()).toBe(3);
  });

  it("leave a zone to a newer GET as an older one around it lands", async () => {
    page.show(zoneHtml("outer", `x${zoneHtml("inner", "0")}`));
    void page.partial.fetch({ url: "/feed/", zone: "outer" });
    void page.partial.fetch({ url: "/feed/?q=x", zone: "inner", turn: "zone" });
    await flush();
    await page.answer(page.sent[0]!, zoneOp("outer", `x${zoneHtml("inner", "old")}`));
    expect(page.aborted()).toEqual([false, false]);
    await page.answer(page.sent[1]!, zoneOp("inner", "new"));
    expect(page.text("inner")).toBe("new");
    expect(page.sent).toHaveLength(2);
  });

  it("take a zone from an older GET as a newer one around it lands", async () => {
    page.show(zoneHtml("outer", `x${zoneHtml("inner", "0")}`));
    void page.partial.fetch({ url: "/feed/", zone: "inner" });
    void page.partial.fetch({ url: "/feed/", zone: "outer" });
    await flush();
    await page.answer(page.sent[1]!, zoneOp("outer", `x${zoneHtml("inner", "new")}`));
    expect(page.aborted()).toEqual([true, false]);
    await page.clock.advance(AGES);
    expect(page.sent).toHaveLength(2);
  });

  describe("pass by a zone inside that shows a newer one", () => {
    // Rows ahead of the inner zone, which come and go between two renders.
    const wall = (rows: number, inner: string): string =>
      row("row", "r1").repeat(rows) + zoneHtml("inner", inner);
    const filter = (): void =>
      void page.partial.fetch({ url: "/feed/?q=1", zone: "inner", turn: "zone" });

    it.each<[string, number, () => void]>([
      ["a filter", 2, filter],
      ["a filter past fewer rows", 1, filter],
      ["the reply of an action past fewer rows", 1, () => page.send("inner")],
    ])("as an older poll around it lands, %s", async (_name, rows, ask) => {
      page.show(zoneHtml("outer", wall(2, "all")));
      void page.partial.fetch({ url: "/feed/", zone: "outer", background: true });
      await flush();
      ask();
      await flush();
      await page.answer(page.sent[1]!, zoneOp("inner", "newer"));
      await page.answer(page.sent[0]!, zoneOp("outer", wall(rows, "all")));
      await page.clock.advance(AGES);
      expect(page.text("inner")).toBe("newer");
      expect(document.querySelectorAll("#r1")).toHaveLength(rows);
      expect(page.sent).toHaveLength(2);
    });
  });

  it("write a zone inside a kept node by its own name alone", async () => {
    const wall = (body: string): string =>
      `<p>${body}</p><div id="k" data-next-keep>${zoneHtml("kept", body)}</div>`;
    page.show(zoneHtml("wall", wall("0")));
    void page.partial.fetch({ url: "/feed/", zone: "kept", background: true });
    await flush();
    await page.act(zoneOp("wall", wall("1")));
    expect(page.aborted()).toEqual([false, false]);
    expect(page.text("kept")).toBe("0");
    await page.act(zoneOp("wall", wall("2")), zoneOp("kept", "saved"));
    expect(page.aborted()[0]).toBe(true);
    expect(page.text("kept")).toBe("saved");
  });

  it("have every zone around a part an older reply wrote asked for again", async () => {
    const outer = (text: string): string => zoneHtml("inner", row(text));
    page.show(zoneHtml("outer", outer("0")));
    page.send(null);
    await flush();
    await page.refresh("outer");
    await page.answer(page.sent[1]!, zoneOp("outer", outer("newer")));
    await page.answer(page.sent[0]!, at("inner", "#r1", "old"));
    expect(page.gets().slice(2)).toEqual(["GET /feed/ outer"]);
  });

  describe("go with a zone by its name", () => {
    const both = zoneHtml("x", "x") + zoneHtml("y", "y");
    const wall = async (body: string): Promise<void> => {
      void page.partial.fetch({ url: "/feed/", zone: "wall", background: true });
      await flush();
      await page.answer(page.last(), zoneOp("wall", body));
    };
    const filter = async (zone: string): Promise<HeldRequest> => {
      void page.partial.fetch({ url: `/feed/?${zone}=1`, zone, turn: "zone" });
      await flush();
      return page.last();
    };

    it("past the render that drops the zone ahead of it", async () => {
      page.show(zoneHtml("wall", both));
      const late = await filter("y");
      await page.answer(await filter("x"), zoneOp("x", "x2"));
      await wall(zoneHtml("y", "y"));
      await page.answer(late, zoneOp("y", "found"));
      expect(page.text("y")).toBe("found");
    });

    it("which takes no order from the zone whose element it was drawn in", async () => {
      page.show(zoneHtml("wall", zoneHtml("x", "x")));
      const late = await filter("y");
      await page.answer(await filter("x"), zoneOp("x", "x2"));
      await wall(zoneHtml("y", "y"));
      await page.answer(late, zoneOp("y", "found"));
      expect(page.text("y")).toBe("found");
    });
  });

  describe("of a mutation that names a queue", () => {
    const run = (url: string, zone: string, background = false): void =>
      void page.partial.fetch({
        url,
        method: "POST",
        uid: url,
        zone,
        queue: "q",
        background,
      });

    it("land beside another one of the queue, which leaves no lock", async () => {
      page.show(zoneHtml("a", "a") + zoneHtml("b", "b"));
      run("/one/", "a");
      run("/two/", "b", true);
      await flush();
      await page.answer(page.sent[0]!, zoneOp("a", "A"));
      await page.answer(page.sent[1]!, zoneOp("b", "B"));
      run("/two/", "b");
      await flush();
      expect(page.sent).toHaveLength(3);
      expect([page.text("a"), page.text("b")]).toEqual(["A", "B"]);
    });

    it("land past a GET of the queue sent after it", async () => {
      page.show(zoneHtml("a", "a") + zoneHtml("b", "b"));
      run("/one/", "a");
      void page.partial.fetch({ url: "/feed/?q=1", zone: "b", queue: "q" });
      await flush();
      await page.answer(page.sent[0]!, zoneOp("a", "A"));
      expect(page.text("a")).toBe("A");
      expect(page.aborted()).toEqual([false, false]);
    });
  });

  it("let no older GET over the answer to a search that posts", async () => {
    page.show(zoneHtml("feed", "all"));
    void page.partial.fetch({ url: "/feed/?q=1", zone: "feed", turn: "zone" });
    void page.partial.fetch({
      url: "/search/",
      method: "POST",
      abortable: true,
      zone: "feed",
    });
    await flush();
    await page.answer(page.sent[1]!, zoneOp("feed", "newer"));
    expect(page.aborted()).toEqual([true, false]);
    expect(page.text("feed")).toBe("newer");
  });

  it("leave the link of the page under a layer to that page", async () => {
    page.show(listHtml("1", moreHtml(4)));
    const ops = [{ op: "layer.open", zone: "feed" }, zoneOp("feed", "<b>other</b>")];
    page.partial.apply({ version: "", ops });
    await flush();
    const from = document.querySelector("dialog b")!;
    void page.partial.fetch({ url: "/act/", method: "POST", uid: "u", from });
    await flush();
    await page.answer(page.last(), ...listOps("<b>saved</b>", moreHtml(2)));
    expect(document.querySelector("dialog")!.textContent).toBe("saved");
    const under = document.querySelector('body > [data-next-zone="feed-more"] a')!;
    expect(under.getAttribute("href")).toBe("/feed/?page=4");
  });

  it("reach a zone named as a link where the op names no list", async () => {
    page.show(zoneHtml("article-more", "old"));
    void page.partial.layers.open(null, undefined, "article");
    await flush();
    page.partial.apply({ version: "", ops: [zoneOp("article-more", "new")] });
    expect(page.text("article-more")).toBe("new");
  });

  describe("end the older tick of a zone an action writes a part of", () => {
    const POLL = 'data-next-poll="5000"';
    const add = {
      op: "append",
      target: { css: "#rows" },
      html: '<li id="mine">mine</li>',
    };
    const list = '<ul id="rows"></ul>';

    it("whose answer has no row the action added", async () => {
      page.show(zoneHtml("feed", list, POLL));
      await page.clock.advance(5_000);
      await page.act(add);
      expect(page.aborted()).toEqual([true, false]);
      expect(page.text("feed")).toBe("mine");
      await page.clock.advance(5_000);
      expect(page.gets().slice(2)).toEqual(["GET /feed/ feed"]);
    });

    it("and of no zone around it, which passes that one by", async () => {
      page.show(zoneHtml("outer", `0${zoneHtml("feed", list)}`));
      void page.partial.fetch({ url: "/feed/", zone: "outer", background: true });
      await flush();
      await page.act(add);
      await page.answer(page.sent[0]!, zoneOp("outer", `1${zoneHtml("feed", list)}`));
      expect(page.text("outer")).toBe("1mine");
      expect(page.sent).toHaveLength(2);
    });

    it("and asks once more for a refresh whose GET it ends", async () => {
      page.show(zoneHtml("feed", list));
      await page.refresh("feed");
      await page.act(add);
      expect(page.aborted()).toEqual([true, false, false]);
      await page.answer(page.sent[2]!, zoneOp("feed", list));
      await page.clock.advance(AGES);
      expect(page.gets()).toEqual(["GET /feed/ feed", "POST /act/", "GET /feed/ feed"]);
    });
  });

  describe("that ask the page to leave tell that it stays", () => {
    it.each([403, 409])("over a store that filled up, after a %i", async (status) => {
      const session = fillingSession();
      closePage(page);
      page = feedPage({ session });
      page.show(zoneHtml("feed", "0"));
      session.fill();
      const got = page.partial.fetch({ url: "/feed/", zone: "feed", turn: "zone" });
      await flush();
      await page.sent[0]!.reply(status, "no", HTML);
      await expect(got).resolves.toMatchObject({ leaving: false });
      expect(page.loads).toEqual([]);
    });

    it("under a later action, from a server of another release", async () => {
      closePage(page);
      page = feedPage({}, { context: () => ({ $version: "v1" }) });
      page.show(zoneHtml("a", "a") + zoneHtml("b", "b"));
      const got = page.partial.fetch({ url: "/feed/?a", zone: "a", turn: "zone" });
      void page.partial.fetch({ url: "/feed/?b", zone: "b", turn: "page" });
      await flush();
      await page.answer(page.sent[1]!, zoneOp("b", "B"));
      await page.sent[0]!.reply(200, { version: "v2", ops: [zoneOp("a", "A")] });
      await expect(got).resolves.toMatchObject({ leaving: false });
      expect(page.loads).toEqual([]);
    });
  });

  it("order nothing by a node a later op took off its page", async () => {
    page.show(zoneHtml("feed", "page"));
    void page.partial.layers.open(null, "/item/", "item");
    await flush();
    await page.answer(page.sent[0]!, zoneOp("item", zoneHtml("feed", "layer")));
    void page.partial.fetch({
      url: "/feed/",
      zone: "feed",
      from: document.body,
      background: true,
    });
    await flush();
    await page.act(
      at("inner", "dialog [data-next-zone=feed]", "written"),
      at("inner", "dialog [data-next-zone=item]", "gone"),
    );
    expect(page.aborted()[1]).toBe(false);
  });

  describe.each(PARTS)("a part written by %s", (_name, op) => {
    it("leaves the component beside it loading", async () => {
      page.show(zoneHtml("feed", row("1") + boundary("b-1", "load")));
      await page.act(op);
      await page.answer(page.sent[0]!, filled("b-1", "42 books"));
      expect(byId("b-1").textContent).toBe("42 books");
      expect(page.sent).toHaveLength(2);
      const zone = byId("b-1").parentElement!;
      expect(page.kernel.order().written(zone)).toBe(0);
    });

    it("ends the older GET of its zone, not that of the one around it", async () => {
      page.show(zoneHtml("outer", zoneHtml("feed", row("1"), 'data-next-poll="5000"')));
      await page.refresh("outer");
      await page.clock.advance(5_000);
      expect(page.gets()).toEqual(["GET /feed/ outer", "GET /feed/ feed"]);
      await page.act(op);
      expect(page.sent).toHaveLength(3);
      expect(page.aborted()).toEqual([false, true, false]);
    });

    it("costs no GET alone, however many parts its reply writes", async () => {
      page.show(zoneHtml("feed", row("1") + row("2", "r2")));
      await page.act(op, at("inner", "#r2", "mine"));
      await page.clock.advance(AGES);
      expect(page.sent).toHaveLength(1);
    });

    it("lands over a refresh that came in between and asks once more", async () => {
      page.show(zoneHtml("feed", row("1")));
      page.send(null);
      await flush();
      await page.refresh("feed");
      await page.answer(page.sent[1]!, zoneOp("feed", row("newer")));
      await page.answer(page.sent[0]!, op);
      expect(page.gets().slice(2)).toEqual(["GET /feed/ feed"]);
      await page.answer(page.last(), zoneOp("feed", row("newer")));
      await page.clock.advance(AGES);
      expect(page.sent).toHaveLength(3);
    });

    it("leaves a batch of the visitor and its sentinel", async () => {
      page.show(listHtml(row("1"), moreHtml(2, VISIBLE)));
      await page.reveal(document.querySelector("a")!);
      await page.act(op);
      expect(page.aborted()[0]).toBe(false);
      await page.answer(
        page.sent[0]!,
        ...batchOps(row("2", "r2"), moreHtml(3, VISIBLE)),
      );
      expect(byId("r2")).not.toBeNull();
      expect(page.sent).toHaveLength(2);
      await page.reveal(document.querySelector("a")!);
      expect(page.gets()[2]).toBe("GET /feed/?page=3 feed,feed-more");
    });

    it("keeps the rows a batch added while its action ran", async () => {
      page.show(listHtml(row("1"), moreHtml(2, VISIBLE)));
      page.send(null);
      await page.reveal(document.querySelector("a")!);
      await page.answer(
        page.sent[1]!,
        ...batchOps(row("2", "r2"), moreHtml(3, VISIBLE)),
      );
      await page.answer(page.sent[0]!, op);
      await page.clock.advance(AGES);
      expect(byId("r2")).not.toBeNull();
      expect(page.sent).toHaveLength(2);
    });
  });

  it("cost no GET for a component filled while the action ran", async () => {
    page.show(zoneHtml("feed", boundary("b-1", "load")));
    page.send();
    await flush();
    await page.answer(page.sent[0]!, filled("b-1", "42 books"));
    await page.answer(page.sent[1]!, zoneOp("feed", "saved"));
    await page.clock.advance(AGES);
    expect(page.gets()).toEqual(["GET /feed/ b-1", "POST /act/ feed"]);
  });

  it("leave a component of an earlier row loading as a batch lands", async () => {
    page.show(listHtml(boundary("b-1", "load"), moreHtml(2, VISIBLE)));
    await page.reveal(document.querySelector("a")!);
    await page.answer(page.sent[1]!, {
      op: "append",
      target: { zone: "feed" },
      html: row("2", "r2"),
    });
    await page.answer(page.sent[0]!, filled("b-1", "42 books"));
    expect(byId("b-1").textContent).toBe("42 books");
  });

  it("fetch no chunk of the zones, however they overlap", async () => {
    page.partial._reset();
    const zones = unloaded<ZonesFactory>("zones");
    page = livePage({}, { zones });
    page.show(listHtml("all") + filterHtml());
    await page.filter();
    page.send();
    page.send(null, "/other/");
    await flush();
    await page.answer(page.sent[2]!, zoneOp("feed", row("two")));
    await page.answer(page.sent[1]!, at("inner", "#r1", "one"));
    await page.answer(page.sent[0]!, ...listOps("pears"));
    expect(zones.tags()).toBe(0);
  });
});

describe("Next.partial.refresh", () => {
  let page: LivePage;

  beforeEach(() => {
    page = feedPage();
    page.show(zoneHtml("feed", "0") + zoneHtml("cart", "0"));
  });

  afterEach(() => closePage(page));

  it("marks zones stale as the op of the server does", async () => {
    expect(page.partial.refresh("feed, cart")).toBeUndefined();
    page.partial.refresh("feed", {});
    await flush();
    expect(page.gets()).toEqual(["GET /feed/ feed,cart"]);
  });

  it.each([
    ["1s", 1000],
    ["1.5s", 1500],
    ["500ms", 500],
    ["01s", 1000],
    ["1ms", 1],
    ["0.001s", 1],
    ["1.4ms", 1],
    ["1.0004s", 1000],
    ["1.0006s", 1001],
    ["86400s", 86_400_000],
    ["86400000ms", 86_400_000],
  ])("shares one GET for %s", async (within, ms) => {
    page.partial.refresh("feed", { within });
    await flush();
    await page.sent[0]!.answer(zoneOp("feed", "1"));
    page.partial.refresh("feed", { within });
    await page.clock.advance(ms - 1);
    expect(page.sent).toHaveLength(1);
    await page.clock.advance(1);
    expect(page.sent).toHaveLength(2);
  });

  it.each([
    1,
    0.25,
    0,
    true,
    null,
    ["1s"],
    "",
    "1",
    "s",
    "soon",
    "0s",
    "0ms",
    "0.0s",
    "0.4ms",
    "0.9ms",
    "-1s",
    "+1s",
    "1 s",
    " 1s",
    "1s ",
    "1s\n",
    "1S",
    "500MS",
    ".5s",
    "1.s",
    "1,5s",
    "1e3ms",
    "1_000ms",
    "\u0663s",
    "1m",
    "1h",
    "1s500ms",
    "86401s",
    "86400.0004s",
    `${"9".repeat(400)}s`,
  ])("refuses the window %j on the line of the call", async (within) => {
    expect(() => page.partial.refresh("feed", { within } as never)).toThrow(
      new TypeError('within takes text like "1s" or "500ms", 1ms to one day'),
    );
    await flush();
    expect(page.sent).toHaveLength(0);
  });
});
