import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createCsrf } from "./csrf";
import type { CsrfMint } from "./csrf";
import { lazyChunk } from "./chunks";
import { kindOf } from "./wire";
import type {
  CsrfPayload,
  CsrfSource,
  EnvelopeOptions,
  Errand,
  Reply,
  SendAdapter,
  WireDeps,
  WireRequest,
} from "./wire";
import type { PartialRequest } from "./partial";
import type { Envelope } from "./apply";
import type { SessionStore } from "./leave";
import { ACCEPT, CONTENT_TYPE, HEADER_REQUEST_ID, REQUEST_FLAG } from "./protocol";
import {
  PlainWire,
  basePageOnly,
  chunkModules,
  fireOf,
  leavesOf,
  memorySession,
  resolved,
  zoneIn,
} from "./test-doubles";

const LEFT = "next:left";

function envelopeResponse(
  body: string,
  init: { status?: number; type?: string; url?: string; redirected?: boolean } = {},
): Response {
  const headers = new Headers({
    "content-type": init.type ?? CONTENT_TYPE,
  });
  const response = new Response(body, { status: init.status ?? 200, headers });
  Object.defineProperty(response, "url", { value: init.url ?? "/here/" });
  Object.defineProperty(response, "redirected", {
    value: init.redirected ?? false,
  });
  return response;
}

const replied = (response: Response): Reply => {
  const { url, redirected } = response;
  return { response, url, redirected };
};

type Pages = WireDeps["pages"];

// The dialog of an open layer, as the stack marks it.
function layerDialog(serial: number, html = ""): HTMLDialogElement {
  const dialog = document.createElement("dialog");
  dialog.setAttribute("data-next-dialog", `layer:${serial}`);
  dialog.innerHTML = html;
  document.body.append(dialog);
  return dialog;
}

type Harness = ReturnType<typeof makeWire>;

function makeWire(
  responder: (url: string, init: RequestInit) => Promise<Response>,
  opts: {
    version?: string;
    csrf?: CsrfPayload;
    csrfSource?: CsrfSource;
    ensure?: CsrfSource["ensure"];
    session?: SessionStore;
    applied?: boolean;
    // What the ops of every answer put on the page.
    nodes?: Element[];
    tunnel?: WireDeps["tunnel"];
    document?: Document;
    reload?: () => void;
    timeout?: number;
    pages?: Partial<Pages>;
    random?: () => number;
    renew?: WireDeps["renew"];
    dirty?: WireDeps["dirty"];
    applying?: () => void;
  } = {},
) {
  const dispatched: { event: string; detail: Record<string, unknown> }[] = [];
  const navigated: string[] = [];
  const envelopes: unknown[] = [];
  const owners: (string | undefined)[] = [];
  const options: EnvelopeOptions[] = [];
  const calls: { url: string; init: RequestInit }[] = [];
  const session = opts.session ?? memorySession();
  const wire = new PlainWire({
    fetch: (url, init) => {
      calls.push({ url, init });
      return responder(url, init);
    },
    leaves: leavesOf({
      navigate: (url) => navigated.push(url),
      session,
      ...(opts.reload === undefined ? {} : { reload: opts.reload }),
    }),
    dispatch: (event, detail) => dispatched.push({ event, detail }),
    onEnvelope: async (raw, seen) => {
      opts.applying?.();
      envelopes.push(raw);
      owners.push(seen.owner);
      options.push(seen);
      seen.place!.landed(opts.nodes ?? [], []);
      return { envelope: raw as Envelope, ok: opts.applied ?? true };
    },
    ...(opts.tunnel === undefined ? {} : { tunnel: opts.tunnel }),
    ...(opts.document === undefined ? {} : { document: opts.document }),
    ...(opts.timeout === undefined ? {} : { timeout: () => opts.timeout! }),
    pages: basePageOnly(opts.pages),
    ...(opts.random === undefined ? {} : { random: opts.random }),
    ...(opts.renew && { renew: opts.renew }),
    ...(opts.dirty && { dirty: opts.dirty }),
    version: () => opts.version ?? "v1",
    csrf: opts.csrfSource ?? {
      current: () => opts.csrf,
      ensure: opts.ensure ?? (async () => opts.csrf),
    },
  });
  return { wire, dispatched, navigated, envelopes, owners, options, calls, session };
}

const ENVELOPE = '{"version":"v1","ops":[],"assets":[],"form":null}';

const PAIR = '<div data-next-zone="a"></div><div data-next-zone="b"></div>';
// Which of the zones on the page an answer may still write, as its ops ask.
const admitted = ({ place }: EnvelopeOptions): string[] =>
  ["a", "b"].filter((name) => place!.admits(zoneIn(name)));

describe("Wire headers", () => {
  it("sends the intent headers on a GET", async () => {
    const h: Harness = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/list/", zone: "request-list" });
    const headers = new Headers(h.calls[0]!.init.headers);
    expect(headers.get(REQUEST_FLAG)).toBe("1");
    expect(headers.get("Accept")).toBe(ACCEPT);
    expect(headers.get("X-Next-Version")).toBe("v1");
    expect(headers.get("X-Next-Protocol")).toBe("2");
    expect(headers.get("X-Next-Zone")).toBe("request-list");
  });

  it("omits the version header of a page whose payload names none", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), { version: "" });
    await h.wire.fetch({ url: "/list/", zone: "request-list" });
    const headers = new Headers(h.calls[0]!.init.headers);
    expect(headers.has("X-Next-Version")).toBe(false);
    expect(headers.get("X-Next-Protocol")).toBe("2");
  });

  it("adds the CSRF header from the payload on unsafe methods", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      csrf: { header: "X-CSRFToken", token: "tok" },
    });
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    const headers = new Headers(h.calls[0]!.init.headers);
    expect(headers.get("X-CSRFToken")).toBe("tok");
  });

  it("omits the CSRF header on safe methods", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      csrf: { header: "X-CSRFToken", token: "tok" },
    });
    await h.wire.fetch({ url: "/list/", zone: "z" });
    const headers = new Headers(h.calls[0]!.init.headers);
    expect(headers.has("X-CSRFToken")).toBe(false);
  });
});

describe("Wire mutation headers", () => {
  const POST = { url: "/_next/form/u1/", method: "POST", uid: "u1" } as const;
  const NAMES = ["X-Next-Request-Id", "X-Next-Origin"];
  const sentWith = (h: Harness): (string | null)[] => {
    const headers = new Headers(h.calls[0]!.init.headers);
    return NAMES.map((name) => headers.get(name));
  };
  const text = expect.any(String) as unknown;

  // The element a request is sent from, inside a layer opened over /requests/.
  function layered(): { h: Harness; from: Element } {
    document.body.innerHTML = "";
    const dialog = layerDialog(1, "<form></form>");
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      pages: { hostPathFor: (el) => (dialog.contains(el) ? "/requests/" : undefined) },
    });
    return { h, from: dialog.querySelector("form")! };
  }

  it("names the host of the layer a mutation was sent from as its origin", async () => {
    const { h, from } = layered();
    await h.wire.fetch({ ...POST, from });
    expect(sentWith(h)).toEqual([text, "/requests/"]);
  });

  it.each([
    ["from an element of the base page", document.body],
    ["from no element", undefined],
  ])("names no origin on a mutation %s", async (_name, from) => {
    const { h } = layered();
    await h.wire.fetch({ ...POST, from });
    expect(sentWith(h)).toEqual([text, null]);
  });

  it.each<[string, PartialRequest]>([
    ["a zone GET", { url: "/list/", zone: "z" }],
    ["a validation", { ...POST, abortable: true }],
  ])("gives %s of a layer its origin and no id", async (_name, request) => {
    const { h, from } = layered();
    await h.wire.fetch({ ...request, from });
    expect(sentWith(h)).toEqual([null, "/requests/"]);
  });

  it.each([
    ["X-Next-Request-Id", ["mine", "/requests/"]],
    ["x-next-origin", [text, "mine"]],
  ])("keeps the %s of the caller and gives the other", async (name, wanted) => {
    const { h, from } = layered();
    await h.wire.fetch({ ...POST, from, headers: { [name]: "mine" } });
    expect(sentWith(h)).toEqual(wanted);
  });

  it("hands the same headers to a send of the caller's own", async () => {
    const { h, from } = layered();
    const send = vi.fn<SendAdapter>(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ ...POST, from, send });
    const headers = new Headers(send.mock.calls[0]![1].headers);
    expect(NAMES.map((name) => headers.get(name))).toEqual([text, "/requests/"]);
  });
});

describe("Wire HTTP cache", () => {
  it.each<[string, PartialRequest]>([
    ["a zone", { url: "/list/", zone: "z" }],
    ["a poll", { url: "/list/", zone: "z", background: true }],
    ["a component", { url: "/list/", queue: "b-1", headers: { "X-Next-Zone": "b-1" } }],
  ])("holds no answer to %s back for another", async (_name, sent) => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch(sent);
    expect(h.calls[0]!.init.cache).toBe("no-store");
  });

  it("is left to an exchange, whose answer a prefetch may keep", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    const { signal } = new AbortController();
    await h.wire.exchange("/list/", { signal, kind: "prefetch" });
    expect(h.calls[0]!.init.cache).toBeUndefined();
  });
});

describe("Wire request body", () => {
  it("forwards a request body to the fetch init", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      csrf: { header: "X-CSRFToken", token: "tok" },
    });
    await h.wire.fetch({
      url: "/_next/form/u1/",
      method: "POST",
      uid: "u1",
      body: "name=alice",
    });
    expect(h.calls[0]!.init.body).toBe("name=alice");
  });
});

describe("Wire classification", () => {
  it("hands a partial envelope to onEnvelope", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(h.envelopes).toHaveLength(1);
    expect(h.navigated).toEqual([]);
  });

  it("navigates on a non-envelope content-type", async () => {
    const h = makeWire(async () =>
      envelopeResponse("<html></html>", { type: "text/html", url: "/login/" }),
    );
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(h.navigated).toEqual(["/login/"]);
    expect(h.envelopes).toEqual([]);
  });

  it("navigates on a redirected response even with the envelope type", async () => {
    const h = makeWire(async () =>
      envelopeResponse(ENVELOPE, { url: "/final/", redirected: true }),
    );
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(h.navigated).toEqual(["/final/"]);
  });

  it("errors instead of a 405 navigation when a mutation is denied", async () => {
    const h = makeWire(async () =>
      envelopeResponse("<html>denied</html>", {
        status: 403,
        type: "text/html",
        url: "/_next/form/u1/",
      }),
    );
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(h.navigated).toEqual([]);
    const err = h.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.status).toBe(403);
    expect(err!.detail.kind).toBe("http");
  });

  it("navigates on 409 on a safe method", async () => {
    const h = makeWire(async () =>
      envelopeResponse("", { status: 409, type: "text/plain", url: "/here/" }),
    );
    await h.wire.fetch({ url: "/here/", zone: "z" });
    expect(h.navigated).toEqual(["/here/"]);
  });

  it("navigates on a 409 once and errors on the page that navigation produced", async () => {
    const stale = async () =>
      envelopeResponse("", { status: 409, type: "text/plain", url: "/here/" });
    const h = makeWire(stale);
    const first = await h.wire.fetch({ url: "/here/", zone: "z" });
    expect(first.status).toBe("ok");
    expect(h.navigated).toEqual(["/here/"]);
    const landed = makeWire(stale, { session: h.session });
    const second = await landed.wire.fetch({ url: "/here/", zone: "z" });
    expect(second.status).toBe("error");
    expect(landed.navigated).toEqual([]);
  });

  describe("a 409 that names the release of the server", () => {
    const stale = async (): Promise<Response> => {
      const response = envelopeResponse("", { status: 409, url: "/here/" });
      response.headers.set("X-Next-Version", "v2");
      return response;
    };

    it.each([
      [true, "ok"],
      [false, "error"],
    ])("loads the page of it, and stays quiet where %s", async (leaving, status) => {
      const renew = vi.fn(() => leaving);
      const h = makeWire(stale, { renew });
      const outcome = await h.wire.fetch({ url: "/here/", zone: "z" });
      expect(outcome).toMatchObject({ status, leaving, location: "/here/" });
      expect(renew).toHaveBeenCalledExactlyOnceWith("v2", ["z"]);
      expect(h.navigated).toEqual([]);
      expect(h.dispatched.map(({ event }) => event)).not.toContain("partial:error");
    });

    it("takes the visitor to what they asked for, and tells one it refuses", async () => {
      const renew = vi.fn(() => false);
      const press = { url: "/here/", zone: "z", turn: "zone" } as const;
      const first = makeWire(stale, { renew });
      await expect(first.wire.fetch(press)).resolves.toMatchObject({ leaving: true });
      expect(first.navigated).toEqual(["/here/"]);
      const next = makeWire(stale, { renew, session: first.session });
      await expect(next.wire.fetch(press)).resolves.toMatchObject({ leaving: false });
      expect(renew).not.toHaveBeenCalled();
      expect(next.navigated).toEqual([]);
      const events = next.dispatched.map(({ event }) => event);
      expect(events.filter((event) => event === "partial:error")).toHaveLength(1);
    });
  });

  describe("the form of a mutation", () => {
    const invalid = JSON.stringify({
      version: "v1",
      ops: [],
      form: { uid: "u1", valid: false, errors: {} },
    });

    it("is saved before the answer asks whether the page may go", async () => {
      const order: string[] = [];
      const h = makeWire(async () => envelopeResponse(ENVELOPE), {
        dirty: { snapshot: () => 4, sent: () => void order.push("saved") },
        applying: () => void order.push("applied"),
      });
      const from = document.createElement("form");
      await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1", from });
      expect(order).toEqual(["saved", "applied"]);
    });

    it.each<[string, () => Response, boolean, number[]]>([
      ["saved by an answer", () => envelopeResponse(ENVELOPE), true, [4]],
      [
        "saved by an answer from another page",
        () => envelopeResponse("", { type: "text/html", redirected: true }),
        true,
        [4],
      ],
      [
        "unsaved by a denial on screen",
        () => envelopeResponse(ENVELOPE, { status: 403 }),
        true,
        [-1],
      ],
      ["unsaved by a refusal on screen", () => envelopeResponse(invalid), true, [-1]],
      ["over by a refusal no one sees", () => envelopeResponse(invalid), false, [4]],
      ["as it was by a failure", () => envelopeResponse("", { status: 500 }), true, []],
    ])("is %s", async (_name, answer, applied, snapshots) => {
      const from = document.createElement("form");
      const sent = vi.fn();
      const h = makeWire(async () => answer(), {
        applied,
        dirty: { snapshot: () => 4, sent },
      });
      await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1", from });
      expect(sent.mock.calls.slice(-1)).toEqual(snapshots.map((at) => [from, at]));
    });

    it("tells nothing for a GET", async () => {
      const sent = vi.fn();
      const h = makeWire(async () => envelopeResponse(ENVELOPE), {
        dirty: { snapshot: () => 4, sent },
      });
      await h.wire.fetch({ url: "/p/", zone: "z", from: document.body });
      expect(sent).not.toHaveBeenCalled();
    });
  });

  it("falls back to the request url on a 409 with an empty response url", async () => {
    const h = makeWire(async () =>
      envelopeResponse("", { status: 409, type: "text/plain", url: "" }),
    );
    await h.wire.fetch({ url: "/here/", zone: "z" });
    expect(h.navigated).toEqual([`${location.origin}/here/`]);
  });

  it.each([409, 403])(
    "leaves a %i to a boundary reload instead of navigating to its url",
    async (status) => {
      document.body.innerHTML = '<div data-next-boundary="b1"></div>';
      const h = makeWire(async () =>
        envelopeResponse("", { status, type: "text/plain", url: "/here/" }),
      );
      const boundaries = [document.querySelector("[data-next-boundary]")!];
      const outcome = await h.wire.fetch({ url: "/here/", queue: "b1", boundaries });
      expect(outcome).toMatchObject({
        status: "error",
        error: { kind: "http", status },
      });
      expect(h.navigated).toEqual([]);
      expect(h.session.get(LEFT)).toBe("");
    },
  );

  it("falls back to the request url on a non-envelope with an empty response url", async () => {
    const h = makeWire(async () =>
      envelopeResponse("<html></html>", { type: "text/html", url: "" }),
    );
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(h.navigated).toEqual([`${location.origin}/list/`]);
  });

  it("treats a response with no content-type header as a navigation", async () => {
    const h = makeWire(async () => {
      const response = new Response("<html></html>", { status: 200 });
      response.headers.delete("content-type");
      Object.defineProperty(response, "url", { value: "/page/" });
      Object.defineProperty(response, "redirected", { value: false });
      return response;
    });
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(h.navigated).toEqual(["/page/"]);
    expect(h.envelopes).toEqual([]);
  });

  it("emits partial:error on 5xx with the body", async () => {
    const h = makeWire(async () =>
      envelopeResponse("boom", { status: 500, type: "text/plain" }),
    );
    await h.wire.fetch({ url: "/list/", zone: "z" });
    const err = h.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.status).toBe(500);
    expect(err!.detail.body).toBe("boom");
    expect(err!.detail.kind).toBe("http");
  });

  it("emits partial:error when the fetch itself rejects", async () => {
    const h = makeWire(async () => {
      throw new TypeError("network down");
    });
    await h.wire.fetch({ url: "/list/", zone: "z" });
    const err = h.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.kind).toBe("network");
    expect(err!.detail.error).toBeInstanceOf(TypeError);
    expect(err!.detail.status).toBeUndefined();
    expect(err!.detail.body).toBeUndefined();
  });

  it("emits partial:error on malformed JSON", async () => {
    const h = makeWire(async () => envelopeResponse("{not json"));
    await h.wire.fetch({ url: "/list/", zone: "z" });
    const err = h.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.kind).toBe("parse");
    expect(h.envelopes).toEqual([]);
  });

  it("runs a parse-hook for a foreign content-type", async () => {
    const h = makeWire(async () =>
      envelopeResponse("raw-body", { type: "text/vnd.next.stream+html" }),
    );
    h.wire.parseHook("text/vnd.next.stream+html", (_resp, body) => ({
      version: "v1",
      ops: [],
      body,
    }));
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(h.envelopes).toHaveLength(1);
    expect((h.envelopes[0] as { body: string }).body).toBe("raw-body");
  });

  // A response whose body read rejects after the headers arrived.
  function cutOff(error: Error): Response {
    const response = envelopeResponse(ENVELOPE);
    Object.defineProperty(response, "text", { value: () => Promise.reject(error) });
    return response;
  }

  it("reports a body read the connection cut off as a network error", async () => {
    const h = makeWire(async () => cutOff(new TypeError("connection reset")));
    await expect(h.wire.fetch({ url: "/list/", zone: "z" })).resolves.toMatchObject({
      status: "error",
      applied: false,
    });
    const err = h.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail).toMatchObject({
      kind: "network",
      error: expect.any(TypeError),
    });
    expect(h.envelopes).toEqual([]);
  });

  it("drops a body read an abort cut off without an error", async () => {
    const aborted = new Error("The operation was aborted.");
    aborted.name = "AbortError";
    const h = makeWire(async () => cutOff(aborted));
    await expect(h.wire.fetch({ url: "/list/", zone: "z" })).resolves.toMatchObject({
      status: "dropped",
      applied: false,
    });
    expect(h.dispatched.some((d) => d.event === "partial:error")).toBe(false);
  });

  it("reports an envelope the handler rejects as a parse error with its body", async () => {
    const dispatched: { event: string; detail: Record<string, unknown> }[] = [];
    const wire = new PlainWire({
      fetch: async () => envelopeResponse("{}"),
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      onEnvelope: () => {
        throw new TypeError("envelope without a version");
      },
      csrf: { current: () => undefined, ensure: async () => undefined },
    });
    await expect(wire.fetch({ url: "/list/", zone: "z" })).resolves.toMatchObject({
      status: "error",
      applied: false,
    });
    const errors = dispatched.filter((d) => d.event === "partial:error");
    expect(errors.map((d) => d.detail)).toEqual([
      { kind: "parse", body: "{}", error: expect.any(TypeError), zones: ["z"] },
    ]);
  });

  it("reports a parse-hook that throws as a parse error with the body", async () => {
    const h = makeWire(async () =>
      envelopeResponse("raw-body", { type: "text/vnd.next.stream+html" }),
    );
    h.wire.parseHook("text/vnd.next.stream+html", () => {
      throw new SyntaxError("bad frame");
    });
    await expect(h.wire.fetch({ url: "/list/", zone: "z" })).resolves.toMatchObject({
      status: "error",
      applied: false,
    });
    const err = h.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail).toMatchObject({ kind: "parse", body: "raw-body" });
    expect(h.envelopes).toEqual([]);
  });
});

describe("Wire non-envelope navigate-once", () => {
  function html(url: string): Response {
    return envelopeResponse("<html>login</html>", { type: "text/html", url });
  }

  // The page a navigation produced, a fresh runtime over the session the last one left.
  function landed(responder: Parameters<typeof makeWire>[0], from: Harness): Harness {
    return makeWire(responder, { session: from.session });
  }

  it("navigates on the first non-envelope and hands its address to the next page", async () => {
    const h = makeWire(async () => html("/login/"));
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(h.navigated).toEqual(["/login/"]);
    expect(h.session.get(LEFT)).toBe("1\n0\n/login/");
  });

  it("degrades to partial:error on the page a navigation to that address produced", async () => {
    const first = makeWire(async () => html("/login/"));
    await first.wire.fetch({ url: "/list/", zone: "z" });
    const h = landed(async () => html("/login/"), first);
    await h.wire.fetch({ url: "/list/", zone: "z" });
    await h.wire.fetch({ url: "/list/", zone: "other" });
    expect(h.navigated).toEqual([]);
    const errors = h.dispatched.filter((d) => d.event === "partial:error");
    expect(errors).toHaveLength(2);
    expect(errors[0]!.detail.kind).toBe("network");
    expect(errors[0]!.detail.error).toBeInstanceOf(Error);
  });

  it("stays put on every page a non-envelope that lasts keeps producing", async () => {
    const first = makeWire(async () => html("/login/"));
    await first.wire.fetch({ url: "/list/", zone: "z" });
    const second = landed(async () => html("/login/"), first);
    await second.wire.fetch({ url: "/list/", zone: "z" });
    const third = landed(async () => html("/login/"), second);
    await third.wire.fetch({ url: "/list/", zone: "z" });
    expect([first, second, third].map((h) => h.navigated.length)).toEqual([1, 0, 0]);
  });

  it("stops two pages whose zones send each to the other", async () => {
    let page = makeWire(async () => html("/b/"));
    const pages = [page];
    for (const next of ["/a/", "/b/"]) {
      await page.wire.fetch({ url: "/zone/", zone: "z" });
      page = landed(async () => html(next), page);
      pages.push(page);
    }
    await page.wire.fetch({ url: "/zone/", zone: "z" });
    expect(pages.map((h) => h.navigated.length)).toEqual([1, 1, 0]);
    const err = pages[2]!.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.kind).toBe("network");
  });

  it("stops a chain of leaves to an address that changes every time", async () => {
    let id = 0;
    const challenge = async () => html(`/challenge?id=${++id}`);
    let page = makeWire(challenge);
    const pages = [page];
    for (let hop = 0; hop < 2; hop++) {
      await page.wire.fetch({ url: "/zone/", zone: "z" });
      page = landed(challenge, page);
      pages.push(page);
    }
    await page.wire.fetch({ url: "/zone/", zone: "z" });
    expect(pages.map((h) => h.navigated.length)).toEqual([1, 1, 0]);
  });

  it("navigates for an unrelated non-envelope on the page a navigation produced", async () => {
    const first = makeWire(async () => html("/a/"));
    await first.wire.fetch({ url: "/a/", zone: "z" });
    const h = landed(async () => html("/b/?page=2"), first);
    await h.wire.fetch({ url: "/b/?page=2", zone: "list" });
    expect(h.navigated).toEqual(["/b/?page=2"]);
    expect(h.dispatched.filter((d) => d.event === "partial:error")).toEqual([]);
  });

  it("navigates again from a page the address spared, as that page hands on nothing", async () => {
    const first = makeWire(async () => html("/login/"));
    await first.wire.fetch({ url: "/list/", zone: "z" });
    const spared = landed(async () => envelopeResponse(ENVELOPE), first);
    expect(spared.session.get(LEFT)).toBe("");
    const later = landed(async () => html("/login/"), spared);
    await later.wire.fetch({ url: "/list/", zone: "z" });
    expect(later.navigated).toEqual(["/login/"]);
  });

  it.each([
    ["a correct envelope", () => envelopeResponse(ENVELOPE, { url: "/list/" })],
    [
      "a parse-hook envelope",
      () =>
        envelopeResponse("raw", { type: "text/vnd.next.stream+html", url: "/list/" }),
    ],
  ])(
    "leaves again for an address that answered %s in between",
    async (_name, healthy) => {
      const stale = () =>
        envelopeResponse("", { status: 409, type: "text/plain", url: "/list/" });
      const first = makeWire(async () => stale());
      await first.wire.fetch({ url: "/list/", zone: "z" });
      const replies = [stale, healthy, stale];
      const h = landed(async () => replies.shift()!(), first);
      h.wire.parseHook("text/vnd.next.stream+html", () => ({ version: "v1", ops: [] }));
      expect((await h.wire.fetch({ url: "/list/", zone: "z" })).status).toBe("error");
      expect(h.session.get(LEFT)).toBe("0\n0\n/list/");
      await h.wire.fetch({ url: "/list/", zone: "z" });
      expect(h.envelopes).toHaveLength(1);
      expect(h.session.get(LEFT)).toBe("0\n0");
      await h.wire.fetch({ url: "/list/", zone: "z" });
      expect(h.navigated).toEqual(["/list/"]);
    },
  );

  it("guards the redirect branch the same way", async () => {
    const redirected = async () =>
      envelopeResponse(ENVELOPE, { url: "/final/", redirected: true });
    const first = makeWire(redirected);
    await first.wire.fetch({ url: "/list/", zone: "z" });
    expect(first.navigated).toEqual(["/final/"]);
    const h = landed(redirected, first);
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(h.navigated).toEqual([]);
    const err = h.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.kind).toBe("network");
  });

  it("still errors on a mutating non-envelope with no redirect, nothing handed on", async () => {
    const h = makeWire(async () =>
      envelopeResponse("<html>denied</html>", {
        status: 403,
        type: "text/html",
        url: "/_next/form/u1/",
      }),
    );
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(h.navigated).toEqual([]);
    const err = h.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.kind).toBe("http");
    expect(h.session.get(LEFT)).toBe("");
  });

  it("hands the address it leaves for to the owner of the leaves as the cause", async () => {
    const h = makeWire(async () => html("/login/"));
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(h.navigated).toEqual(["/login/"]);
    expect(h.session.get(LEFT)).toBe("1\n0\n/login/");
  });
});

describe("Wire access refusals", () => {
  const LOGIN = "/accounts/login/?next=/orders/";

  function login(): Response {
    return envelopeResponse("<html>sign in</html>", {
      type: "text/html",
      url: LOGIN,
      redirected: true,
    });
  }

  function refusal(status: number, url: string): Response {
    return envelopeResponse(`<html>${status}</html>`, {
      status,
      type: "text/html",
      url,
    });
  }

  function errors(h: Harness) {
    return h.dispatched.filter((d) => d.event === "partial:error");
  }

  it("navigates a zone GET redirected to the login page there, reporting nothing", async () => {
    const h = makeWire(async () => login());
    await h.wire.fetch({ url: "/orders/", zone: "list" });
    expect(h.navigated).toEqual([LOGIN]);
    expect(h.envelopes).toEqual([]);
    expect(errors(h)).toEqual([]);
  });

  it.each([403, 404])(
    "reports a %i zone GET of the visitor and then navigates to the refused page",
    async (status) => {
      const log: unknown[] = [];
      const wire = new PlainWire({
        fetch: async () => refusal(status, "/orders/"),
        leaves: leavesOf({ navigate: (url) => log.push({ navigate: url }) }),
        dispatch: (event, detail) => log.push({ event, detail }),
        onEnvelope: async (raw) => {
          log.push({ applied: raw });
          return { envelope: raw as Envelope, ok: true };
        },
        csrf: { current: () => undefined, ensure: async () => undefined },
      });
      await wire.fetch({ url: "/orders/", zone: "list", turn: "zone" });
      expect(log.slice(1)).toEqual([
        {
          event: "partial:error",
          detail: {
            kind: "http",
            status,
            body: `<html>${status}</html>`,
            zones: ["list"],
          },
        },
        {
          event: "partial:settled",
          detail: { zones: ["list"], boundaries: [], status: "error" },
        },
        { navigate: "/orders/" },
      ]);
    },
  );

  it("navigates a refused zone GET to its own target when the response has no url", async () => {
    const h = makeWire(async () => refusal(403, ""));
    await expect(
      h.wire.fetch({ url: "/orders/", zone: "list", turn: "zone" }),
    ).resolves.toMatchObject({
      status: "error",
      error: { kind: "http", status: 403 },
    });
    expect(h.navigated).toEqual([`${location.origin}/orders/`]);
  });

  describe.each<[string, Partial<PartialRequest>, number[]]>([
    ["a script or a sentinel", {}, [400, 403, 404, 418, 429]],
    ["a poll", { background: true }, [400, 403, 404, 418, 429]],
    ["the visitor asked to stay", { turn: "zone", navigate: false }, [400, 403, 404]],
    ["the visitor", { turn: "zone" }, [429]],
  ])("of a zone GET of %s", (_name, intent, statuses) => {
    it.each(statuses)("reports a %i and leaves the page alone", async (status) => {
      const h = makeWire(async () => refusal(status, "/orders/"));
      const sent = h.wire.fetch({ url: "/orders/", zone: "list", ...intent });
      await expect(sent).resolves.toMatchObject({
        status: "error",
        error: { kind: "http", status },
      });
      expect(h.navigated).toEqual([]);
      expect(h.session.get(LEFT)).toBe("");
      expect(errors(h).map((d) => d.detail)).toEqual([
        { kind: "http", status, body: `<html>${status}</html>`, zones: ["list"] },
      ]);
    });
  });

  it.each([400, 403, 404, 418])(
    "loads the page for a %i to a zone GET of the visitor",
    async (status) => {
      const h = makeWire(async () => refusal(status, "/orders/"));
      const request = { url: "/orders/", zone: "list", turn: "zone" } as const;
      await expect(h.wire.fetch(request)).resolves.toMatchObject({
        status: "error",
        location: "/orders/",
      });
      expect(h.navigated).toEqual(["/orders/"]);
      expect(errors(h)).toHaveLength(1);
    },
  );

  it("frees the zone queue after a refusal, so the next GET runs", async () => {
    const h = makeWire(async () => refusal(403, "/orders/"));
    await h.wire.fetch({ url: "/orders/", zone: "list" });
    await h.wire.fetch({ url: "/orders/", zone: "list" });
    expect(h.calls).toHaveLength(2);
  });

  it("applies a refusal the server answers with an envelope", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE, { status: 403 }));
    await h.wire.fetch({ url: "/orders/", zone: "list" });
    expect(h.envelopes).toHaveLength(1);
    expect(h.navigated).toEqual([]);
    expect(errors(h)).toEqual([]);
  });

  it("navigates an action redirected to the login page there and frees the lock", async () => {
    const h = makeWire(async () => login());
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(h.navigated).toEqual([LOGIN]);
    expect(errors(h)).toEqual([]);
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(h.calls).toHaveLength(2);
  });

  it.each([403, 404])(
    "reports a %i action without navigating and frees the lock",
    async (status) => {
      const h = makeWire(async () => refusal(status, "/_next/form/u1/"));
      await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
      expect(h.navigated).toEqual([]);
      expect(h.envelopes).toEqual([]);
      expect(errors(h).map((d) => d.detail)).toEqual([
        { kind: "http", status, body: `<html>${status}</html>`, zones: [] },
      ]);
      await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
      expect(h.calls).toHaveLength(2);
    },
  );
});

describe("Wire mutation lock", () => {
  it("drops a second submit while busy: double click yields one fetch", async () => {
    let resolve!: (r: Response) => void;
    const h = makeWire(() => new Promise<Response>((r) => (resolve = r)));
    const first = h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    const second = h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    resolve(envelopeResponse(ENVELOPE));
    await Promise.all([first, second]);
    expect(h.calls).toHaveLength(1);
  });

  it("sends the submits of one action side by side when their keys differ", async () => {
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)));
    const row = (key: string) =>
      h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1", key });
    const sent = [row("a"), row("b"), row("a")];
    await vi.waitFor(() => expect(h.calls).toHaveLength(2));
    expect(h.wire.locked({ uid: "u1", key: "a" })).toBe(true);
    expect(h.wire.locked({ uid: "u1", key: "c" })).toBe(false);
    expect(h.wire.locked({ uid: "u1" })).toBe(false);
    expect(h.wire.locked({})).toBe(false);
    for (const reply of replies) reply(envelopeResponse(ENVELOPE));
    const outcomes = await Promise.all(sent);
    expect(outcomes.map((o) => o.status)).toEqual(["ok", "ok", "dropped"]);
    expect(h.wire.locked({ uid: "u1", key: "a" })).toBe(false);
  });

  it("sends one form on the page and in a layer side by side, each of them once", async () => {
    document.body.innerHTML = "<form></form>";
    const page = document.querySelector("form")!;
    const [lower, upper] = [1, 2].map((serial) =>
      layerDialog(serial, "<form></form>").querySelector("form")!,
    );
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)));
    const lock = { uid: "u1", key: "a" };
    const sent = [page, page, lower, lower].map((from) =>
      h.wire.fetch({ url: "/_next/form/u1/", method: "POST", ...lock, from }),
    );
    await vi.waitFor(() => expect(h.calls).toHaveLength(2));
    expect(
      [page, lower, upper].map((from) => h.wire.locked({ ...lock, from })),
    ).toEqual([true, true, false]);
    for (const reply of replies) reply(envelopeResponse(ENVELOPE));
    const outcomes = await Promise.all(sent);
    expect(outcomes.map((o) => o.status)).toEqual(["ok", "dropped", "ok", "dropped"]);
    expect(h.wire.locked({ ...lock, from: page })).toBe(false);
  });

  it("allows a fresh submit after the lock releases", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(h.calls).toHaveLength(2);
  });
});

describe("Wire outcomes", () => {
  const POST = { url: "/_next/form/u1/", method: "POST", uid: "u1" } as const;

  function pending() {
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)));
    const answer = async (body = ENVELOPE): Promise<void> => {
      replies.shift()!(envelopeResponse(body));
      for (let i = 0; i < 10; i += 1) await Promise.resolve();
    };
    return { h, answer };
  }

  function applying(applied: { ok: boolean; stale?: boolean }) {
    let active = true;
    const wire = new PlainWire({
      fetch: async () => envelopeResponse(ENVELOPE),
      dispatch: () => undefined,
      active: () => active,
      onEnvelope: async (raw) => {
        active = false;
        return { envelope: raw as Envelope, ...applied };
      },
      version: () => "v1",
      csrf: { current: () => undefined, ensure: async () => undefined },
    });
    return wire.fetch(POST);
  }

  it("reports an envelope applied while the runtime was replaced", async () => {
    await expect(applying({ ok: true })).resolves.toMatchObject({
      status: "ok",
      applied: true,
    });
  });

  it("reports an envelope the applier refused as stale as dropped", async () => {
    await expect(applying({ ok: false, stale: true })).resolves.toEqual({
      status: "dropped",
      applied: false,
    });
  });

  it("resolves an applied envelope as ok with the envelope", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    const outcome = await h.wire.fetch(POST);
    expect(outcome).toEqual({
      status: "ok",
      applied: true,
      envelope: JSON.parse(ENVELOPE),
      errors: undefined,
    });
  });

  it("resolves an invalid form with its field errors", async () => {
    const errors = { title: ["This field is required."] };
    const form = { uid: "u1", valid: false, errors };
    const body = JSON.stringify({ ops: [], form });
    const h = makeWire(async () => envelopeResponse(body), { applied: false });
    await expect(h.wire.fetch(POST)).resolves.toMatchObject({
      status: "invalid",
      applied: false,
      errors,
    });
  });

  it("resolves an envelope answered with a client error as an error", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE, { status: 422 }));
    await expect(h.wire.fetch({ ...POST, zone: "a, b" })).resolves.toMatchObject({
      status: "error",
      applied: true,
      envelope: JSON.parse(ENVELOPE),
      error: { kind: "http", status: 422, body: ENVELOPE, zones: ["a", "b"] },
    });
    expect(h.dispatched.some((d) => d.event === "partial:error")).toBe(false);
  });

  it("resolves a network failure with the error it fired", async () => {
    const h = makeWire(async () => {
      throw new TypeError("offline");
    });
    const outcome = await h.wire.fetch(POST);
    expect(outcome).toEqual({
      status: "error",
      applied: false,
      error: { kind: "network", error: expect.any(TypeError), zones: [] },
    });
    expect(h.dispatched.find((d) => d.event === "partial:error")!.detail).toBe(
      outcome.error,
    );
  });

  it("resolves a redirect the runtime follows as ok and not applied", async () => {
    const h = makeWire(async () =>
      envelopeResponse("", { type: "text/html", redirected: true, url: "/done/" }),
    );
    await expect(h.wire.fetch(POST)).resolves.toEqual({
      status: "ok",
      applied: false,
      leaving: true,
      location: "/done/",
    });
    expect(h.navigated).toEqual(["/done/"]);
  });

  it("resolves a redirect with its location when the request keeps the page", async () => {
    const urls = ["/c/?id=7", ""];
    const h = makeWire(async () =>
      envelopeResponse("", { type: "text/html", redirected: true, url: urls.shift()! }),
    );
    await expect(h.wire.fetch({ ...POST, navigate: false })).resolves.toEqual({
      status: "ok",
      applied: false,
      leaving: false,
      location: "/c/?id=7",
    });
    await expect(
      h.wire.fetch({ url: "/page/", navigate: false }),
    ).resolves.toMatchObject({
      leaving: false,
      location: `${location.origin}/page/`,
    });
    expect(h.navigated).toEqual([]);
  });

  it("resolves a deferred token the csrf chunk failed to load as an error", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      csrf: { header: "X-CSRFToken", url: "/csrf/" },
      ensure: async () => null,
    });
    await expect(h.wire.fetch(POST)).resolves.toEqual({
      status: "error",
      applied: false,
    });
    expect(h.calls).toEqual([]);
  });

  it("resolves a submit dropped by the lock as dropped", async () => {
    const { h, answer } = pending();
    const first = h.wire.fetch(POST);
    await expect(h.wire.fetch(POST)).resolves.toEqual({
      status: "dropped",
      applied: false,
    });
    await answer();
    await expect(first).resolves.toMatchObject({ status: "ok" });
    expect(h.calls).toHaveLength(1);
  });

  it("runs waiting submits in turn once the lock frees, each one sent", async () => {
    const { h, answer } = pending();
    const bodies = (): unknown[] => h.calls.map((call) => call.init.body);
    const first = h.wire.fetch({ ...POST, body: "a" });
    const second = h.wire.fetch({ ...POST, body: "b", wait: true });
    const third = h.wire.fetch({ ...POST, body: "c", wait: true });
    await answer();
    await expect(first).resolves.toMatchObject({ status: "ok" });
    expect(bodies()).toEqual(["a", "b"]);
    await answer();
    await expect(second).resolves.toMatchObject({ status: "ok", applied: true });
    expect(bodies()).toEqual(["a", "b", "c"]);
    await answer();
    await expect(third).resolves.toMatchObject({ status: "ok", applied: true });
    const free = h.wire.fetch(POST);
    await answer();
    await expect(free).resolves.toMatchObject({ status: "ok" });
  });

  it("drops the older waiters for a latest submit, the newest winning", async () => {
    const { h, answer } = pending();
    const bodies = (): unknown[] => h.calls.map((call) => call.init.body);
    const first = h.wire.fetch({ ...POST, body: "a" });
    const second = h.wire.fetch({ ...POST, body: "b", wait: "latest" });
    const third = h.wire.fetch({ ...POST, body: "c", wait: "latest" });
    await expect(second).resolves.toEqual({ status: "dropped", applied: false });
    expect(bodies()).toEqual(["a"]);
    await answer();
    await expect(first).resolves.toMatchObject({ status: "ok" });
    expect(bodies()).toEqual(["a", "c"]);
    await answer();
    await expect(third).resolves.toMatchObject({ status: "ok", applied: true });
    expect(bodies()).toEqual(["a", "c"]);
  });

  it("resolves an invalid header name as a network error", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    const outcome = await h.wire.fetch({
      url: "/p/",
      zone: "z",
      headers: { "bad header": "1" },
    });
    expect(outcome).toMatchObject({ status: "error", applied: false });
    expect(outcome.error).toMatchObject({ kind: "network" });
    expect(h.calls).toEqual([]);
  });

  it("drops the waiting submit on reset", async () => {
    const { h } = pending();
    void h.wire.fetch(POST);
    const waiting = h.wire.fetch({ ...POST, wait: true });
    h.wire._reset();
    await expect(waiting).resolves.toEqual({ status: "dropped", applied: false });
    expect(h.calls).toHaveLength(1);
  });

  it("resolves a GET a newer one superseded as dropped", async () => {
    const { h, answer } = pending();
    const first = h.wire.fetch({ url: "/p/", zone: "list" });
    const second = h.wire.fetch({ url: "/p/", zone: "list" });
    await answer();
    await answer();
    await expect(first).resolves.toEqual({ status: "dropped", applied: false });
    await expect(second).resolves.toMatchObject({ status: "ok" });
  });
});

describe("Wire safe-GET queue", () => {
  it("aborts the in-flight GET of the same page and zone (latest-wins)", async () => {
    const signals: AbortSignal[] = [];
    let resolveFirst!: (r: Response) => void;
    let n = 0;
    const h = makeWire((_url, init) => {
      signals.push(init.signal!);
      n += 1;
      if (n === 1) return new Promise<Response>((r) => (resolveFirst = r));
      return Promise.resolve(envelopeResponse(ENVELOPE));
    });
    const first = h.wire.fetch({ url: "/p/", zone: "list" });
    const second = h.wire.fetch({ url: "/p/", zone: "list" });
    expect(signals[0]!.aborted).toBe(true);
    resolveFirst(envelopeResponse(ENVELOPE));
    await Promise.all([first, second]);
    expect(h.envelopes).toHaveLength(1);
  });

  it("runs same-zone GETs for different pages independently", async () => {
    const signals: AbortSignal[] = [];
    let resolveFirst!: (r: Response) => void;
    let n = 0;
    const h = makeWire((_url, init) => {
      signals.push(init.signal!);
      n += 1;
      if (n === 1) return new Promise<Response>((r) => (resolveFirst = r));
      return Promise.resolve(envelopeResponse(ENVELOPE));
    });
    const first = h.wire.fetch({ url: "/p/", zone: "list", from: layerDialog(1) });
    const second = h.wire.fetch({ url: "/p/", zone: "list", from: layerDialog(2) });
    expect(signals[0]!.aborted).toBe(false);
    resolveFirst(envelopeResponse(ENVELOPE));
    await Promise.all([first, second]);
    expect(h.envelopes).toHaveLength(2);
  });

  it("a re-filtered GET of the same page supersedes across query strings", async () => {
    const signals: AbortSignal[] = [];
    let resolveFirst!: (r: Response) => void;
    let n = 0;
    const h = makeWire((_url, init) => {
      signals.push(init.signal!);
      n += 1;
      if (n === 1) return new Promise<Response>((r) => (resolveFirst = r));
      return Promise.resolve(envelopeResponse(ENVELOPE));
    });
    const first = h.wire.fetch({ url: "/p/?window=1h", zone: "totals" });
    const second = h.wire.fetch({ url: "/p/?window=6h", zone: "totals" });
    expect(signals[0]!.aborted).toBe(true);
    resolveFirst(envelopeResponse(ENVELOPE));
    await Promise.all([first, second]);
    expect(h.envelopes).toHaveLength(1);
  });

  it.each([
    ["a bare query", "?page=3"],
    ["a relative path", "./?page=3"],
    ["an absolute address", `${location.origin}/list/?page=3`],
  ])("supersedes the GET of one page spelled as %s", async (_name, spelled) => {
    window.history.replaceState(null, "", "/list/");
    const signals: AbortSignal[] = [];
    const h = makeWire((_url, init) => {
      signals.push(init.signal!);
      return signals.length === 1
        ? new Promise<Response>(() => undefined)
        : Promise.resolve(envelopeResponse(ENVELOPE));
    });
    const first = h.wire.fetch({ url: "/list/?page=2", zone: "list" });
    const second = h.wire.fetch({ url: spelled, zone: "list" });
    window.history.replaceState(null, "", "/");
    expect(signals[0]!.aborted).toBe(true);
    expect((await first).status).toBe("dropped");
    expect((await second).status).toBe("ok");
  });

  it("supersedes the GET of a zone whose element was replaced while it ran", async () => {
    document.body.innerHTML = '<div data-next-zone="list"></div>';
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)), {
      pages: { zone: zoneIn },
    });
    const first = h.wire.fetch({ url: "/p/?q=1", zone: "list" });
    document.body.innerHTML = '<div data-next-zone="list"></div>';
    const second = h.wire.fetch({ url: "/p/?q=2", zone: "list" });
    replies[1]!(envelopeResponse(ENVELOPE));
    expect((await second).status).toBe("ok");
    replies[0]!(envelopeResponse(ENVELOPE));
    expect((await first).status).toBe("dropped");
    expect(h.owners).toEqual(["/p/?q=2"]);
    expect(document.querySelector("[data-next-busy]")).toBeNull();
  });

  it.each([
    ["with no element to fill", ""],
    ["filling one element", '<div data-next-zone="list"></div>'],
  ])("supersedes a GET of another path %s", async (_name, html) => {
    document.body.innerHTML = html;
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)), {
      pages: { zone: zoneIn },
    });
    const first = h.wire.fetch({ url: "/x/", zone: "list" });
    const second = h.wire.fetch({ url: "/y/", zone: "list" });
    for (const reply of replies) reply(envelopeResponse(ENVELOPE));
    expect((await first).status).toBe("dropped");
    expect((await second).status).toBe("ok");
    expect(h.owners).toEqual(["/y/"]);
  });

  it("does not abort across different zones", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await Promise.all([
      h.wire.fetch({ url: "/a/", zone: "a" }),
      h.wire.fetch({ url: "/b/", zone: "b" }),
    ]);
    expect(h.envelopes).toHaveLength(2);
  });

  it("a mutating POST with a zone intent never joins the GET queue", async () => {
    const signals: (AbortSignal | undefined)[] = [];
    let resolveFirst!: (r: Response) => void;
    let n = 0;
    const h = makeWire((_url, init) => {
      signals.push(init.signal ?? undefined);
      n += 1;
      if (n === 1) return new Promise<Response>((r) => (resolveFirst = r));
      return Promise.resolve(envelopeResponse(ENVELOPE));
    });
    const inflight = h.wire.fetch({ url: "/p/", zone: "z" });
    await h.wire.fetch({ url: "/p/", method: "POST", uid: "u1", zone: "z" });
    expect(signals[0]!.aborted).toBe(false);
    resolveFirst(envelopeResponse(ENVELOPE));
    await inflight;
    expect(h.envelopes).toHaveLength(2);
  });

  it("keeps AbortError out of partial:error", async () => {
    let n = 0;
    const h = makeWire((_url, init) => {
      n += 1;
      if (n === 1) {
        return new Promise<Response>((_resolve, reject) => {
          init.signal!.addEventListener("abort", () => {
            const err = new Error("aborted");
            err.name = "AbortError";
            reject(err);
          });
        });
      }
      return Promise.resolve(envelopeResponse(ENVELOPE));
    });
    const first = h.wire.fetch({ url: "/p/", zone: "list" });
    const second = h.wire.fetch({ url: "/p/", zone: "list" });
    await Promise.all([first, second]);
    expect(h.dispatched.some((d) => d.event === "partial:error")).toBe(false);
  });
});

describe("Wire sweep", () => {
  function hanging(signals: AbortSignal[]) {
    return (_url: string, init: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        const signal = init.signal!;
        signals.push(signal);
        signal.addEventListener("abort", () => reject(signal.reason as Error));
      });
  }

  it("aborts a queued request once every element it fills left the document", async () => {
    document.body.innerHTML =
      '<div id="b" data-next-boundary="b"></div><div id="c" data-next-boundary="c"></div>';
    const gone = document.getElementById("b")!;
    const kept = document.getElementById("c")!;
    const signals: AbortSignal[] = [];
    const h = makeWire(hanging(signals));
    const first = h.wire.fetch({ url: "/p/", queue: "b", boundaries: [gone] });
    const second = h.wire.fetch({ url: "/p/", queue: "c", boundaries: [kept] });
    await vi.waitFor(() => expect(signals).toHaveLength(2));
    gone.remove();
    h.wire.order.sweep();
    await expect(first).resolves.toMatchObject({ status: "dropped" });
    expect(signals[1]!.aborted).toBe(false);
    kept.remove();
    h.wire.order.sweep();
    await expect(second).resolves.toMatchObject({ status: "dropped" });
    document.body.innerHTML = "";
  });

  it("aborts a request for a zone a navigation replaced on the page it stays on", async () => {
    document.body.innerHTML = '<i data-next-zone="a"></i>';
    const signals: AbortSignal[] = [];
    const h = makeWire(hanging(signals), { pages: { zone: zoneIn } });
    const pending = h.wire.fetch({ url: "/p/", zone: "a", from: document.body });
    document.body.innerHTML = '<i data-next-zone="a"></i>';
    h.wire.order.sweep();
    expect(signals[0]!.aborted).toBe(true);
    await expect(pending).resolves.toMatchObject({ status: "dropped" });
    document.body.innerHTML = "";
  });

  it("aborts the queued requests filling a root and spares the rest", async () => {
    document.body.innerHTML =
      '<dialog id="d"><div id="b" data-next-boundary="b"></div></dialog>' +
      '<div id="c" data-next-boundary="c"></div>';
    const inside = document.getElementById("b")!;
    const signals: AbortSignal[] = [];
    let answer!: (response: Response) => void;
    const h = makeWire((url, init) =>
      init.method === "POST"
        ? new Promise<Response>((resolve) => (answer = resolve))
        : hanging(signals)(url, init),
    );
    const filling = h.wire.fetch({ url: "/p/", queue: "b", boundaries: [inside] });
    const outside = h.wire.fetch({
      url: "/p/",
      queue: "c",
      boundaries: [document.getElementById("c")!],
    });
    const mutation = h.wire.fetch({
      url: "/_next/form/u/",
      method: "POST",
      uid: "u",
      boundaries: [inside],
    });
    await vi.waitFor(() => expect(signals).toHaveLength(2));
    await vi.waitFor(() => expect(answer).toBeDefined());
    h.wire.order.sweep(document.getElementById("d")!);
    await expect(filling).resolves.toMatchObject({ status: "dropped" });
    expect(signals[1]!.aborted).toBe(false);
    answer(envelopeResponse(ENVELOPE));
    await expect(mutation).resolves.toMatchObject({ status: "ok" });
    h.wire.order.abort("c");
    await outside;
    document.body.innerHTML = "";
  });

  it("leaves a queued request with no element to fill running", async () => {
    const signals: AbortSignal[] = [];
    const h = makeWire(hanging(signals));
    const pending = h.wire.fetch({ url: "/p/", zone: "missing" });
    await vi.waitFor(() => expect(signals).toHaveLength(1));
    h.wire.order.sweep();
    h.wire.order.sweep(document.body);
    expect(signals[0]!.aborted).toBe(false);
    h.wire._reset();
    await expect(pending).resolves.toMatchObject({ status: "dropped" });
  });

  it.each([
    ["ends a batch of its zones, one of them replaced", true, true],
    ["spares a batch with a zone of another page", false, false],
    ["spares a batch with a replaced zone of another page", false, true],
  ])("a swept root %s", async (_name, inside, replaced) => {
    const other = '<i data-next-zone="b"></i>';
    document.body.innerHTML = inside ? "" : other;
    const dialog = layerDialog(1, `<i data-next-zone="a"></i>${inside ? other : ""}`);
    const signals: AbortSignal[] = [];
    const h = makeWire(hanging(signals), { pages: { zone: zoneIn } });
    const batch = h.wire.fetch({ url: "/p/", zone: "a,b", from: dialog });
    if (replaced) {
      const next = document.createElement("i");
      next.setAttribute("data-next-zone", "b");
      document.querySelector('[data-next-zone="b"]')!.replaceWith(next);
    }
    h.wire.order.sweep(dialog);
    expect(signals[0]!.aborted).toBe(inside);
    h.wire._reset();
    await expect(batch).resolves.toMatchObject({ status: "dropped" });
    document.body.innerHTML = "";
  });
});

describe("Wire page threading", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("threads the fetched url as the owner of a safe zone GET", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/host/?q=1", zone: "list" });
    expect(h.owners).toEqual(["/host/?q=1"]);
  });

  it.each<[string, PartialRequest]>([
    ["a mutation", { url: "/_next/form/u1/", method: "POST", uid: "u1", zone: "z" }],
    [
      "an abortable validate POST",
      { url: "/f/", method: "POST", zone: "z", abortable: true },
    ],
    ["a zone-less GET", { url: "/list/" }],
  ])("%s that names no element applies with no page", async (_name, request) => {
    const showing = vi.fn<Pages["showing"]>(() => document.body);
    const h = makeWire(async () => envelopeResponse(ENVELOPE), { pages: { showing } });
    await h.wire.fetch(request);
    const { owner, page, pages } = h.options[0]!;
    expect([owner, page, pages.size]).toEqual([undefined, undefined, 0]);
    expect(showing).not.toHaveBeenCalled();
  });

  it("the parse-hook path threads the owner alongside the foreign envelope", async () => {
    const h = makeWire(async () =>
      envelopeResponse("raw", { type: "text/vnd.next.stream+html" }),
    );
    h.wire.parseHook("text/vnd.next.stream+html", () => ({ version: "v1", ops: [] }));
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(h.owners).toEqual(["/list/"]);
  });

  it.each<[string, PartialRequest, string]>([
    ["a mutation", { url: "/f/", method: "POST", uid: "u" }, "/item/1/"],
    ["a validation", { url: "/f/", method: "POST", abortable: true }, "/item/1/"],
    ["a zone GET", { url: "/item/1/?q=x", zone: "z" }, "/item/1/?q=x"],
  ])("%s belongs to the layer it was sent from", async (_name, request, owner) => {
    const dialog = layerDialog(1, "<b></b>");
    const from = dialog.querySelector("b")!;
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      pages: { pathFor: () => "/item/1/" },
    });
    await h.wire.fetch({ ...request, from });
    expect(h.options[0]!.page).toBe(dialog);
    expect(h.options[0]!.owner).toBe(owner);
  });

  it("reads the page of a request as it leaves, not as its answer lands", async () => {
    const dialog = layerDialog(1, '<b></b><i data-next-zone="z"></i>');
    const from = dialog.querySelector("b")!;
    let reply!: (r: Response) => void;
    let shown = "/item/1/";
    const h = makeWire(() => new Promise<Response>((r) => (reply = r)), {
      pages: { zone: zoneIn, pathFor: () => shown },
    });
    const sent = h.wire.fetch({
      url: "/f/",
      method: "POST",
      uid: "u",
      zone: "z",
      from,
    });
    shown = "/feed/";
    dialog.remove();
    reply(envelopeResponse(ENVELOPE));
    await sent;
    const { page, owner, pages } = h.options[0]!;
    expect([page, owner, pages.get("z")]).toEqual([dialog, "/item/1/", dialog]);
  });

  it.each([
    ["a GET with an address", undefined, document.body],
    ["a GET with an element", document.body, undefined],
  ])("%s names the page of a zone found nowhere", async (_name, from, page) => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      pages: { showing: () => document.body },
    });
    await h.wire.fetch({ url: "/p/", zone: "z", from });
    expect(h.options[0]!.page).toBe(document.body);
    expect(h.options[0]!.pages.get("z")).toBe(page);
  });

  it("hands the landing of an errand to the apply of its answer alone", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    const land = vi.fn();
    await h.wire.fetch({ url: "/p/", zone: "z" }, { land });
    await h.wire.fetch({ url: "/p/", zone: "z" });
    expect(h.options.map((seen) => seen.land)).toEqual([land, undefined]);
    expect(land).not.toHaveBeenCalled();
  });

  it.each([
    ["leaves the page", true, ["/login/"]],
    ["stays where the errand keeps the page", false, []],
  ])("%s for an answer from elsewhere, asked ahead", async (_name, go, loads) => {
    const h = makeWire(async () =>
      envelopeResponse("in", { type: "text/html", url: "/login/", redirected: true }),
    );
    const leaves = vi.fn(() => {
      expect(h.navigated).toEqual([]);
      return go;
    });
    const outcome = await h.wire.fetch(
      { url: "/p/", zone: "z", turn: "page" },
      { leaves },
    );
    expect(leaves).toHaveBeenCalledExactlyOnceWith("/login/");
    expect(h.navigated).toEqual(loads);
    expect([outcome.leaving, outcome.location]).toEqual([go, "/login/"]);
  });
});

describe("Wire abortable validation", () => {
  it("queues an abortable POST by zone without taking the mutation lock", async () => {
    const signals: AbortSignal[] = [];
    let resolveFirst!: (r: Response) => void;
    let n = 0;
    const h = makeWire((_url, init) => {
      signals.push(init.signal!);
      n += 1;
      if (n === 1) return new Promise<Response>((r) => (resolveFirst = r));
      return Promise.resolve(envelopeResponse(ENVELOPE));
    });
    const first = h.wire.fetch({
      url: "/f/",
      method: "POST",
      zone: "validate:u",
      abortable: true,
    });
    const second = h.wire.fetch({
      url: "/f/",
      method: "POST",
      zone: "validate:u",
      abortable: true,
    });
    expect(signals[0]!.aborted).toBe(true);
    resolveFirst(envelopeResponse(ENVELOPE));
    await Promise.all([first, second]);
    expect(h.envelopes).toHaveLength(1);
  });

  it.each([
    ["a string", (): string => "validate:u"],
    [
      "its form",
      (): Element => document.body.appendChild(document.createElement("form")),
    ],
  ])(
    "abort cancels a validation queued under %s and drops its late answer",
    async (_name, named) => {
      let resolveFirst!: (r: Response) => void;
      const h = makeWire(() => {
        return new Promise<Response>((r) => (resolveFirst = r));
      });
      const queue = named();
      const inflight = h.wire.fetch({
        url: "/f/",
        method: "POST",
        queue,
        abortable: true,
      });
      h.wire.order.abort(queue);
      expect(h.calls[0]!.init.signal!.aborted).toBe(true);
      resolveFirst(envelopeResponse(ENVELOPE));
      await inflight;
      expect(h.envelopes).toHaveLength(0);
    },
  );

  it.each([
    ["applies the answer of a validation whose form stays", false],
    ["drops the answer of a validation whose form left the document", true],
  ])("%s", async (_name, gone) => {
    let resolveFirst!: (r: Response) => void;
    const h = makeWire(() => new Promise<Response>((r) => (resolveFirst = r)));
    const queue = document.body.appendChild(document.createElement("form"));
    const sent = h.wire.fetch({ url: "/f/", method: "POST", queue, abortable: true });
    if (gone) queue.remove();
    resolveFirst(envelopeResponse(ENVELOPE));
    await expect(sent).resolves.toMatchObject({ status: gone ? "dropped" : "ok" });
    expect(h.envelopes).toHaveLength(gone ? 0 : 1);
  });

  it("runs the validations of two forms side by side", async () => {
    const h = makeWire(() => new Promise<Response>(() => undefined));
    const forms = [1, 2].map(() =>
      document.body.appendChild(document.createElement("form")),
    );
    for (const queue of [...forms, forms[1]!])
      void h.wire.fetch({ url: "/f/", method: "POST", queue, abortable: true });
    expect(h.calls.map(({ init }) => init.signal!.aborted)).toEqual([
      false,
      true,
      false,
    ]);
  });

  it("a GET on a named queue is aborted by that bare key", async () => {
    let signal: AbortSignal | undefined;
    const h = makeWire((_url, init) => {
      signal = init.signal ?? undefined;
      return new Promise<Response>(() => undefined);
    });
    void h.wire.fetch({ url: "/photos/1/", zone: "photo", queue: "layer:1" });
    h.wire.order.abort("layer:1");
    expect(signal?.aborted).toBe(true);
  });

  it("a named queue on a locked mutation joins no queue", async () => {
    let release: (r: Response) => void = () => undefined;
    const h = makeWire(() => new Promise<Response>((resolve) => (release = resolve)));
    const sent = h.wire.fetch({ url: "/f/", method: "POST", uid: "u", queue: "q" });
    await vi.waitFor(() => expect(h.calls).toHaveLength(1));
    h.wire.order.abort("q");
    expect(h.calls[0]!.init.signal?.aborted).toBe(false);
    release(envelopeResponse(ENVELOPE));
    await expect(sent).resolves.toMatchObject({ status: "ok" });
  });

  it("a mutation needing a deferred token that never comes is held back", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      csrf: { header: "X-CSRFToken", url: "/_next/csrf/" },
      ensure: async () => ({ header: "X-CSRFToken", url: "/_next/csrf/" }),
    });
    await h.wire.fetch({ url: "/f/", method: "POST", uid: "u" });
    expect(h.calls).toEqual([]);
    expect(h.dispatched[0]).toMatchObject({
      event: "partial:error",
      detail: { kind: "csrf", url: resolved("/f/") },
    });
  });

  it("a csrf chunk that failed to load is reported once, as the asset", async () => {
    document.head.innerHTML = "";
    const reported: Record<string, unknown>[] = [];
    const mint = lazyChunk<CsrfMint>(
      {
        fire: fireOf((_event, detail) => reported.push(detail)),
        nonce: undefined,
        context: () => ({ $chunks: { csrf: "/static/next/next.csrf.min.js" } }),
      },
      "csrf",
    );
    const csrf = createCsrf({ mint });
    csrf.set({ header: "X-CSRFToken", url: "/_next/csrf/" });
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      csrf: { header: "X-CSRFToken", url: "/_next/csrf/" },
      ensure: () => csrf.ensure(),
    });
    const sent = h.wire.fetch({ url: "/f/", method: "POST", uid: "u" });
    document.head.querySelector("script")!.dispatchEvent(new Event("error"));
    await sent;
    expect(h.calls).toEqual([]);
    expect(h.dispatched).toEqual([
      {
        event: "partial:settled",
        detail: { zones: [], boundaries: [], status: "error" },
      },
    ]);
    expect(reported).toEqual([expect.objectContaining({ kind: "asset" })]);
    // The lock is released, so the next submit tries again.
    void h.wire.fetch({ url: "/f/", method: "POST", uid: "u" });
    expect(document.head.querySelectorAll("script")).toHaveLength(1);
  });

  it("stamps the declared zone, not the queue key, on an abortable POST", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({
      url: "/f/",
      method: "POST",
      zone: "wizard",
      queue: "validate:u",
      abortable: true,
    });
    const headers = new Headers(h.calls[0]!.init.headers);
    expect(headers.get("X-Next-Zone")).toBe("wizard");
  });

  it("queues an abortable POST on its own key, not on the declared zone", async () => {
    const signals: AbortSignal[] = [];
    let resolveFirst!: (r: Response) => void;
    let n = 0;
    const h = makeWire((_url, init) => {
      signals.push(init.signal!);
      n += 1;
      if (n === 1) return new Promise<Response>((r) => (resolveFirst = r));
      return Promise.resolve(envelopeResponse(ENVELOPE));
    });
    const first = h.wire.fetch({
      url: "/f/",
      method: "POST",
      zone: "wizard",
      queue: "validate:u",
      abortable: true,
    });
    h.wire.order.abort("validate:u");
    resolveFirst(envelopeResponse(ENVELOPE));
    await first;
    expect(signals[0]!.aborted).toBe(true);
    expect(h.envelopes).toHaveLength(0);
  });

  it("abort on an idle zone is a no-op", () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    expect(() => h.wire.order.abort("nothing")).not.toThrow();
  });
});

describe("Wire queue pruning", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("drops the queue of a settled request", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/photos/1/", zone: "photo", queue: "layer:1" });
    const abort = vi.spyOn(AbortController.prototype, "abort");
    h.wire._reset();
    expect(abort).not.toHaveBeenCalled();
    expect(h.calls[0]!.init.signal!.aborted).toBe(false);
  });

  it("drops the queue abort cancels", () => {
    const h = makeWire(() => new Promise<Response>(() => undefined));
    void h.wire.fetch({ url: "/photos/1/", zone: "photo", queue: "layer:1" });
    h.wire.order.abort("layer:1");
    const abort = vi.spyOn(AbortController.prototype, "abort");
    h.wire._reset();
    expect(abort).not.toHaveBeenCalled();
  });

  it("drops the queue of a request its token wait held back", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      csrf: { header: "X-CSRFToken", url: "/_next/csrf/" },
      ensure: async () => undefined,
    });
    await h.wire.fetch({ url: "/f/", method: "POST", queue: "q", abortable: true });
    const abort = vi.spyOn(AbortController.prototype, "abort");
    h.wire._reset();
    expect(abort).not.toHaveBeenCalled();
  });

  it("drops a late answer of an aborted request once its key is reused", async () => {
    const pending: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => pending.push(r)));
    const first = h.wire.fetch({ url: "/f/", zone: "z", queue: "q" });
    h.wire.order.abort("q");
    const second = h.wire.fetch({ url: "/f/", zone: "z", queue: "q" });
    pending[0]!(envelopeResponse('{"version":"v1","ops":[{"op":"stale"}]}'));
    await first;
    pending[1]!(envelopeResponse(ENVELOPE));
    await second;
    expect(h.envelopes).toEqual([JSON.parse(ENVELOPE)]);
  });

  it("keeps the queue of a fresher request when a superseded one settles", async () => {
    const signals: AbortSignal[] = [];
    const pending: ((r: Response) => void)[] = [];
    const h = makeWire((_url, init) => {
      signals.push(init.signal!);
      return new Promise<Response>((r) => pending.push(r));
    });
    const first = h.wire.fetch({ url: "/f/", zone: "z", queue: "q" });
    void h.wire.fetch({ url: "/f/", zone: "z", queue: "q" });
    pending[0]!(envelopeResponse(ENVELOPE));
    await first;
    h.wire.order.abort("q");
    expect(signals[1]!.aborted).toBe(true);
  });
});

describe("Wire before-request", () => {
  it("emits partial:before-request with url, method, intent", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/list/", zone: "z" });
    const ev = h.dispatched.find((d) => d.event === "partial:before-request");
    expect(ev!.detail.url).toBe(resolved("/list/"));
    expect(ev!.detail.method).toBe("GET");
    expect(ev!.detail.kind).toBe("zone");
  });

  it("hands over the zones and boundaries on screen the request fills", async () => {
    document.body.innerHTML =
      '<p data-next-zone="a"></p><p data-next-zone="b"></p><p data-next-boundary="c"></p>';
    const [a, b, c] = document.querySelectorAll("p");
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      pages: { zone: zoneIn },
    });
    await h.wire.fetch({ url: "/list/", zone: "a, b,gone", boundaries: [c!] });
    const ev = h.dispatched.find((d) => d.event === "partial:before-request");
    expect(ev!.detail.targets).toEqual([c, a, b]);
  });

  it.each(["X-Next-Merge", "x-next-merge"])("names the merge of %s", async (name) => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    const headers = { [name]: "append" };
    await h.wire.fetch({ url: "/list/", zone: "z,z-more", headers });
    await h.wire.fetch({ url: "/list/", zone: "z" });
    const intents = h.dispatched
      .filter((d) => d.event === "partial:before-request")
      .map((d) => d.detail.intent);
    expect(intents).toEqual([{ zone: "z,z-more", merge: "append" }, { zone: "z" }]);
  });

  const POST = { url: "/p/", method: "POST" };
  it.each<[string, string, PartialRequest]>([
    ["a mutation", "action", { ...POST, uid: "u" }],
    ["a validation", "action", { ...POST, abortable: true, queue: "u", zone: "z" }],
    ["a GET of a zone", "zone", { url: "/p/", zone: "z" }],
    ["a component whose token travels in a body", "zone", part("POST")],
    ["a component whose token travels in a header", "zone", part("GET")],
  ])("names %s as %s", async (_name, kind, request) => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch(request);
    const ev = h.dispatched.find((d) => d.event === "partial:before-request");
    expect(ev!.detail.kind).toBe(kind);
  });
});

// The request of a component by either carrier of its token.
function part(method: string): PartialRequest {
  const el = document.createElement("div");
  return { url: "/p/", method, abortable: true, queue: "b", boundaries: [el] };
}

describe("kindOf", () => {
  const APPEND = { headers: { "x-next-merge": "append" } };
  it.each<[string, string, Omit<WireRequest, "url">]>([
    ["ask", "GET", { zone: "z" }],
    ["ask", "GET", {}],
    ["ask", "POST", { zone: "z", abortable: true }],
    ["quiet", "GET", { zone: "z", background: true }],
    ["rows", "GET", { zone: "z,z-more", ...APPEND }],
    ["rows", "GET", { zone: "z,z-more", background: true, ...APPEND }],
    ["part", "GET", { boundaries: [] }],
    ["part", "POST", { boundaries: [], abortable: true, queue: "b" }],
    ["check", "POST", { zone: "z", abortable: true, queue: "u" }],
    ["check", "POST", { abortable: true }],
    ["act", "POST", { zone: "z", queue: "q" }],
    ["act", "DELETE", { background: true }],
  ])("reads as %s a %s of %j", (kind, method, request) => {
    expect(kindOf(request, method)).toBe(kind);
  });
});

describe("Wire errands", () => {
  const DROPPED = { status: "dropped", applied: false };

  it("tells how a request ended while it still holds its zones", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    const heard: unknown[] = [];
    const url = resolved("/p/");
    const done: Errand["done"] = (verdict, at, zones) => {
      // One asked for by a listener yields, as the zones are not free yet.
      void h.wire.fetch({ url, zone: "a", background: true });
      heard.push([verdict, at > 0, zones]);
    };
    await h.wire.fetch({ url, zone: "a,b" }, { done });
    expect(heard).toEqual([["answer", true, ["a", "b"]]]);
    expect(h.calls).toHaveLength(1);
  });

  it("tells of one taken while it waited out an overload", async () => {
    const answers = [envelopeResponse("", { status: 503, type: "text/html" })];
    const h = makeWire(async () => answers.pop() ?? envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/p/", zone: "b" });
    const done = vi.fn();
    const request = { url: resolved("/p/"), zone: "a", background: true };
    const waiting = h.wire.fetch(request, { done });
    await h.wire.fetch({ url: "/p/?q=1", zone: "a" });
    await expect(waiting).resolves.toEqual(DROPPED);
    expect(done.mock.calls).toEqual([["silence", 0, []]]);
  });

  it("tells nothing of a request that yields", async () => {
    const h = makeWire(() => new Promise<Response>(() => undefined));
    void h.wire.fetch({ url: "/p/", zone: "a" });
    const done = vi.fn();
    const request = { url: resolved("/p/"), zone: "a", background: true };
    await expect(h.wire.fetch(request, { done })).resolves.toEqual(DROPPED);
    expect(done).not.toHaveBeenCalled();
  });

  it("drops the rows the page asks for no more", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    const still = vi.fn().mockReturnValueOnce(true).mockReturnValue(false);
    const request = { url: resolved("/p/?page=2"), zone: "a" };
    await expect(h.wire.fetch(request, { still })).resolves.toMatchObject(DROPPED);
    expect(h.calls).toHaveLength(1);
    expect(h.envelopes).toEqual([]);
  });
});

describe("Wire echo request id", () => {
  function withRemember(
    responder: (url: string, init: RequestInit) => Promise<Response>,
    tunnel?: WireDeps["tunnel"],
  ) {
    const remembered: string[] = [];
    const forgotten: string[] = [];
    const calls: { init: RequestInit }[] = [];
    const wire = new PlainWire({
      fetch: (url, init) => {
        calls.push({ init });
        return responder(url, init);
      },
      dispatch: () => undefined,
      onEnvelope: async (raw) => ({ envelope: raw as Envelope, ok: true }),
      csrf: createCsrf({ mint: chunkModules.csrf }),
      echo: {
        remember: (id) => void remembered.push(id),
        forget: (id) => void forgotten.push(id),
      },
      ...(tunnel !== undefined ? { tunnel } : {}),
    });
    return { wire, remembered, forgotten, calls };
  }

  function header(calls: { init: RequestInit }[], name: string): string | null {
    return new Headers(calls[0]!.init.headers).get(name);
  }

  it("stamps a request id on a mutation and reports it to the ring", async () => {
    const h = withRemember(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    const stamped = header(h.calls, HEADER_REQUEST_ID);
    expect(stamped).toBeDefined();
    expect(h.remembered).toEqual([stamped]);
    expect(h.forgotten).toEqual([]);
  });

  it("forgets the id of a mutation that failed on the network", async () => {
    const h = withRemember(() => Promise.reject(new TypeError("offline")));
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(h.forgotten).toEqual([header(h.calls, HEADER_REQUEST_ID)]);
  });

  it.each([
    [500, {}, 1],
    [502, {}, 1],
    [503, {}, 1],
    [504, {}, 1],
    [409, { "X-Next-Form": "running" }, 1],
    [500, { "X-Next-Form": "invalid" }, 0],
    [403, {}, 0],
    [429, {}, 0],
  ])(
    "forgets the id of a mutation answered %i with %j as it may have run, %i times",
    async (status, stamped, times) => {
      const h = withRemember(
        async () => new Response("", { status, headers: stamped as HeadersInit }),
      );
      await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
      expect(h.forgotten).toEqual(h.remembered.slice(0, times));
    },
  );

  it("forgets the id of a mutation whose answer cannot be read", async () => {
    const h = withRemember(async () => envelopeResponse('{"ops":'));
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(h.forgotten).toEqual(h.remembered);
  });

  it("forgets the id of a tunneled mutation that got no reply", async () => {
    const h = withRemember(
      async () => envelopeResponse(ENVELOPE),
      async () => ({ reason: "closed" }),
    );
    await h.wire.fetch({
      url: "/_next/form/u1/",
      method: "POST",
      uid: "u1",
      transport: "any",
    });
    expect(h.calls).toHaveLength(0);
    expect(h.remembered).toHaveLength(1);
    expect(h.forgotten).toEqual(h.remembered);
  });

  it("leaves a caller's own request id alone when the tunnel gets no reply", async () => {
    const h = withRemember(
      async () => envelopeResponse(ENVELOPE),
      async () => ({ reason: "closed" }),
    );
    await h.wire.fetch({
      url: "/_next/form/u1/",
      method: "POST",
      uid: "u1",
      transport: "any",
      headers: { [HEADER_REQUEST_ID]: "mine" },
    });
    expect(h.remembered).toEqual([]);
    expect(h.forgotten).toEqual([]);
  });

  it("forgets nothing for a safe GET that failed on the network", async () => {
    const h = withRemember(() => Promise.reject(new TypeError("offline")));
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(h.forgotten).toEqual([]);
  });

  it("does not stamp a request id on a safe GET", async () => {
    const h = withRemember(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/list/", zone: "z" });
    expect(header(h.calls, HEADER_REQUEST_ID)).toBeNull();
    expect(h.remembered).toEqual([]);
  });

  it("leaves an abortable validate POST out of the echo ring", async () => {
    const h = withRemember(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({
      url: "/_next/form/u1/",
      method: "POST",
      zone: "z",
      abortable: true,
    });
    expect(header(h.calls, HEADER_REQUEST_ID)).toBeNull();
    expect(h.remembered).toEqual([]);
  });

  it("keeps a caller-supplied request id over a fresh one", async () => {
    const h = withRemember(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({
      url: "/_next/form/u1/",
      method: "POST",
      uid: "u1",
      headers: { [HEADER_REQUEST_ID]: "given" },
    });
    expect(header(h.calls, HEADER_REQUEST_ID)).toBe("given");
    expect(h.remembered).toEqual([]);
  });

  it("sees a caller id written in another case as the same header", async () => {
    const h = withRemember(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({
      url: "/_next/form/u1/",
      method: "POST",
      uid: "u1",
      headers: { "x-next-request-id": "given" },
    });
    const sent = new Headers(h.calls[0]!.init.headers);
    expect(Array.from(sent).filter(([name]) => name === "x-next-request-id")).toEqual([
      ["x-next-request-id", "given"],
    ]);
    expect(h.remembered).toEqual([]);
  });
});

describe("Wire reset", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("aborts in-flight queues and clears state on _reset", async () => {
    const h = makeWire(() => new Promise<Response>(() => {}));
    void h.wire.fetch({ url: "/p1/", zone: "list" });
    h.wire._reset();
    const h2 = makeWire(async () => envelopeResponse(ENVELOPE));
    await h2.wire.fetch({ url: "/p2/", zone: "list" });
    expect(h2.envelopes).toHaveLength(1);
  });
});

describe("Wire same-origin targets", () => {
  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("GETs a page served under a double-slash path on its own origin", async () => {
    window.history.replaceState(
      null,
      "",
      `${location.origin}//attacker.example/x/?q=1`,
    );
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    const page = location.pathname + location.search;
    expect(page).toBe("//attacker.example/x/?q=1");
    await h.wire.fetch({ url: page, zone: "lazy" });
    expect(h.calls).toHaveLength(1);
    expect(h.calls[0]!.url).toBe(`${location.origin}//attacker.example/x/?q=1`);
    expect(new URL(h.calls[0]!.url).origin).toBe(location.origin);
    expect(h.calls[0]!.init.mode).toBe("same-origin");
    expect(h.owners).toEqual(["//attacker.example/x/?q=1"]);
  });

  it("navigates a double-slash page on its own origin when the response url is empty", async () => {
    window.history.replaceState(null, "", `${location.origin}//attacker.example/x/`);
    const h = makeWire(async () =>
      envelopeResponse("<html></html>", { type: "text/html", url: "" }),
    );
    await h.wire.fetch({ url: location.pathname + location.search, zone: "z" });
    expect(h.navigated).toEqual([`${location.origin}//attacker.example/x/`]);
  });

  it("sends a mutation same-origin too", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/_next/form/u/", method: "POST", uid: "u" });
    expect(h.calls[0]!.url).toBe(`${location.origin}/_next/form/u/`);
    expect(h.calls[0]!.init.mode).toBe("same-origin");
  });

  it("keeps a backslash path on the page's origin", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/\\attacker.example/x/", zone: "z" });
    expect(new URL(h.calls[0]!.url).origin).toBe(location.origin);
  });

  it.each([
    ["https://attacker.example/x/", "https://attacker.example/x/"],
    ["\\\\attacker.example/x/", `${location.protocol}//attacker.example/x/`],
    [" //attacker.example/x/", `${location.protocol}//attacker.example/x/`],
  ])("refuses %j without a request", async (url, refused) => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url, method: "POST", uid: "u", zone: "z" });
    expect(h.calls).toHaveLength(0);
    expect(h.envelopes).toHaveLength(0);
    const err = h.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.kind).toBe("network");
    expect(err!.detail.url).toBe(refused);
    expect(err!.detail.error).toEqual(new Error("cross-origin request refused"));
    expect(h.dispatched.some((d) => d.event === "partial:before-request")).toBe(false);
  });

  it.each(["http://[", "https://[::1"])(
    "refuses the unparsable %j as it refuses a foreign one",
    async (url) => {
      const h = makeWire(async () => envelopeResponse(ENVELOPE));
      const outcome = await h.wire.refuse({ url, zone: "z" });
      const error = {
        kind: "network",
        url,
        error: new Error("invalid URL"),
        zones: ["z"],
      };
      expect(outcome).toEqual({ status: "error", applied: false, error });
      expect(h.calls).toHaveLength(0);
      expect(h.dispatched).toEqual([
        { event: "partial:error", detail: error },
        {
          event: "partial:settled",
          detail: { zones: ["z"], boundaries: [], status: "error" },
        },
      ]);
    },
  );

  it("leaves the in-flight GET of a queue alive when a refused one names it", async () => {
    let release: (response: Response) => void = () => undefined;
    const h = makeWire(
      () =>
        new Promise<Response>((resolve) => {
          release = resolve;
        }),
    );
    const first = h.wire.fetch({ url: "/list/", zone: "list" });
    await h.wire.fetch({ url: "https://attacker.example/list/", zone: "list" });
    release(envelopeResponse(ENVELOPE));
    await first;
    expect(h.calls).toHaveLength(1);
    expect(h.calls[0]!.init.signal!.aborted).toBe(false);
    expect(h.envelopes).toHaveLength(1);
  });
});

describe("Wire and the leaves of the page", () => {
  const POST = { method: "POST" } as const;
  const LOGIN = "/login/?next=/x/";

  afterEach(() => {
    document.body.innerHTML = "";
    document.documentElement.removeAttribute("data-next-navigating");
  });

  function redirected(url: string): Response {
    return envelopeResponse("", { type: "text/html", redirected: true, url });
  }

  // What a browser answers for a redirect it was told not to follow.
  function opaque(): Response {
    const response = new Response(null);
    Object.defineProperties(response, {
      type: { value: "opaqueredirect" },
      status: { value: 0 },
      url: { value: `${location.origin}/p/` },
    });
    return response;
  }

  function patches(ops: unknown[], headers: Record<string, string> = {}): Response {
    const response = envelopeResponse(JSON.stringify({ version: "v1", ops }));
    for (const [name, value] of Object.entries(headers))
      response.headers.set(name, value);
    return response;
  }

  const visit = (href: string, extra: Record<string, unknown> = {}) => ({
    op: "visit",
    href,
    ...extra,
  });

  const CLEAR = { "X-Next-Router": "clear" };

  // A page whose answers a case gives in the order it likes, over the real owner.
  function page(session = memorySession()) {
    const loads: string[] = [];
    const errors: Record<string, unknown>[] = [];
    const inits: RequestInit[] = [];
    const heard: string[] = [];
    const replies = new Map<string, (response: Response) => void>();
    const leaves = leavesOf({
      navigate: (href) => loads.push(href),
      reload: () => loads.push("reload"),
      session,
      timeout: () => 0,
    });
    const wire = new PlainWire({
      fetch: (url, init) => {
        inits.push(init);
        return new Promise((resolve) => replies.set(new URL(url).pathname, resolve));
      },
      leaves,
      mutation: (act) => {
        heard.push(act ? "action" : "background");
        return ({ status }) => heard.push(`${status} ${loads.length}`);
      },
      dispatch: (event, detail) => {
        if (event === "partial:error") errors.push(detail);
      },
      onEnvelope: (raw, seen) => {
        const envelope = raw as Envelope;
        for (const op of envelope.ops as { op: string; href: string }[])
          if (op.op === "visit") seen.visit(op.href, "refused" in op);
        return Promise.resolve({ envelope, ok: true });
      },
      csrf: { current: () => undefined, ensure: async () => undefined },
    });
    const send = (url: string, request: Partial<PartialRequest> = POST) =>
      wire.fetch({ url, ...request });
    const reply = async (url: string, response: Response): Promise<void> => {
      replies.get(url)!(response);
      for (let i = 0; i < 20; i += 1) await Promise.resolve();
    };
    return { wire, leaves, loads, errors, inits, heard, send, reply, session };
  }

  const boundary = (): Element => {
    document.body.innerHTML = '<div data-next-boundary="b1"></div>';
    return document.querySelector("[data-next-boundary]")!;
  };

  it("follows a redirect of a zone, a validation and a mutation, never of a boundary", () => {
    const h = page();
    const boundaries = [boundary()];
    void h.send("/zone/", { zone: "z" });
    void h.send("/valid/", { ...POST, abortable: true });
    void h.send("/act/");
    void h.send("/get/", { boundaries });
    void h.send("/body/", { ...POST, abortable: true, boundaries });
    expect(h.inits.map(({ redirect }) => redirect)).toEqual([
      undefined,
      undefined,
      undefined,
      "manual",
      "manual",
    ]);
  });

  it("loads the page again for a boundary redirected elsewhere, its target unknown", async () => {
    const h = page();
    const sent = h.send("/p/", { boundaries: [boundary()] });
    await h.reply("/p/", opaque());
    const left = { status: "ok", applied: false, leaving: true };
    await expect(sent).resolves.toEqual(left);
    expect(h.loads).toEqual(["reload"]);
    expect(h.session.get(LEFT)).toBe(`1\n0\n${document.URL}`);
    const again = page(h.session);
    const looped = again.send("/p/", { boundaries: [boundary()] });
    await again.reply("/p/", opaque());
    await expect(looped).resolves.toMatchObject({ status: "error", leaving: false });
    expect([again.loads, again.errors.length]).toEqual([[], 1]);
  });

  it("keeps the page for a redirected boundary asked to stay, naming no address", async () => {
    const h = page();
    const sent = h.send("/p/", { boundaries: [boundary()], navigate: false });
    await h.reply("/p/", opaque());
    const kept = { status: "ok", applied: false, leaving: false };
    await expect(sent).resolves.toEqual(kept);
    expect(h.loads).toEqual([]);
  });

  it("answers a safe request whose leave waits for an action as dropped", async () => {
    const h = page();
    void h.send("/act/");
    const polled = h.send("/zone/", { zone: "z" });
    await h.reply("/zone/", redirected("/login/"));
    await expect(polled).resolves.toEqual({
      status: "dropped",
      applied: false,
      leaving: true,
      location: "/login/",
      zones: ["z"],
    });
    expect(h.loads).toEqual([]);
    await h.reply("/act/", patches([]));
    expect(h.loads).toEqual(["/login/"]);
  });

  it("names where an answer sent the visitor, through a redirect and a visit", async () => {
    const h = page();
    const outcomes = [h.send("/a/"), h.send("/b/")];
    await h.reply("/a/", redirected("/done/"));
    await h.reply("/b/", patches([visit("/board/")]));
    const [first, second] = await Promise.all(outcomes);
    const left = { status: "ok", leaving: true };
    expect(first).toEqual({ ...left, applied: false, location: "/done/" });
    expect(second).toMatchObject({ ...left, applied: true, location: "/board/" });
    expect(h.loads).toEqual(["/board/"]);
  });

  it("keeps the page for a visit of a request asked to stay", async () => {
    const h = page();
    const sent = h.send("/a/", { ...POST, navigate: false });
    await h.reply("/a/", patches([visit("/board/?created=9")]));
    await expect(sent).resolves.toMatchObject({
      status: "ok",
      leaving: false,
      location: "/board/?created=9",
    });
    expect(h.loads).toEqual([]);
  });

  it.each([
    ["visits", () => patches([visit("/a/")])],
    ["is redirected", () => redirected("/a/")],
  ])("lets an older mutation that %s wait for the newer one", async (_name, answer) => {
    const h = page();
    void h.send("/old/");
    void h.send("/new/");
    await h.reply("/old/", answer());
    expect(h.loads).toEqual([]);
    expect(document.documentElement.hasAttribute("data-next-navigating")).toBe(true);
    await h.reply("/new/", patches([]));
    expect(h.loads).toEqual(["/a/"]);
  });

  it("leaves for the newer mutation alone when both ask to", async () => {
    const h = page();
    void h.send("/old/");
    void h.send("/new/");
    await h.reply("/old/", redirected("/a/"));
    await h.reply("/new/", patches([visit("/b/")]));
    expect(h.loads).toEqual(["/b/"]);
  });

  it("waits for no newer mutation once the answer ends the session", async () => {
    const h = page();
    void h.send("/out/");
    void h.send("/new/");
    await h.reply("/out/", patches([visit("/login/")], CLEAR));
    expect(h.loads).toEqual(["/login/"]);
  });

  it.each(["url", "layer.open"])(
    "drops the leave of an older mutation once a newer one moved the page by %s",
    async (op) => {
      const h = page();
      void h.send("/old/");
      void h.send("/new/");
      await h.reply("/old/", patches([visit("/a/")]));
      await h.reply("/new/", patches([{ op }]));
      expect(h.loads).toEqual([]);
    },
  );

  it.each([
    ["with a visit", [visit("/login/")]],
    ["with no visit", []],
  ])("reloads a page moved since the session ended %s", async (_name, ops) => {
    const h = page();
    void h.send("/out/");
    const newer = h.leaves.act();
    newer.land();
    newer.end();
    await h.reply("/out/", patches(ops, CLEAR));
    expect(h.loads).toEqual(["reload"]);
  });

  it("tells the caches of an outcome before the leave it waited for goes on", async () => {
    const h = page();
    void h.send("/old/");
    void h.send("/new/");
    await h.reply("/old/", patches([visit("/a/")]));
    await h.reply("/new/", patches([]));
    expect(h.heard).toEqual(["action", "action", "ok 0", "ok 0"]);
    expect(h.loads).toEqual(["/a/"]);
  });

  it("tells the caches of no request that changes nothing", async () => {
    const h = page();
    void h.send("/zone/", { zone: "z" });
    void h.send("/valid/", { ...POST, abortable: true });
    void h.send("/body/", { ...POST, abortable: true, boundaries: [boundary()] });
    expect(h.heard).toEqual([]);
  });

  it("takes no turn for a background mutation, whose leave the page owes", async () => {
    const h = page();
    void h.send("/act/");
    const saved = h.send("/save/", { ...POST, background: true });
    await h.reply("/save/", redirected("/login/"));
    await expect(saved).resolves.toEqual({
      status: "ok",
      applied: false,
      leaving: true,
      location: "/login/",
    });
    expect(h.heard).toEqual(["action", "background", "ok 0"]);
    expect(h.loads).toEqual([]);
    await h.reply("/act/", patches([visit("/board/")]));
    expect(h.loads).toEqual(["/board/"]);
  });

  it("reloads for a socket that keeps a background mutation to HTTP", async () => {
    const reload = vi.fn();
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      tunnel: async () => ({ reason: "http_only" }),
      reload,
    });
    const request = { ...POST, url: "/save/", transport: "any" } as const;
    await h.wire.fetch({ ...request, background: true });
    expect(reload).toHaveBeenCalledTimes(1);
  });

  describe("a GET the visitor asked for", () => {
    const LAYER = { zone: "z", turn: "page" } as const;
    const FILTER = { zone: "z", turn: "zone" } as const;
    const away = () => redirected(LOGIN);

    it.each<[string, Partial<PartialRequest>, () => Response, string]>([
      ["a login redirect", LAYER, away, LOGIN],
      ["a filter sent to the login", FILTER, away, LOGIN],
      ["a visit", LAYER, () => patches([visit("/done/")]), "/done/"],
      ["markup of no envelope", LAYER, () => redirected("/p/"), "/p/"],
    ])(
      "leaves for %s over a download under way",
      async (_name, request, reply, href) => {
        const h = page();
        h.leaves.leave("/export");
        const sent = h.send("/p/", request);
        await h.reply("/p/", reply());
        await expect(sent).resolves.toMatchObject({ location: href });
        expect(h.loads).toEqual(["/export", href]);
      },
    );

    it("loads the page of another release at once", async () => {
      const h = page();
      h.leaves.leave("/export");
      const sent = h.send("/p/", LAYER);
      await h.reply("/p/", new Response(null, { status: 409 }));
      await expect(sent).resolves.toMatchObject({ status: "dropped" });
      expect(h.loads).toHaveLength(2);
    });

    it("loads the page again for a boundary it reloads, redirected elsewhere", async () => {
      const h = page();
      h.leaves.leave("/export");
      void h.send("/p/", { boundaries: [boundary()], turn: "zone" });
      await h.reply("/p/", opaque());
      expect(h.loads).toEqual(["/export", "reload"]);
    });

    it("yields to the leave of the session that ended", async () => {
      const h = page();
      void h.send("/out/");
      const sent = h.send("/p/", LAYER);
      await h.reply("/p/", away());
      await expect(sent).resolves.toMatchObject({ status: "dropped" });
      await h.reply("/out/", patches([visit("/login/")], CLEAR));
      expect(h.loads).toEqual(["/login/"]);
    });

    it("stays put on the page its redirect led to, reporting it", async () => {
      const first = page();
      void first.send("/p/", LAYER);
      await first.reply("/p/", away());
      const login = page(first.session);
      void login.send("/p/", LAYER);
      await login.reply("/p/", away());
      expect(login.loads).toEqual([]);
      expect(login.errors).toEqual([expect.objectContaining({ kind: "network" })]);
    });

    it.each([
      ["a layer keeps the page", LAYER, []],
      ["a filter gives way", FILTER, ["/done/"]],
    ])("%s to the redirect of an older form", async (_name, request, loads) => {
      const h = page();
      void h.send("/a/");
      void h.send("/p/", request);
      await h.reply("/a/", patches([visit("/done/")]));
      expect(h.loads).toEqual([]);
      await h.reply("/p/", patches([]));
      expect(h.loads).toEqual(loads);
    });

    it("is no mutation, whatever turn it takes", async () => {
      const h = page();
      void h.send("/p/", LAYER);
      await h.reply("/p/", patches([]));
      expect(h.heard).toEqual([]);
    });
  });

  it("hands the load of another release to a GET of the visitor alone", async () => {
    const seen: unknown[] = [];
    const wire = new PlainWire({
      fetch: () => Promise.resolve(patches([])),
      dispatch: () => undefined,
      onEnvelope: (raw, { load }) => {
        seen.push(typeof load);
        return Promise.resolve({ envelope: raw as Envelope, ok: true });
      },
      csrf: { current: () => undefined, ensure: async () => undefined },
    });
    await wire.fetch({ url: "/a/", turn: "zone" });
    await wire.fetch({ url: "/a/" });
    await wire.fetch({ url: "/a/", ...POST });
    expect(seen).toEqual(["function", "undefined", "undefined"]);
  });

  describe("a visit the server marks refused", () => {
    const refusal = () => patches([visit(LOGIN, { refused: true })]);

    it("fails the mutation with where it was sent and reports no error", async () => {
      const h = page();
      const sent = h.send("/a/");
      await h.reply("/a/", refusal());
      const outcome = await sent;
      expect(outcome).toMatchObject({
        status: "error",
        applied: true,
        location: LOGIN,
      });
      expect(outcome.error).toBeUndefined();
      expect([h.loads, h.errors]).toEqual([[LOGIN], []]);
    });

    it("never overtakes the leave of an older action under way", async () => {
      const h = page();
      void h.send("/out/");
      await h.reply("/out/", patches([visit("/login/")], CLEAR));
      void h.send("/save/");
      await h.reply("/save/", refusal());
      expect(h.loads).toEqual(["/login/"]);
    });

    it("waits for the actions open, dropped once one of them moved the page", async () => {
      const h = page();
      void h.send("/save/");
      const newer = h.leaves.act();
      await h.reply("/save/", refusal());
      expect(h.loads).toEqual([]);
      newer.land();
      newer.end();
      expect(h.loads).toEqual([]);
    });

    it("goes at once over a download and over a poll that waits for it", async () => {
      const h = page();
      h.leaves.leave("/export");
      void h.send("/zone/", { zone: "z" });
      await h.reply("/zone/", redirected("/login/?next=/poll/"));
      expect(h.loads).toEqual(["/export"]);
      void h.send("/save/");
      await h.reply("/save/", refusal());
      expect(h.loads).toEqual(["/export", LOGIN]);
    });

    it("leaves the page to the sign out that answers after it", async () => {
      const h = page();
      void h.send("/out/");
      void h.send("/save/");
      await h.reply("/save/", refusal());
      expect(h.loads).toEqual([]);
      await h.reply("/out/", patches([visit("/login/")], CLEAR));
      expect(h.loads).toEqual(["/login/"]);
    });

    it("waits for any leave when no visitor started the mutation", async () => {
      const h = page();
      h.leaves.leave("/export");
      void h.send("/save/", { ...POST, background: true });
      await h.reply("/save/", refusal());
      expect(h.loads).toEqual(["/export"]);
    });

    it("takes nobody from a page a later action moved to before it answered", async () => {
      const h = page();
      const sent = h.send("/save/");
      const newer = h.leaves.act();
      newer.land();
      newer.end();
      await h.reply("/save/", refusal());
      await expect(sent).resolves.toMatchObject({ status: "error", location: LOGIN });
      expect([h.loads, h.errors]).toEqual([[], []]);
    });

    it("counts its mutation as one that asked to leave, unless told to stay", async () => {
      const h = page();
      const acts = vi.spyOn(h.leaves, "act");
      void h.send("/a/");
      await h.reply("/a/", refusal());
      const kept = h.send("/b/", { ...POST, navigate: false });
      await h.reply("/b/", refusal());
      expect(acts.mock.results.map(({ value }) => value.left)).toEqual([
        true,
        undefined,
      ]);
      await expect(kept).resolves.toMatchObject({ status: "error", location: LOGIN });
      expect(h.loads).toEqual([LOGIN]);
    });

    it("stays put on the page an earlier refusal led to, reporting it", async () => {
      const first = page();
      void first.send("/a/");
      await first.reply("/a/", refusal());
      const login = page(first.session);
      void login.send("/a/");
      await login.reply("/a/", refusal());
      expect(login.loads).toEqual([]);
      expect(login.errors).toEqual([expect.objectContaining({ kind: "network" })]);
    });
  });

  describe("tells whether the page is leaving", () => {
    const refused = () => new Response("no", { status: 403 });
    const GET = { zone: "z", turn: "page" } as const;

    it.each<[string, Partial<PartialRequest>, () => Response]>([
      ["a 409", GET, () => new Response(null, { status: 409 })],
      ["a refusal", GET, refused],
      ["a login redirect", GET, () => redirected(LOGIN)],
      ["a visit", GET, () => patches([visit(LOGIN)])],
      ["a refused action", POST, () => patches([visit(LOGIN, { refused: true })])],
    ])("for %s, here and on the page it led to", async (_name, request, reply) => {
      const first = page();
      const left = first.send("/p/", request);
      await first.reply("/p/", reply());
      const looped = page(first.session);
      const kept = looped.send("/p/", request);
      await looped.reply("/p/", reply());
      expect([(await left).leaving, (await kept).leaving]).toEqual([true, false]);
      expect((await kept).location).toBe((await left).location);
      expect([first.loads.length, looped.loads.length]).toEqual([1, 0]);
    });

    it.each<[string, Partial<PartialRequest>, () => Response]>([
      ["an action that leaves", POST, () => redirected("/done/")],
      ["a GET that is refused", GET, refused],
    ])("false for %s once a later one moved it", async (_name, request, reply) => {
      const h = page();
      const sent = h.send("/p/", request);
      const newer = h.leaves.act();
      newer.land();
      newer.end();
      await h.reply("/p/", reply());
      expect((await sent).leaving).toBe(false);
      expect(h.loads).toEqual([]);
    });

    it.each<[string, () => Response]>([
      ["a refusal", refused],
      ["a login redirect", () => redirected(LOGIN)],
      ["a visit", () => patches([visit(LOGIN)])],
    ])("false for %s of a GET told to keep the page", async (_name, reply) => {
      const h = page();
      const sent = h.send("/p/", { ...GET, navigate: false });
      await h.reply("/p/", reply());
      const { leaving, location } = await sent;
      expect([leaving, typeof location, h.loads]).toEqual([false, "string", []]);
    });

    it("false over a store that keeps nothing", async () => {
      const h = page({ get: () => null, set: () => undefined });
      const sent = h.send("/p/", GET);
      await h.reply("/p/", new Response(null, { status: 409 }));
      expect((await sent).leaving).toBe(false);
      expect(h.loads).toEqual([]);
    });

    it("not at all for an answer that asks for no leave", async () => {
      const h = page();
      const sent = h.send("/p/", GET);
      await h.reply("/p/", patches([]));
      expect((await sent).leaving).toBeUndefined();
    });
  });
});

describe("Wire WebSocket tunnel", () => {
  const post: PartialRequest = {
    url: "/_next/form/u1/",
    method: "POST",
    uid: "u1",
    transport: "any",
    body: "a=1",
  };

  it("navigates a redirect of the socket by the address the transport names", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      tunnel: async () => ({
        response: new Response("", { status: 200 }),
        url: "https://example.test/done/",
        redirected: true,
      }),
    });
    await h.wire.fetch(post);
    expect(h.navigated).toEqual(["https://example.test/done/"]);
    expect(h.calls).toEqual([]);
  });

  it("sends a marked POST through the socket instead of fetch", async () => {
    const tunnel = vi.fn<NonNullable<WireDeps["tunnel"]>>(async () =>
      replied(envelopeResponse(ENVELOPE)),
    );
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      tunnel,
      csrf: { header: "X-CSRFToken", token: "tok" },
    });
    await h.wire.fetch(post);
    expect(h.calls).toHaveLength(0);
    expect(h.envelopes).toHaveLength(1);
    const [target, init, header] = tunnel.mock.calls[0]!;
    expect(target).toBe(`${location.origin}/_next/form/u1/`);
    expect(header).toBe("X-CSRFToken");
    expect(init.method).toBe("POST");
    expect(init.body).toBe("a=1");
    const headers = new Headers(init.headers);
    expect(headers.get("X-CSRFToken")).toBe("tok");
    expect(headers.get(HEADER_REQUEST_ID)).toMatch(/.+/);
  });

  it("sends an action of a script under the number the script names", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    const body = new FormData();
    body.set("_next_form_number", "named-by-the-script");
    const sent: unknown[] = [];
    for (let press = 0; press < 2; press++) {
      await h.wire.fetch({ ...post, body });
      sent.push(body.get("_next_form_number"));
    }
    expect(h.calls).toHaveLength(2);
    expect(sent).toEqual(["named-by-the-script", "named-by-the-script"]);
  });

  it("sends a form the socket hands back under the number the socket had", async () => {
    const runs: unknown[] = [];
    const take = ({ body }: RequestInit): void =>
      void runs.push((body as FormData).get("_next_form_number"));
    const h = makeWire(
      async (_url, init) => {
        take(init);
        return envelopeResponse(ENVELOPE);
      },
      {
        tunnel: async (_target, init) => {
          take(init);
          return undefined;
        },
      },
    );
    const body = new FormData();
    body.set("_next_form_number", "");
    await h.wire.fetch({ ...post, body, form: "u1" });
    expect(runs).toEqual([expect.stringMatching(/^[0-9-]{16,}$/), runs[0]]);
  });

  it.each([
    ["an envelope", () => envelopeResponse(ENVELOPE)],
    ["a refusal", () => envelopeResponse("denied", { status: 403, type: "text/html" })],
    [
      "a redirect",
      () => envelopeResponse("<p>", { type: "text/html", redirected: true }),
    ],
    ["a server error", () => envelopeResponse("boom", { status: 500 })],
    ["a malformed envelope", () => envelopeResponse("{")],
  ])("applies %s from the socket as it applies the fetched one", async (_, reply) => {
    const fetched = makeWire(async () => reply());
    const tunneled = makeWire(async () => reply(), {
      tunnel: async () => replied(reply()),
    });
    await fetched.wire.fetch({ ...post, transport: "http" });
    await tunneled.wire.fetch(post);
    expect(tunneled.calls).toHaveLength(0);
    expect(tunneled.envelopes).toEqual(fetched.envelopes);
    expect(tunneled.navigated).toEqual(fetched.navigated);
    expect(tunneled.dispatched).toEqual(fetched.dispatched);
  });

  const unmarked: PartialRequest = { url: post.url, method: "POST", body: "a=1" };
  it.each<[string, PartialRequest]>([
    ["an unmarked POST", unmarked],
    ["a marked GET", { url: "/list/", transport: "any" }],
    ["a POST marked for HTTP", { ...post, transport: "http" }],
  ])("keeps %s on fetch", async (_, request) => {
    const tunnel = vi.fn(async () => replied(envelopeResponse(ENVELOPE)));
    const h = makeWire(async () => envelopeResponse(ENVELOPE), { tunnel });
    await h.wire.fetch(request);
    expect(tunnel).not.toHaveBeenCalled();
    expect(h.calls).toHaveLength(1);
  });

  it("fetches a marked POST when no socket transport is wired", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch(post);
    expect(h.calls).toHaveLength(1);
  });

  it("falls back to fetch when the request cannot ride the socket", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      tunnel: () => undefined,
    });
    await h.wire.fetch(post);
    expect(h.calls).toHaveLength(1);
    expect(h.envelopes).toHaveLength(1);
  });

  it("reports a mutation whose socket closed before the reply and does not resend", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      tunnel: async () => ({ reason: "closed" }),
    });
    await h.wire.fetch(post);
    expect(h.calls).toHaveLength(0);
    expect(h.dispatched.filter((d) => d.event === "partial:error")).toEqual([
      {
        event: "partial:error",
        detail: {
          kind: "undelivered",
          url: resolved(post.url),
          reason: "closed",
          zones: [],
        },
      },
    ]);
    await h.wire.fetch(post);
    expect(
      h.dispatched.filter((d) => d.event === "partial:before-request"),
    ).toHaveLength(2);
  });

  it("resends a validation whose reply never arrived over fetch", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      tunnel: async () => ({ reason: "http_only" }),
    });
    await h.wire.fetch({
      url: post.url,
      method: "POST",
      transport: "any",
      abortable: true,
      queue: "v",
    });
    expect(h.calls).toHaveLength(1);
    expect(h.envelopes).toHaveLength(1);
  });

  it("reloads the page after reporting a reply the server kept to HTTP", async () => {
    const seen: string[][] = [];
    const reload = vi.fn(() => seen.push(h.dispatched.map((d) => d.event)));
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      tunnel: async () => ({ reason: "http_only" }),
      reload,
    });
    await h.wire.fetch(post);
    expect(h.calls).toHaveLength(0);
    expect(h.envelopes).toHaveLength(0);
    expect(h.dispatched.filter((d) => d.event === "partial:error")).toEqual([
      {
        event: "partial:error",
        detail: {
          kind: "undelivered",
          url: resolved(post.url),
          reason: "http_only",
          zones: [],
        },
      },
    ]);
    expect(seen).toEqual([["partial:before-request", "partial:error"]]);
  });

  it("keeps the page for a reply lost with the socket or to its timeout", async () => {
    const reload = vi.fn();
    for (const reason of ["closed", "timeout", "limit"]) {
      const h = makeWire(async () => envelopeResponse(ENVELOPE), {
        tunnel: async () => ({ reason }),
        reload,
      });
      await h.wire.fetch(post);
      expect(h.calls).toHaveLength(0);
    }
    expect(reload).not.toHaveBeenCalled();
  });

  it("reports a malformed socket reply as a network error", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      tunnel: () => Promise.reject(new TypeError("cross-origin redirect refused")),
    });
    await h.wire.fetch(post);
    expect(h.calls).toHaveLength(0);
    expect(h.dispatched.filter((d) => d.event === "partial:error")).toEqual([
      {
        event: "partial:error",
        detail: { kind: "network", error: expect.any(TypeError), zones: [] },
      },
    ]);
  });

  it("resends a request the server did not run over fetch exactly once", async () => {
    const tunnel = vi.fn<NonNullable<WireDeps["tunnel"]>>(async () => undefined);
    const h = makeWire(async () => envelopeResponse(ENVELOPE), { tunnel });
    await h.wire.fetch(post);
    expect(tunnel).toHaveBeenCalledOnce();
    expect(h.calls).toHaveLength(1);
    expect(new Headers(h.calls[0]!.init.headers).get(HEADER_REQUEST_ID)).toBe(
      new Headers(tunnel.mock.calls[0]![1].headers).get(HEADER_REQUEST_ID),
    );
    expect(h.envelopes).toHaveLength(1);
  });

  it("drops a refusal of a validation that a newer one superseded", async () => {
    let refuse: (error: Error) => void = () => undefined;
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      tunnel: () =>
        new Promise((_, reject) => {
          refuse = reject;
        }),
    });
    const validation: PartialRequest = {
      url: post.url,
      method: "POST",
      transport: "any",
      abortable: true,
      queue: "v",
    };
    const first = h.wire.fetch(validation);
    await Promise.resolve();
    h.wire.order.abort("v");
    refuse(new Error("tunnel refused the request: http_only"));
    await first;
    expect(h.dispatched.filter((d) => d.event === "partial:error")).toEqual([]);
  });
});

describe("Wire request deadline", () => {
  const mutation: PartialRequest = { url: "/_next/form/u/", method: "POST", uid: "u" };
  // A transport that never answers and ignores the abort signal, the worst case.
  const stalled = (): Promise<Response> => new Promise<Response>(() => undefined);
  const errors = (h: Harness) =>
    h.dispatched.filter((d) => d.event === "partial:error");

  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("fails a stalled mutation as a timeout after 30 seconds", async () => {
    const h = makeWire(stalled);
    const sent = h.wire.fetch(mutation);
    await vi.advanceTimersByTimeAsync(29_999);
    expect(errors(h)).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    const outcome = await sent;
    expect(outcome).toMatchObject({
      status: "error",
      error: { kind: "timeout", url: resolved("/_next/form/u/") },
    });
    expect((outcome.error as { error: Error }).error.name).toBe("TimeoutError");
    expect(errors(h)).toHaveLength(1);
  });

  it("passes on a token fetch failure that is not the deadline", async () => {
    const failure = new Error("chunk exploded");
    const h = makeWire(stalled, {
      csrf: { header: "X-CSRFToken", url: "/csrf/" },
      ensure: () => Promise.reject(failure),
    });
    const sent = h.wire.fetch(mutation);
    await expect(sent).rejects.toBe(failure);
    expect(h.calls).toHaveLength(0);
  });

  it("releases the uid lock on a timeout, so the next submit is sent", async () => {
    const h = makeWire(stalled);
    void h.wire.fetch(mutation);
    await vi.advanceTimersByTimeAsync(0);
    await expect(h.wire.fetch(mutation)).resolves.toMatchObject({ status: "dropped" });
    await vi.advanceTimersByTimeAsync(30_000);
    void h.wire.fetch(mutation);
    await vi.advanceTimersByTimeAsync(0);
    expect(h.calls).toHaveLength(2);
  });

  it("aborts the signal handed to the transport", async () => {
    const h = makeWire(stalled);
    void h.wire.fetch(mutation);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(h.calls[0]!.init.signal?.aborted).toBe(true);
  });

  it("runs on the deadline the payload configures", async () => {
    const h = makeWire(stalled, { timeout: 5000 });
    const sent = h.wire.fetch(mutation);
    await vi.advanceTimersByTimeAsync(5000);
    await expect(sent).resolves.toMatchObject({ status: "error" });
  });

  it("arms no deadline when the payload turns it off", async () => {
    const h = makeWire(stalled, { timeout: 0 });
    void h.wire.fetch(mutation);
    await vi.advanceTimersByTimeAsync(0);
    expect(h.calls).toHaveLength(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("settles a request with no deadline on its reply", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), { timeout: 0 });
    await expect(h.wire.fetch(mutation)).resolves.toMatchObject({ status: "ok" });
  });

  it("clears the deadline once the reply has been read", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch(mutation);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("times out a stalled zone GET as well", async () => {
    const h = makeWire(stalled);
    const sent = h.wire.fetch({ url: "/feed/", zone: "list" });
    await vi.advanceTimersByTimeAsync(30_000);
    await expect(sent).resolves.toMatchObject({
      status: "error",
      error: { kind: "timeout", url: resolved("/feed/") },
    });
  });

  it("waits on a deferred token with no deadline", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      timeout: 0,
      csrf: { header: "X-CSRFToken", url: "/csrf/" },
      ensure: async () => ({ header: "X-CSRFToken", token: "tok" }),
    });
    await expect(h.wire.fetch(mutation)).resolves.toMatchObject({ status: "ok" });
    expect(h.calls).toHaveLength(1);
  });

  it("holds a request over a socket to the deadline of any other", async () => {
    let answer: (reason: string) => void = () => undefined;
    const h = makeWire(stalled, {
      tunnel: () =>
        new Promise((resolve) => (answer = (reason) => resolve({ reason }))),
      csrf: { header: "X-CSRFToken", token: "tok" },
    });
    const send = () => h.wire.fetch({ ...mutation, transport: "any", body: "a=1" });
    const late = send();
    await vi.advanceTimersByTimeAsync(30_000);
    await expect(late).resolves.toMatchObject({ error: { kind: "timeout" } });
    const refused = send();
    await vi.advanceTimersByTimeAsync(29_000);
    answer("timeout");
    await expect(refused).resolves.toMatchObject({
      status: "error",
      error: { kind: "undelivered", reason: "timeout" },
    });
    expect(h.calls).toHaveLength(0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("fails a token fetch that never answers on the deadline", async () => {
    const h = makeWire(stalled, {
      csrf: { header: "X-CSRFToken", url: "/csrf/" },
      ensure: () => new Promise(() => undefined),
    });
    const sent = h.wire.fetch({ ...mutation, uid: "u1" });
    await vi.advanceTimersByTimeAsync(30_000);
    await expect(sent).resolves.toMatchObject({
      status: "error",
      error: { kind: "csrf", url: resolved(mutation.url) },
    });
    expect(h.calls).toHaveLength(0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("retries a deferred token mint after the previous one times out", async () => {
    let mints = 0;
    const csrf = createCsrf({
      mint: chunkModules.csrf,
      fetch: () => {
        mints += 1;
        return new Promise<Response>(() => undefined);
      },
    });
    csrf.set({ header: "X-CSRFToken", url: "/_next/csrf/" });
    const h = makeWire(stalled, { csrfSource: csrf });

    const first = h.wire.fetch({ ...mutation, uid: "u1" });
    await vi.advanceTimersByTimeAsync(30_000);
    await expect(first).resolves.toMatchObject({
      status: "error",
      error: { kind: "csrf", url: resolved(mutation.url) },
    });

    const second = h.wire.fetch({ ...mutation, uid: "u1" });
    await vi.advanceTimersByTimeAsync(30_000);
    await expect(second).resolves.toMatchObject({
      status: "error",
      error: { kind: "csrf", url: resolved(mutation.url) },
    });
    expect(mints).toBe(2);
    expect(h.calls).toHaveLength(0);
  });

  it("does not cancel a shared token mint while another POST still waits", async () => {
    let tokenSignal: AbortSignal | undefined;
    let grant: (() => void) | undefined;
    const csrf = createCsrf({
      mint: chunkModules.csrf,
      fetch: (_url, init) =>
        new Promise<Response>((resolve, reject) => {
          tokenSignal = init.signal ?? undefined;
          grant = () =>
            resolve(
              new Response(JSON.stringify({ header: "X-CSRFToken", token: "minted" }), {
                headers: { "content-type": "application/json" },
              }),
            );
          init.signal?.addEventListener(
            "abort",
            () => reject(new DOMException("aborted", "AbortError")),
            { once: true },
          );
        }),
    });
    csrf.set({ header: "X-CSRFToken", url: "/_next/csrf/" });
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      csrfSource: csrf,
      timeout: 1000,
    });

    const first = h.wire.fetch({ url: "/first/", method: "POST", uid: "first" });
    await vi.advanceTimersByTimeAsync(500);
    const second = h.wire.fetch({ url: "/second/", method: "POST", uid: "second" });
    await vi.advanceTimersByTimeAsync(500);

    await expect(first).resolves.toMatchObject({
      status: "error",
      error: { kind: "csrf", url: resolved("/first/") },
    });
    expect(tokenSignal?.aborted).toBe(false);

    grant?.();
    await expect(second).resolves.toMatchObject({ status: "ok" });
    expect(h.calls).toHaveLength(1);
    expect(h.calls[0]?.url).toContain("/second/");
  });

  it("drops a request superseded before its deadline without a report", async () => {
    const h = makeWire(stalled);
    const first = h.wire.fetch({ url: "/feed/", zone: "list" });
    await vi.advanceTimersByTimeAsync(0);
    void h.wire.fetch({ url: "/feed/", zone: "list" });
    await expect(first).resolves.toMatchObject({ status: "dropped" });
    expect(errors(h)).toEqual([]);
  });

  it("drops a validation aborted while its token was fetched", async () => {
    let grant: (csrf: CsrfPayload) => void = () => undefined;
    let tunnels = 0;
    const h = makeWire(stalled, {
      csrf: { header: "X-CSRFToken", url: "/csrf/" },
      ensure: () => new Promise((resolve) => (grant = resolve)),
      tunnel: () => {
        tunnels += 1;
        return Promise.resolve({ reason: "closed" });
      },
    });
    const sent = h.wire.fetch({
      url: "/f/",
      method: "POST",
      queue: "v",
      abortable: true,
      transport: "any",
    });
    await vi.advanceTimersByTimeAsync(0);
    h.wire.order.abort("v");
    grant({ header: "X-CSRFToken", token: "tok" });
    await expect(sent).resolves.toMatchObject({ status: "dropped" });
    expect(tunnels).toBe(0);
    expect(errors(h)).toEqual([]);
  });

  it("forgets the echo id of a mutation that timed out, as it may have committed", async () => {
    const forgotten: string[] = [];
    const wire = new PlainWire({
      fetch: stalled,
      dispatch: () => undefined,
      onEnvelope: async (raw) => ({ envelope: raw as Envelope, ok: true }),
      csrf: { current: () => undefined, ensure: async () => undefined },
      echo: { remember: () => undefined, forget: (id) => void forgotten.push(id) },
    });
    const sent = wire.fetch(mutation);
    await vi.advanceTimersByTimeAsync(30_000);
    await sent;
    expect(forgotten).toHaveLength(1);
  });
});

describe("Wire race guards", () => {
  const POST = { url: "/_next/form/u1/", method: "POST", uid: "u1" } as const;

  function guarded(
    responder: () => Promise<Response>,
    hooks: { dispatch?: (event: string) => void } = {},
  ) {
    const state = { active: true };
    const dispatched: string[] = [];
    const envelopes: unknown[] = [];
    const wire = new PlainWire({
      fetch: responder,
      dispatch: (event) => {
        dispatched.push(event);
        hooks.dispatch?.(event);
      },
      active: () => state.active,
      onEnvelope: async (raw) => {
        envelopes.push(raw);
        return { envelope: raw as Envelope, ok: true };
      },
      version: () => "v1",
      csrf: { current: () => undefined, ensure: async () => undefined },
    });
    return { wire, state, dispatched, envelopes };
  }

  it("drops a fetch started on an inactive runtime", async () => {
    const calls: number[] = [];
    const g = guarded(async () => (calls.push(1), envelopeResponse(ENVELOPE)));
    g.state.active = false;
    await expect(g.wire.fetch(POST)).resolves.toEqual({
      status: "dropped",
      applied: false,
    });
    expect(calls).toHaveLength(0);
  });

  it("drops a queued submit when the runtime goes inactive while it waits", async () => {
    let release!: (r: Response) => void;
    const g = guarded(() => new Promise<Response>((r) => (release = r)));
    const first = g.wire.fetch(POST);
    const second = g.wire.fetch({ ...POST, wait: true });
    g.state.active = false;
    release(envelopeResponse(ENVELOPE));
    await first;
    await expect(second).resolves.toMatchObject({ status: "dropped" });
    expect(g.dispatched).not.toContain("partial:error");
  });

  it("drops a request its queue was aborted from the before-request listener", async () => {
    const fetched: AbortSignal[] = [];
    const ref: { wire?: PlainWire } = {};
    const g = guarded(
      (...args: unknown[]) => (
        fetched.push((args as [string, RequestInit])[1].signal!),
        new Promise<Response>(() => undefined)
      ),
      {
        dispatch: (event) =>
          event === "partial:before-request" && ref.wire?.order.abort("q"),
      },
    );
    ref.wire = g.wire;
    await expect(g.wire.fetch({ url: "/f/", zone: "z", queue: "q" })).resolves.toEqual({
      status: "dropped",
      applied: false,
    });
    expect(g.dispatched).not.toContain("partial:error");
  });

  function slowBody(init: { status?: number; type?: string; redirected?: boolean }) {
    let finish!: (body: string) => void;
    const response = envelopeResponse("", init);
    response.text = () => new Promise<string>((r) => (finish = r));
    return { response, finish: (body: string) => finish(body) };
  }

  const cases = [
    ["a server error", { status: 500 }],
    ["a refused non-envelope reply", { status: 403, type: "text/html" }],
    ["an envelope", {}],
  ] as const;

  it.each(cases)("drops %s superseded while its body is read", async (_name, init) => {
    const slow = slowBody(init);
    const g = guarded(async () => slow.response);
    const sent = g.wire.fetch({ url: "/f/", zone: "z", queue: "q" });
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
    g.wire.order.abort("q");
    slow.finish(ENVELOPE);
    await expect(sent).resolves.toEqual({ status: "dropped", applied: false });
    expect(g.dispatched).not.toContain("partial:error");
    expect(g.envelopes).toHaveLength(0);
  });
});

describe("Wire settled", () => {
  const settled = (h: Harness) =>
    h.dispatched.filter((d) => d.event === "partial:settled").map((d) => d.detail);

  it("closes an applied request with its zones and status, after every other event", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/p/", zone: "a,b" });
    expect(settled(h)).toEqual([{ zones: ["a", "b"], boundaries: [], status: "ok" }]);
    expect(h.dispatched.at(-1)!.event).toBe("partial:settled");
  });

  it("closes a request that names no zone with an empty list", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(settled(h)).toEqual([{ zones: [], boundaries: [], status: "ok" }]);
  });

  it("closes a failed request once, after its error", async () => {
    const h = makeWire(async () => {
      throw new TypeError("offline");
    });
    await h.wire.fetch({ url: "/p/", zone: "a" });
    expect(h.dispatched.slice(-2).map((d) => d.event)).toEqual([
      "partial:error",
      "partial:settled",
    ]);
    expect(settled(h)).toEqual([{ zones: ["a"], boundaries: [], status: "error" }]);
  });

  it("closes a superseded request as dropped and its successor as ok", async () => {
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)));
    const first = h.wire.fetch({ url: "/p/", zone: "a" });
    const second = h.wire.fetch({ url: "/p/", zone: "a" });
    await first;
    expect(settled(h)).toEqual([{ zones: ["a"], boundaries: [], status: "dropped" }]);
    replies[1]!(envelopeResponse(ENVELOPE));
    await second;
    expect(settled(h)).toEqual([
      { zones: ["a"], boundaries: [], status: "dropped" },
      { zones: ["a"], boundaries: [], status: "ok" },
    ]);
  });

  it("closes an aborted request as dropped", async () => {
    const h = makeWire(() => new Promise<Response>(() => undefined));
    const sent = h.wire.fetch({ url: "/p/", zone: "a", queue: "q" });
    h.wire.order.abort("q");
    await sent;
    expect(settled(h)).toEqual([{ zones: ["a"], boundaries: [], status: "dropped" }]);
  });

  it("names the zones a GET kept to its end, all of them once it lost each", async () => {
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)), {
      timeout: 0,
    });
    const batch = h.wire.fetch({ url: "/p/", zone: "a,b" });
    const lost = h.wire.fetch({ url: "/p/", zone: "c,d" });
    const newer = h.wire.fetch({ url: "/p/?q=1", zone: "a,c,d" });
    await expect(lost).resolves.toEqual({ status: "dropped", applied: false });
    for (const reply of replies) reply(envelopeResponse(ENVELOPE));
    await expect(batch).resolves.toMatchObject({ status: "ok", zones: ["b"] });
    await expect(newer).resolves.toMatchObject({ zones: ["a", "c", "d"] });
    expect(settled(h).map(({ zones, status }) => [zones, status])).toEqual([
      [["c", "d"], "dropped"],
      [["b"], "ok"],
      [["a", "c", "d"], "ok"],
    ]);
  });

  it("names every zone of a mutation, whose outcome lists none", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    const sent = h.wire.fetch({ url: "/f/", method: "POST", uid: "u", zone: "a,b" });
    await expect(sent).resolves.not.toHaveProperty("zones");
    expect(settled(h)).toEqual([{ zones: ["a", "b"], boundaries: [], status: "ok" }]);
  });

  it("tells in the outcome where a 409 loads the page", async () => {
    const h = makeWire(async () =>
      envelopeResponse("", { status: 409, type: "text/plain", url: "/here/" }),
    );
    await expect(h.wire.fetch({ url: "/p/", zone: "a" })).resolves.toEqual({
      status: "ok",
      applied: false,
      leaving: true,
      location: "/here/",
      zones: ["a"],
    });
    expect(h.navigated).toEqual(["/here/"]);
  });

  it("closes a submit the lock dropped and one refused off the origin", async () => {
    const h = makeWire(() => new Promise<Response>(() => undefined), { timeout: 0 });
    void h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    await h.wire.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    await h.wire.fetch({ url: "https://attacker.example/x/", zone: "a" });
    expect(settled(h)).toEqual([
      { zones: [], boundaries: [], status: "dropped" },
      { zones: ["a"], boundaries: [], status: "error" },
    ]);
  });

  it("closes a request whose token fetch threw as an error before rejecting", async () => {
    const failure = new Error("chunk exploded");
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      csrf: { header: "X-CSRFToken", url: "/csrf/" },
      ensure: () => Promise.reject(failure),
    });
    await expect(
      h.wire.fetch({ url: "/f/", method: "POST", uid: "u", zone: "a" }),
    ).rejects.toBe(failure);
    expect(settled(h)).toEqual([{ zones: ["a"], boundaries: [], status: "error" }]);
  });
});

describe("Wire error zones", () => {
  it("names the zones of the request on its error and its outcome", async () => {
    const h = makeWire(async () => envelopeResponse("boom", { status: 500 }));
    const outcome = await h.wire.fetch({ url: "/p/", zone: "a,b" });
    const error = h.dispatched.find((d) => d.event === "partial:error")!.detail;
    expect(error).toMatchObject({ kind: "http", status: 500, zones: ["a", "b"] });
    expect(outcome.error).toBe(error);
  });

  it("names the zones on a csrf failure and a cross-origin refusal", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      csrf: { header: "X-CSRFToken", url: "/csrf/" },
      ensure: async () => ({ header: "X-CSRFToken", url: "/csrf/" }),
    });
    await h.wire.fetch({ url: "/f/", method: "POST", uid: "u", zone: "form" });
    await h.wire.fetch({ url: "https://attacker.example/x/", zone: "list" });
    const errors = h.dispatched.filter((d) => d.event === "partial:error");
    expect(errors.map((d) => [d.detail.kind, d.detail.zones])).toEqual([
      ["csrf", ["form"]],
      ["network", ["list"]],
    ]);
  });

  it("hands the zones of the request to the envelope handler", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/p/", zone: "a,b" });
    await h.wire.fetch({ url: "/p/" });
    expect(h.options.map((seen) => seen.zones)).toEqual([["a", "b"], []]);
  });
});

describe("Wire busy zones", () => {
  beforeEach(() => {
    document.body.innerHTML =
      '<div data-next-zone="a"></div><div data-next-zone="b"></div>';
  });

  const zone = (name: string): Element =>
    document.querySelector(`[data-next-zone="${name}"]`)!;
  const busy = (name: string): boolean =>
    zone(name).hasAttribute("data-next-busy") &&
    zone(name).getAttribute("aria-busy") === "true";

  function pendingWire() {
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)), {
      pages: { zone: zoneIn },
      timeout: 0,
    });
    return { h, replies };
  }

  it("marks every zone of a request for its span and clears them on settle", async () => {
    const { h, replies } = pendingWire();
    const sent = h.wire.fetch({ url: "/p/", zone: "a,b" });
    expect(busy("a")).toBe(true);
    expect(busy("b")).toBe(true);
    replies[0]!(envelopeResponse(ENVELOPE));
    await sent;
    expect(zone("a").hasAttribute("data-next-busy")).toBe(false);
    expect(zone("b").hasAttribute("aria-busy")).toBe(false);
  });

  it("is clear by the time partial:settled fires", async () => {
    const seen: boolean[] = [];
    const wire = new PlainWire({
      fetch: async () => envelopeResponse(ENVELOPE),
      dispatch: (event) => event === "partial:settled" && seen.push(busy("a")),
      onEnvelope: async (raw) => ({ envelope: raw as Envelope, ok: true }),
      csrf: { current: () => undefined, ensure: async () => undefined },
      pages: basePageOnly({ zone: zoneIn }),
    });
    await wire.fetch({ url: "/p/", zone: "a" });
    expect(seen).toEqual([false]);
  });

  it("resolves a GET's zones on the page it fetched and a mutation's top down", async () => {
    const asked: [page: Element | undefined, alone: boolean | undefined][] = [];
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      pages: {
        zone: (name, page, alone) => (asked.push([page, alone]), zoneIn(name)),
        showing: (url) => (url === resolved("/p/?q=1") ? document.body : undefined),
      },
    });
    await h.wire.fetch({ url: "/p/?q=1", zone: "a" });
    await h.wire.fetch({
      url: "/_next/form/u1/",
      method: "POST",
      uid: "u1",
      zone: "a",
    });
    expect(asked[0]).toEqual([document.body, true]);
    expect(asked[1]![0]).toBeUndefined();
  });

  it("leaves the mark to the request that superseded it", async () => {
    const { h, replies } = pendingWire();
    const first = h.wire.fetch({ url: "/p/", zone: "a" });
    const second = h.wire.fetch({ url: "/p/", zone: "a" });
    await expect(first).resolves.toMatchObject({ status: "dropped" });
    expect(busy("a")).toBe(true);
    replies[1]!(envelopeResponse(ENVELOPE));
    await second;
    expect(busy("a")).toBe(false);
  });

  it("clears the mark of a request aborted with no successor", async () => {
    const { h } = pendingWire();
    const sent = h.wire.fetch({ url: "/p/", zone: "a", queue: "q" });
    expect(busy("a")).toBe(true);
    h.wire.order.abort("q");
    await sent;
    expect(busy("a")).toBe(false);
  });

  it("keeps the mark while an overlapping request on the zone is in flight", async () => {
    const { h, replies } = pendingWire();
    const read = h.wire.fetch({ url: "/p/", zone: "a" });
    const write = h.wire.fetch({ url: "/f/", method: "POST", uid: "u", zone: "a" });
    replies[0]!(envelopeResponse(ENVELOPE));
    await read;
    expect(busy("a")).toBe(true);
    replies[1]!(envelopeResponse(ENVELOPE));
    await write;
    expect(busy("a")).toBe(false);
  });

  it("clears the mark of a zone a newer request took before the batch settles", async () => {
    const { h, replies } = pendingWire();
    const batch = h.wire.fetch({ url: "/p/", zone: "a,b" });
    const single = h.wire.fetch({ url: "/p/?q=1", zone: "a" });
    replies[1]!(envelopeResponse(ENVELOPE));
    await single;
    expect(busy("a")).toBe(false);
    expect(busy("b")).toBe(true);
    replies[0]!(envelopeResponse(ENVELOPE));
    await batch;
    expect(busy("b")).toBe(false);
  });

  it("takes no ticket when a zone fails to resolve", async () => {
    let broken = true;
    const h = makeWire(async () => envelopeResponse(ENVELOPE), {
      pages: {
        zone: (name) => {
          if (broken && name === "b") {
            broken = false;
            throw new Error("resolve failed");
          }
          return zoneIn(name);
        },
      },
    });
    await expect(h.wire.fetch({ url: "/p/", zone: "a,b" })).rejects.toThrow(
      "resolve failed",
    );
    expect(busy("a")).toBe(false);
    await h.wire.fetch({ url: "/p/", zone: "a,b", background: true });
    expect(h.calls).toHaveLength(1);
    expect(admitted(h.options[0]!)).toEqual(["a", "b"]);
  });

  it("marks nothing for a zone absent from the page", async () => {
    const { h, replies } = pendingWire();
    const sent = h.wire.fetch({ url: "/p/", zone: "gone" });
    expect(document.querySelectorAll("[data-next-busy]")).toHaveLength(0);
    replies[0]!(envelopeResponse(ENVELOPE));
    await sent;
  });
});

describe("Wire batch members", () => {
  function pendingWire() {
    const replies: ((r: Response) => void)[] = [];
    const signals: AbortSignal[] = [];
    const h = makeWire(
      (_url, init) => {
        signals.push(init.signal!);
        return new Promise<Response>((r) => replies.push(r));
      },
      { timeout: 0 },
    );
    return { h, replies, signals };
  }

  it("takes one zone out of an in-flight batch without aborting the rest", async () => {
    document.body.innerHTML = PAIR;
    const { h, replies, signals } = pendingWire();
    const batch = h.wire.fetch({ url: "/p/", zone: "a,b" });
    const single = h.wire.fetch({ url: "/p/?q=1", zone: "a" });
    expect(signals[0]!.aborted).toBe(false);
    replies[0]!(envelopeResponse(ENVELOPE));
    await expect(batch).resolves.toMatchObject({ status: "ok", applied: true });
    expect(h.options[0]!.place!.live()).toBe(true);
    expect(admitted(h.options[0]!)).toEqual(["b"]);
    replies[1]!(envelopeResponse(ENVELOPE));
    await single;
    expect(admitted(h.options[1]!)).toContain("a");
  });

  it("aborts a batch once newer requests took every zone of it", async () => {
    const { h, replies, signals } = pendingWire();
    const batch = h.wire.fetch({ url: "/p/", zone: "a,b" });
    void h.wire.fetch({ url: "/p/", zone: "a" });
    expect(signals[0]!.aborted).toBe(false);
    void h.wire.fetch({ url: "/p/", zone: "b" });
    expect(signals[0]!.aborted).toBe(true);
    replies[0]!(envelopeResponse(ENVELOPE));
    await expect(batch).resolves.toEqual({ status: "dropped", applied: false });
  });

  it("aborts a batch a reordered batch of the same zones supersedes", async () => {
    const { h, signals } = pendingWire();
    const older = h.wire.fetch({ url: "/p/", zone: "a,b" });
    void h.wire.fetch({ url: "/p/", zone: "b,a" });
    expect(signals[0]!.aborted).toBe(true);
    await expect(older).resolves.toMatchObject({ status: "dropped" });
  });

  it("counts a zone a batch names twice once", async () => {
    const { h, signals } = pendingWire();
    void h.wire.fetch({ url: "/p/", zone: "a,a" });
    expect(signals[0]!.aborted).toBe(false);
    void h.wire.fetch({ url: "/p/", zone: "a" });
    expect(signals[0]!.aborted).toBe(true);
  });

  it("leaves a batch whole when the same zone is fetched for another page", async () => {
    const { h, replies, signals } = pendingWire();
    const batch = h.wire.fetch({ url: "/p/", zone: "a,b", from: layerDialog(1) });
    void h.wire.fetch({ url: "/p/", zone: "a", from: layerDialog(2) });
    replies[0]!(envelopeResponse(ENVELOPE));
    await batch;
    expect(signals[0]!.aborted).toBe(false);
    await expect(batch).resolves.toMatchObject({ zones: ["a", "b"] });
  });

  it("aborts a batch whose zones were taken one before the other settled", async () => {
    const { h, replies, signals } = pendingWire();
    void h.wire.fetch({ url: "/p/", zone: "a,b" });
    const single = h.wire.fetch({ url: "/p/", zone: "a" });
    replies[1]!(envelopeResponse(ENVELOPE));
    await single;
    expect(signals[0]!.aborted).toBe(false);
    void h.wire.fetch({ url: "/p/", zone: "b" });
    expect(signals[0]!.aborted).toBe(true);
  });

  it("forgets the claims of a settled batch", async () => {
    const { h, replies, signals } = pendingWire();
    const batch = h.wire.fetch({ url: "/p/", zone: "a,b" });
    replies[0]!(envelopeResponse(ENVELOPE));
    await batch;
    void h.wire.fetch({ url: "/p/", zone: "a" });
    void h.wire.fetch({ url: "/p/", zone: "b" });
    expect(signals[0]!.aborted).toBe(false);
  });

  it("files a GET on a queue of its own under its zones as well", async () => {
    const { h, signals } = pendingWire();
    void h.wire.fetch({ url: "/p/", zone: "a", queue: "layer:1" });
    void h.wire.fetch({ url: "/p/", zone: "a" });
    expect(signals[0]!.aborted).toBe(true);
    void h.wire.fetch({ url: "/p/", zone: "a", queue: "layer:2" });
    expect(signals[1]!.aborted).toBe(true);
    h.wire.order.abort("layer:2");
    expect(signals[2]!.aborted).toBe(true);
  });

  it("keeps the zone an inline validation names out of the claims", async () => {
    const { h, signals } = pendingWire();
    const validation = { method: "POST", abortable: true, queue: "form" } as const;
    void h.wire.fetch({ url: "/p/", zone: "a" });
    void h.wire.fetch({ url: "/valid/", zone: "a", ...validation });
    void h.wire.fetch({ url: "/p/?q=1", zone: "a" });
    await vi.waitFor(() => expect(signals).toHaveLength(3));
    expect(signals.map(({ aborted }) => aborted)).toEqual([true, false, false]);
  });

  it("gives a batch the zone of the one it ends on its own queue", async () => {
    const { h, signals } = pendingWire();
    const headers = { "X-Next-Merge": "append" };
    const pager = { zone: "a", queue: "pager", headers };
    void h.wire.fetch({ url: "/p/?page=2", ...pager });
    void h.wire.fetch({ url: "/p/?page=3", ...pager });
    expect(signals.map(({ aborted }) => aborted)).toEqual([true, false]);
  });

  it("leaves a queue alone whose zone another request holds", async () => {
    const { h, signals } = pendingWire();
    void h.wire.fetch({ url: "/p/", zone: "a" });
    void h.wire.fetch({ url: "/p/", queue: "own" });
    const headers = { "X-Next-Merge": "append" };
    const batch = h.wire.fetch({ url: "/p/", zone: "a", queue: "own", headers });
    await expect(batch).resolves.toMatchObject({ status: "dropped" });
    expect(signals.map(({ aborted }) => aborted)).toEqual([false, false]);
  });

  it("keeps the rest of a batch another path takes one zone from", async () => {
    document.body.innerHTML = PAIR;
    const { h, replies, signals } = pendingWire();
    const batch = h.wire.fetch({ url: "/x/", zone: "a,b" });
    const single = h.wire.fetch({ url: "/y/", zone: "a" });
    expect(signals[0]!.aborted).toBe(false);
    replies[1]!(envelopeResponse(ENVELOPE));
    await single;
    replies[0]!(envelopeResponse(ENVELOPE));
    await expect(batch).resolves.toMatchObject({ status: "ok" });
    expect(admitted(h.options[1]!)).toEqual(["b"]);
  });
});

describe("Wire background requests", () => {
  function pendingWire(pages: Partial<Pages> = {}) {
    const replies: ((r: Response) => void)[] = [];
    const signals: AbortSignal[] = [];
    const h = makeWire(
      (_url, init) => {
        signals.push(init.signal!);
        return new Promise<Response>((r) => replies.push(r));
      },
      { timeout: 0, pages },
    );
    return { h, replies, signals };
  }

  it("lets a poll tick claim only the zones no user request holds", async () => {
    document.body.innerHTML = PAIR;
    const { h, replies, signals } = pendingWire();
    const user = h.wire.fetch({ url: "/p/?q=1", zone: "a" });
    const tick = h.wire.fetch({ url: "/p/", zone: "a,b", background: true });
    expect(signals).toHaveLength(2);
    expect(signals[0]!.aborted).toBe(false);
    expect(new Headers(h.calls[1]!.init.headers).get("X-Next-Zone")).toBe("b");
    expect(h.dispatched.at(-1)!.detail.intent).toEqual({ zone: "b" });
    replies[1]!(envelopeResponse(ENVELOPE));
    await expect(tick).resolves.toMatchObject({ zones: ["b"] });
    replies[0]!(envelopeResponse(ENVELOPE));
    await expect(user).resolves.toMatchObject({ status: "ok", zones: ["a"] });
  });

  it("drops a poll tick whose zones are all held without fetching", async () => {
    const { h } = pendingWire();
    void h.wire.fetch({ url: "/p/?q=1", zone: "a" });
    void h.wire.fetch({ url: "/p/?q=1", zone: "b" });
    const tick = await h.wire.fetch({ url: "/p/", zone: "a,b", background: true });
    expect(tick).toEqual({ status: "dropped", applied: false });
    expect(h.calls).toHaveLength(2);
  });

  it("drops a poll tick on a queue a request already runs", async () => {
    const { h, signals } = pendingWire();
    void h.wire.fetch({ url: "/p/", zone: "a" });
    const tick = await h.wire.fetch({ url: "/p/", zone: "a", background: true });
    expect(tick.status).toBe("dropped");
    expect(signals).toHaveLength(1);
    expect(signals[0]!.aborted).toBe(false);
  });

  it("lets a user request take zones from a poll tick in flight", async () => {
    const { h, signals } = pendingWire();
    const tick = h.wire.fetch({ url: "/p/", zone: "a,b", background: true });
    void h.wire.fetch({ url: "/p/?q=1", zone: "a" });
    expect(signals[0]!.aborted).toBe(false);
    void h.wire.fetch({ url: "/p/?q=1", zone: "b" });
    expect(signals[0]!.aborted).toBe(true);
    await expect(tick).resolves.toMatchObject({ status: "dropped" });
  });

  it("frees the zones of a cancelled request for the next background one", async () => {
    document.body.innerHTML =
      '<div data-next-zone="a"></div><div data-next-zone="b"></div>';
    const { h, signals } = pendingWire({ zone: zoneIn });
    void h.wire.fetch({ url: "/p/", zone: "a,b" });
    h.wire.order.sweep(document.body);
    expect(signals[0]!.aborted).toBe(true);
    void h.wire.fetch({ url: "/p/", zone: "a,b", background: true });
    expect(signals).toHaveLength(2);
    expect(signals[1]!.aborted).toBe(false);
  });

  it("drops a background request on a named queue already running", async () => {
    const { h, signals } = pendingWire();
    void h.wire.fetch({ url: "/p/", queue: "q" });
    const request = { url: "/p/", queue: "q", background: true };
    await expect(h.wire.fetch(request)).resolves.toEqual({
      status: "dropped",
      applied: false,
    });
    expect(signals).toHaveLength(1);
    expect(signals[0]!.aborted).toBe(false);
  });

  it.each(["/p/", "/other/"])(
    "yields a poll tick at %s to the GET of a visitor",
    async (url) => {
      document.body.innerHTML = '<div data-next-zone="a"></div>';
      const { h, signals } = pendingWire({ zone: zoneIn });
      const from = document.querySelector("[data-next-zone]")!;
      void h.wire.fetch({ url: "/p/?q=1", zone: "a", from });
      const tick = h.wire.fetch({ url, zone: "a", from, background: true });
      await expect(tick).resolves.toEqual({ status: "dropped", applied: false });
      expect(h.calls.map((call) => call.url)).toEqual([resolved("/p/?q=1")]);
      expect(signals[0]!.aborted).toBe(false);
    },
  );
});

describe("Wire zone names", () => {
  it("trims each zone name and drops the empty ones", async () => {
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    await h.wire.fetch({ url: "/p/", zone: " a, ,b,a" });
    expect(h.options[0]!.zones).toEqual(["a", "b"]);
    expect(h.dispatched.at(-1)!.detail).toEqual({
      zones: ["a", "b"],
      boundaries: [],
      status: "ok",
    });
  });

  it("fires no partial:settled once the runtime is no longer active", async () => {
    let active = true;
    const dispatched: string[] = [];
    const wire = new PlainWire({
      fetch: async () => {
        active = false;
        return envelopeResponse(ENVELOPE);
      },
      active: () => active,
      dispatch: (event) => dispatched.push(event),
      onEnvelope: async (raw) => ({ envelope: raw as Envelope, ok: true }),
      csrf: { current: () => undefined, ensure: async () => undefined },
    });
    await expect(wire.fetch({ url: "/p/", zone: "a" })).resolves.toMatchObject({
      status: "dropped",
    });
    expect(dispatched).toEqual(["partial:before-request"]);
  });
});

describe("Wire state marking", () => {
  const zone = (): Element => document.querySelector("[data-next-zone]")!;
  const marks = (el: Element): (string | null)[] => [
    el.getAttribute("data-next-state"),
    el.getAttribute("data-next-error"),
    el.getAttribute("aria-busy"),
  ];

  it.each([
    {
      name: "an idle zone loads, then turns ready",
      attrs: 'data-next-state="idle"',
      reply: async () => envelopeResponse(ENVELOPE),
      during: ["loading", null, "true"],
      after: ["ready", null, null],
    },
    {
      name: "a zone the server left unmarked turns ready",
      attrs: "",
      reply: async () => envelopeResponse(ENVELOPE),
      during: [null, null, "true"],
      after: ["ready", null, null],
    },
    {
      name: "a ready zone stays ready while busy on a reload",
      attrs: 'data-next-state="ready"',
      reply: async () => envelopeResponse(ENVELOPE),
      during: ["ready", null, "true"],
      after: ["ready", null, null],
    },
    {
      name: "a failed zone retries through loading and drops its error kind",
      attrs: 'data-next-state="error" data-next-error="network"',
      reply: async () => envelopeResponse(ENVELOPE),
      during: ["loading", null, "true"],
      after: ["ready", null, null],
    },
    {
      name: "a zone the server sent loading drops its aria-busy on settle",
      attrs: 'data-next-state="loading" aria-busy="true"',
      reply: async () => envelopeResponse(ENVELOPE),
      during: ["loading", null, "true"],
      after: ["ready", null, null],
    },
    {
      name: "a failed fetch is a network error",
      attrs: 'data-next-state="idle"',
      reply: async (): Promise<Response> => {
        throw new TypeError("offline");
      },
      during: ["loading", null, "true"],
      after: ["error", "network", null],
    },
    {
      name: "a crash is a plain error",
      attrs: 'data-next-state="idle"',
      reply: async () => envelopeResponse("boom", { status: 500 }),
      during: ["loading", null, "true"],
      after: ["error", "error", null],
    },
    {
      name: "a page answered with a 404 is a plain error",
      attrs: 'data-next-state="ready"',
      reply: async () => envelopeResponse("", { status: 404, type: "text/html" }),
      during: ["ready", null, "true"],
      after: ["error", "error", null],
    },
    {
      name: "an envelope answered with a 400 is a plain error",
      attrs: 'data-next-state="idle"',
      reply: async () => envelopeResponse(ENVELOPE, { status: 400 }),
      during: ["loading", null, "true"],
      after: ["error", "error", null],
    },
    {
      name: "a body that does not parse is a plain error",
      attrs: 'data-next-state="idle"',
      reply: async () => envelopeResponse("not json"),
      during: ["loading", null, "true"],
      after: ["error", "error", null],
    },
  ])("$name", async ({ attrs, reply, during, after }) => {
    document.body.innerHTML = `<div data-next-zone="a" ${attrs}></div>`;
    const h = makeWire(reply, { pages: { zone: zoneIn } });
    const sent = h.wire.fetch({ url: "/p/", zone: "a" });
    expect(marks(zone())).toEqual(during);
    await sent;
    expect(marks(zone())).toEqual(after);
    expect(zone().hasAttribute("data-next-busy")).toBe(false);
  });

  it("marks a background request busy without aria-busy", async () => {
    document.body.innerHTML = '<div data-next-zone="a" data-next-state="ready"></div>';
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)), {
      pages: { zone: zoneIn },
      timeout: 0,
    });
    const tick = h.wire.fetch({ url: "/p/", zone: "a", background: true });
    expect(marks(zone())).toEqual(["ready", null, null]);
    expect(zone().hasAttribute("data-next-busy")).toBe(true);
    replies[0]!(envelopeResponse(ENVELOPE));
    await tick;
    expect(zone().hasAttribute("data-next-busy")).toBe(false);
  });

  it("dates what a reply wrote and nothing as its request leaves", async () => {
    document.body.innerHTML =
      '<div data-next-zone="a"></div><p id="touched" data-next-boundary="touched"></p>';
    const touched = document.getElementById("touched")!;
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)), {
      pages: { zone: zoneIn },
      timeout: 0,
      nodes: [touched],
    });
    const sent = h.wire.fetch({ url: "/p/", zone: "a" });
    const written = (el: Element): number => h.wire.order.written(el);
    expect([written(zone()), written(touched)]).toEqual([0, 0]);
    replies[0]!(envelopeResponse(ENVELOPE));
    await sent;
    expect(written(zone())).toBe(0);
    expect(written(touched)).toBeGreaterThan(0);
  });

  it("drops the reply of a boundary request once a newer one landed on it", async () => {
    document.body.innerHTML = '<div data-next-boundary="b1"></div>';
    const boundary = document.querySelector("[data-next-boundary]")!;
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)), {
      timeout: 0,
      nodes: [boundary],
    });
    const older = h.wire.fetch({ url: "/p/", queue: "x", boundaries: [boundary] });
    const newer = h.wire.fetch({ url: "/p/", queue: "y", boundaries: [boundary] });
    replies[1]!(envelopeResponse(ENVELOPE));
    await expect(newer).resolves.toMatchObject({ status: "ok" });
    replies[0]!(envelopeResponse(ENVELOPE));
    await expect(older).resolves.toEqual({ status: "dropped", applied: false });
    expect(h.envelopes).toHaveLength(1);
  });

  it("applies a second reload of a boundary after the first settled", async () => {
    document.body.innerHTML = '<div data-next-boundary="b1"></div>';
    const boundary = document.querySelector("[data-next-boundary]")!;
    const h = makeWire(async () => envelopeResponse(ENVELOPE));
    const request = { url: "/p/", queue: "b1", boundaries: [boundary] };
    await expect(h.wire.fetch(request)).resolves.toMatchObject({ status: "ok" });
    await expect(h.wire.fetch(request)).resolves.toMatchObject({ status: "ok" });
    expect(h.envelopes).toHaveLength(2);
  });

  it("leaves state and busy to the request that superseded it", async () => {
    document.body.innerHTML = '<div data-next-zone="a" data-next-state="idle"></div>';
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)), {
      pages: { zone: zoneIn },
      timeout: 0,
    });
    const first = h.wire.fetch({ url: "/p/", zone: "a" });
    const second = h.wire.fetch({ url: "/p/?q=1", zone: "a" });
    await expect(first).resolves.toMatchObject({ status: "dropped" });
    expect(marks(zone())).toEqual(["loading", null, "true"]);
    replies[1]!(envelopeResponse(ENVELOPE));
    await second;
    expect(marks(zone())).toEqual(["ready", null, null]);
  });

  it("restores the state an aborted request found when nothing replaced it", async () => {
    document.body.innerHTML =
      '<div data-next-zone="a" data-next-state="error" data-next-error="network"></div>';
    const h = makeWire(() => new Promise<Response>(() => undefined), {
      pages: { zone: zoneIn },
      timeout: 0,
    });
    const sent = h.wire.fetch({ url: "/p/", zone: "a", queue: "q" });
    expect(marks(zone())).toEqual(["loading", null, "true"]);
    h.wire.order.abort("q");
    await sent;
    expect(marks(zone())).toEqual(["error", "network", null]);
  });

  it("keeps the error kind a reply wrote onto the zone", async () => {
    document.body.innerHTML = '<div data-next-zone="a" data-next-state="idle"></div>';
    const wire = new PlainWire({
      fetch: async () => envelopeResponse(ENVELOPE),
      dispatch: () => undefined,
      onEnvelope: async (raw) => {
        zone().setAttribute("data-next-error", "forbidden");
        return { envelope: raw as Envelope, ok: true };
      },
      csrf: { current: () => undefined, ensure: async () => undefined },
      pages: basePageOnly({ zone: zoneIn }),
    });
    await wire.fetch({ url: "/p/", zone: "a" });
    expect(marks(zone())).toEqual(["error", "forbidden", null]);
  });

  it("marks the boundaries a request fills and names them on partial:settled", async () => {
    document.body.innerHTML =
      '<div data-next-boundary="b1" data-next-state="idle"></div><div id="bare"></div>';
    const replies: ((r: Response) => void)[] = [];
    const h = makeWire(() => new Promise<Response>((r) => replies.push(r)), {
      timeout: 0,
    });
    const boundary = document.querySelector("[data-next-boundary]")!;
    const bare = document.getElementById("bare")!;
    const sent = h.wire.fetch({ url: "/p/", boundaries: [boundary, bare] });
    expect(marks(boundary)).toEqual(["loading", null, "true"]);
    replies[0]!(envelopeResponse(ENVELOPE));
    await sent;
    expect(marks(boundary)).toEqual(["ready", null, null]);
    expect(marks(bare)).toEqual(["ready", null, null]);
    expect(h.dispatched.at(-1)).toEqual({
      event: "partial:settled",
      detail: { zones: [], boundaries: ["b1"], status: "ok" },
    });
  });
});

describe("Wire send override", () => {
  it("sends through the request's own seam with the headers it would fetch with", async () => {
    const h = makeWire(() => Promise.resolve(envelopeResponse('{"ops":[]}')));
    const sent: { url: string; init: RequestInit }[] = [];
    const send = (url: string, init: RequestInit): Promise<Response> => {
      sent.push({ url, init });
      return Promise.resolve(envelopeResponse('{"ops":[]}'));
    };
    const outcome = await h.wire.fetch({ url: "/m/", zone: "sheet", send });
    expect(outcome.status).toBe("ok");
    expect(h.calls).toEqual([]);
    expect(sent).toHaveLength(1);
    expect(new Headers(sent[0]!.init.headers).get("X-Next-Zone")).toBe("sheet");
    expect(sent[0]!.init.signal).toBeInstanceOf(AbortSignal);
  });

  it("hands the send the fetch seam for a request of its own", async () => {
    const h = makeWire(() => Promise.resolve(envelopeResponse('{"ops":[]}')));
    const outcome = await h.wire.fetch({
      url: "/m/",
      zone: "sheet",
      send: (url, init, fetch) => fetch(url, init),
    });
    expect(outcome.status).toBe("ok");
    expect(h.calls).toHaveLength(1);
  });
});

const busy = (status = 503, headers: Record<string, string> = {}): Response =>
  new Response(null, { status, headers });

describe("Wire exchange", () => {
  it("shapes a GET the caller reads itself and announces it first", async () => {
    const answer = envelopeResponse(ENVELOPE);
    const h = makeWire(() => Promise.resolve(answer));
    const signal = new AbortController().signal;
    const response = await h.wire.exchange("/m/", {
      signal,
      kind: "prefetch",
      zone: "sheet",
      headers: { "X-Next-Prefetch": "full" },
    });
    expect(response).toBe(answer);
    expect(h.calls[0]!.url).toBe(`${location.origin}/m/`);
    expect(h.calls[0]!.init).toMatchObject({ signal, mode: "same-origin" });
    const headers = new Headers(h.calls[0]!.init.headers);
    expect(headers.get("X-Next-Zone")).toBe("sheet");
    expect(headers.get("X-Next-Prefetch")).toBe("full");
    expect(headers.get(REQUEST_FLAG)).toBe("1");
    expect(h.dispatched).toEqual([
      {
        event: "partial:before-request",
        detail: {
          url: "/m/",
          method: "GET",
          kind: "prefetch",
          intent: { zone: "sheet" },
          targets: [],
        },
      },
    ]);
  });

  it("sends a plain document request with none of the partial headers", async () => {
    const h = makeWire(() => Promise.resolve(new Response("<p>x</p>")));
    await h.wire.exchange("/doc/", {
      signal: new AbortController().signal,
      kind: "document",
      plain: true,
    });
    expect(h.calls[0]!.init.headers).toBeUndefined();
  });

  it("refuses another origin without sending", async () => {
    const h = makeWire(() => Promise.resolve(envelopeResponse(ENVELOPE)));
    await expect(
      h.wire.exchange("https://elsewhere.example/", {
        signal: new AbortController().signal,
        kind: "navigation",
      }),
    ).rejects.toBeInstanceOf(TypeError);
    expect(h.calls).toEqual([]);
  });

  it("ends with the caller's signal even when the transport ignores it", async () => {
    const h = makeWire(() => new Promise<Response>(() => undefined));
    const controller = new AbortController();
    const sent = h.wire.exchange("/m/", {
      signal: controller.signal,
      kind: "navigation",
    });
    const reason = new Error("deadline");
    controller.abort(reason);
    await expect(sent).rejects.toBe(reason);
  });

  it("refuses a speculative request while the origin is overloaded, never a plain one", async () => {
    vi.useFakeTimers({ toFake: ["Date"], now: 1_000_000 });
    try {
      const replies = [busy(429, { "Retry-After": "2" }), envelopeResponse(ENVELOPE)];
      const h = makeWire(() => Promise.resolve(replies.shift()!));
      const signal = new AbortController().signal;
      await h.wire.exchange("/a/", { signal, kind: "navigation" });
      await expect(
        h.wire.exchange("/b/", { signal, kind: "prefetch", speculative: true }),
      ).rejects.toThrow("origin overloaded");
      expect(h.calls).toHaveLength(1);
      await h.wire.exchange("/c/", { signal, kind: "navigation" });
      expect(h.calls).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("Wire overload breaker", () => {
  // What the first overload adds to its Retry-After where the random share is zero.
  const JITTER_MS = 500;

  beforeEach(() => {
    vi.useFakeTimers({ now: 1_000_000 });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  async function answered(...replies: Response[]) {
    const h = makeWire(() => Promise.resolve(replies.shift()!), { random: () => 0 });
    const send = (): Promise<unknown> => h.wire.fetch({ url: "/p/", zone: "z" });
    return { ...h, send };
  }

  it("opens for a Retry-After and the jitter past it, and closes once they pass", async () => {
    const h = await answered(busy(429, { "Retry-After": "5" }));
    await h.send();
    expect(h.wire.backoff()).toBe(5000 + JITTER_MS);
    vi.advanceTimersByTime(4000);
    expect(h.wire.backoff()).toBe(1000 + JITTER_MS);
    vi.advanceTimersByTime(1000 + JITTER_MS);
    expect(h.wire.backoff()).toBe(0);
  });

  it.each([
    ["a short", "2"],
    ["the longest", "86400"],
  ])("sends the tabs of %s Retry-After back apart", async (_name, after) => {
    const waits = await Promise.all(
      [0, 0.5, 1].map(async (share) => {
        const h = makeWire(async () => busy(503, { "Retry-After": after }), {
          random: () => share,
        });
        await h.wire.fetch({ url: "/p/", zone: "z" });
        return h.wire.backoff();
      }),
    );
    expect(waits.map((ms) => ms - waits[0]!)).toEqual([0, 250, 500]);
  });

  it("holds under a base of another origin, where no request of the page goes", async () => {
    document.head.innerHTML = '<base href="https://cdn.example/">';
    const h = await answered(busy(503, { "Retry-After": "10" }));
    await h.send();
    document.head.innerHTML = "";
    expect(h.wire.backoff()).toBe(10_000 + JITTER_MS);
  });

  it("hands over no zone a waiting tick lost or the page replaced", async () => {
    document.body.innerHTML =
      '<p data-next-zone="a"></p><p data-next-zone="b"></p><p data-next-zone="c"></p>';
    const [, b, c] = document.querySelectorAll("p");
    const replies = [busy(429, { "Retry-After": "5" })];
    const h = makeWire(async () => replies.pop() ?? envelopeResponse(ENVELOPE), {
      pages: { zone: zoneIn },
      random: () => 0,
    });
    await h.wire.fetch({ url: "/p/", zone: "z" });
    const tick = h.wire.fetch({ url: "/p/", zone: "a,b,c", background: true });
    await h.wire.fetch({ url: "/p/?q=1", zone: "a" });
    b!.replaceWith(b!.cloneNode());
    await vi.advanceTimersByTimeAsync(5000 + JITTER_MS);
    await tick;
    const sent = h.dispatched.filter((d) => d.event === "partial:before-request");
    expect(sent.at(-1)!.detail).toMatchObject({ url: resolved("/p/"), targets: [c] });
  });

  it("reads a Retry-After that names a date", async () => {
    const at = new Date(Date.now() + 7000).toUTCString();
    const h = await answered(busy(503, { "Retry-After": at }));
    await h.send();
    expect(h.wire.backoff()).toBe(7000 + JITTER_MS);
  });

  it.each([
    ["a malformed value", "soon"],
    ["a negative value", "-3"],
    ["a blank value", " "],
    ["a date already past", "Thu, 01 Jan 1970 00:00:00 GMT"],
  ])("backs off on its own for %s", async (_name, after) => {
    const h = await answered(busy(503, { "Retry-After": after }));
    await h.send();
    expect(h.wire.backoff()).toBe(500);
  });

  it("holds for no more of a Retry-After than its ceiling", async () => {
    const h = await answered(busy(429, { "Retry-After": "86400" }));
    await h.send();
    expect(h.wire.backoff()).toBe(300_000 + JITTER_MS);
  });

  it("doubles its jittered backoff on each overload in a row up to the ceiling", async () => {
    const h = await answered(...Array.from({ length: 11 }, () => busy()));
    const holds: number[] = [];
    for (let strike = 0; strike < 11; strike += 1) {
      await h.send();
      holds.push(h.wire.backoff());
    }
    expect(holds).toEqual([
      500, 1000, 2000, 4000, 8000, 16000, 32000, 64000, 128000, 150000, 150000,
    ]);
  });

  it("keeps the window through a success sent before it and closes after", async () => {
    const h = await answered(
      busy(),
      envelopeResponse(ENVELOPE),
      busy(500),
      envelopeResponse(ENVELOPE),
      busy(),
    );
    await h.send();
    await h.send();
    expect(h.wire.backoff()).toBe(500);
    vi.advanceTimersByTime(500);
    await h.send();
    await h.send();
    expect(h.wire.backoff()).toBe(0);
    await h.send();
    expect(h.wire.backoff()).toBe(500);
  });

  it("answers the jittered backoff of a retry attempt while closed", () => {
    const h = makeWire(() => Promise.resolve(envelopeResponse(ENVELOPE)), {
      random: () => 1,
    });
    expect(h.wire.backoff()).toBe(0);
    expect(h.wire.backoff(3)).toBe(4000);
  });

  it("answers the longer of the open window and a retry's backoff", async () => {
    const h = await answered(busy(429, { "Retry-After": "3" }));
    await h.send();
    expect(h.wire.backoff(1)).toBe(3000 + JITTER_MS);
    expect(h.wire.backoff(5)).toBe(8000);
  });

  it("caps the growing pause alone and never the window that is open", async () => {
    const h = await answered(...Array.from({ length: 8 }, () => busy()));
    const grown = (cap?: number): number[] =>
      [1, 5, 6, 20].map((attempt) => h.wire.grown(attempt, cap));
    const backoff = (attempt: number): number => h.wire.backoff(attempt, 30_000);
    expect(grown()).toEqual([500, 8000, 16_000, 150_000]);
    expect(grown(30_000)).toEqual([500, 8000, 15_000, 15_000]);
    expect([1, 5, 6, 20].map(backoff)).toEqual(grown(30_000));
    for (let strike = 0; strike < 8; strike += 1) await h.send();
    // No server named a pause, so what the breaker chose holds no stream back.
    expect(h.wire.named()).toBe(0);
    expect(backoff(1)).toBe(64_000);
  });

  it("holds everyone back for the pause an overload names and no longer", () => {
    const h = makeWire(() => Promise.reject(new Error("unused")), { random: () => 0 });
    expect(h.wire.heed(busy(200, { "Retry-After": "5" }))).toBeUndefined();
    expect(h.wire.heed(busy(503))).toBeUndefined();
    expect(h.wire.backoff()).toBe(0);
    expect(h.wire.heed(busy(429, { "Retry-After": "5" }))).toBe(5000);
    expect(h.wire.heed(busy(503, { "Retry-After": "2" }))).toBe(2000);
    expect(h.wire.backoff()).toBe(5000);
    expect(h.wire.named()).toBe(5000);
    vi.setSystemTime(0);
    vi.advanceTimersByTime(5000);
    expect(h.wire.backoff()).toBe(0);
  });

  it("reads the default jitter source per hold", async () => {
    const random = vi.spyOn(Math, "random").mockReturnValue(1);
    const h = makeWire(() => Promise.resolve(busy()));
    await h.wire.fetch({ url: "/p/", zone: "z" });
    expect(h.wire.backoff()).toBe(1000);
    expect(random).toHaveBeenCalled();
  });

  it("holds a background request in its queue until the window closes", async () => {
    const h = await answered(
      busy(429, { "Retry-After": "2" }),
      envelopeResponse(ENVELOPE),
    );
    await h.send();
    const tick = h.wire.fetch({ url: "/p/", zone: "z", background: true });
    const dropped = await h.wire.fetch({ url: "/p/", zone: "z", background: true });
    expect(dropped.status).toBe("dropped");
    await vi.advanceTimersByTimeAsync(2000 + JITTER_MS - 1);
    expect(h.calls).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    expect((await tick).status).toBe("ok");
    expect(h.calls).toHaveLength(2);
  });

  it("holds a background request through a longer window opened meanwhile", async () => {
    const h = await answered(
      busy(429, { "Retry-After": "2" }),
      busy(503, { "Retry-After": "5" }),
      envelopeResponse(ENVELOPE),
    );
    await h.send();
    const tick = h.wire.fetch({ url: "/p/", zone: "z", background: true });
    await vi.advanceTimersByTimeAsync(1000);
    await h.wire.fetch({ url: "/p/", method: "POST", uid: "u" });
    // The second overload in a row doubles the jitter.
    await vi.advanceTimersByTimeAsync(5000 + 2 * JITTER_MS - 1);
    expect(h.calls).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);
    expect((await tick).status).toBe("ok");
    expect(h.calls).toHaveLength(3);
  });

  it("ends the wait of a dropped background request with its timer", async () => {
    const h = await answered(busy(429, { "Retry-After": "2" }));
    await h.send();
    const timers = vi.getTimerCount();
    const tick = h.wire.fetch({ url: "/p/", queue: "q", background: true });
    expect(vi.getTimerCount()).toBe(timers + 1);
    h.wire.order.abort("q");
    expect((await tick).status).toBe("dropped");
    expect(vi.getTimerCount()).toBe(timers);
    const ended = AbortSignal.abort();
    await expect(h.wire.calm(0, ended)).resolves.toBe(false);
    expect(vi.getTimerCount()).toBe(timers);
  });

  it("sends a mutation at once, as its lock would hold back a submit", async () => {
    const h = await answered(
      busy(429, { "Retry-After": "300" }),
      envelopeResponse(ENVELOPE),
    );
    await h.send();
    const request = { url: "/p/", method: "POST", uid: "u", background: true };
    await expect(h.wire.fetch(request)).resolves.toMatchObject({ status: "ok" });
    expect(h.wire.locked(request)).toBe(false);
  });

  it("drops a held background request filling a swept root before it sends", async () => {
    document.body.innerHTML =
      '<dialog id="d"><div id="b" data-next-boundary="b"></div></dialog>';
    const h = await answered(
      busy(429, { "Retry-After": "2" }),
      envelopeResponse(ENVELOPE),
    );
    await h.send();
    const tick = h.wire.fetch({
      url: "/p/",
      queue: "b",
      boundaries: [document.getElementById("b")!],
      background: true,
    });
    h.wire.order.sweep(document.getElementById("d")!);
    expect((await tick).status).toBe("dropped");
    await vi.advanceTimersByTimeAsync(2000 + JITTER_MS);
    expect(h.calls).toHaveLength(1);
    document.body.innerHTML = "";
  });

  it("holds an unqueued background request until the window closes", async () => {
    const h = await answered(
      busy(429, { "Retry-After": "2" }),
      envelopeResponse(ENVELOPE),
    );
    await h.send();
    const tick = h.wire.fetch({ url: "/p/", background: true });
    await vi.advanceTimersByTimeAsync(2000 + JITTER_MS - 1);
    expect(h.calls).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    expect((await tick).status).toBe("ok");
    expect(h.calls).toHaveLength(2);
  });

  it("drops a held background request a newer one of its zone supersedes", async () => {
    const h = await answered(
      busy(429, { "Retry-After": "2" }),
      envelopeResponse(ENVELOPE),
    );
    await h.send();
    const tick = h.wire.fetch({ url: "/p/", zone: "z", background: true });
    await vi.advanceTimersByTimeAsync(0);
    const fresh = h.wire.fetch({ url: "/p/", zone: "z" });
    expect((await tick).status).toBe("dropped");
    expect((await fresh).status).toBe("ok");
    await vi.advanceTimersByTimeAsync(5000);
    expect(h.calls).toHaveLength(2);
  });
});
