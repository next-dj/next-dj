import { afterEach, describe, expect, it } from "vitest";
import {
  MAX_TIMEOUT_MS,
  REQUEST_TIMEOUT_MS,
  absolute,
  actionUrl,
  assetKey,
  asUrl,
  bare,
  duration,
  linkUrl,
  mime,
  pageOf,
  pollInterval,
  requestTimeout,
  resolveUrl,
  sameOrigin,
  says,
  screenKey,
  streaming,
  uid,
  verdictOf,
  webUrl,
} from "./protocol";
import type { Judged } from "./protocol";

describe("requestTimeout", () => {
  it("keeps a timer-range value and zero, which turns the deadline off", () => {
    expect(requestTimeout(5000)).toBe(5000);
    expect(requestTimeout(0)).toBe(0);
    expect(requestTimeout(MAX_TIMEOUT_MS)).toBe(MAX_TIMEOUT_MS);
  });

  it.each([[undefined], ["5000"], [-1], [Number.NaN], [MAX_TIMEOUT_MS + 1]])(
    "falls back to the default for %s",
    (raw) => {
      expect(requestTimeout(raw)).toBe(REQUEST_TIMEOUT_MS);
    },
  );
});

describe("verdictOf", () => {
  const applied = false;
  const http = (status: number): Judged["error"] => ({
    kind: "http",
    status,
    body: "",
  });
  const envelope = { version: "", ops: [], assets: [], form: null };

  it.each<[verdict: string, name: string, outcome: Judged & { applied: boolean }]>([
    ["answer", "an envelope", { status: "ok", applied, envelope }],
    ["answer", "an invalid form", { status: "invalid", applied, envelope }],
    [
      "answer",
      "an envelope of a refusal",
      { status: "error", applied, envelope, error: http(403) },
    ],
    [
      "answer",
      "an envelope of an overload",
      { status: "error", applied, envelope, error: http(429) },
    ],
    [
      "answer",
      "one the page leaves for",
      { status: "dropped", applied, leaving: true },
    ],
    [
      "refusal",
      "one that asks to leave a page that stays",
      { status: "ok", applied, leaving: false },
    ],
    ["refusal", "a bare 403", { status: "error", applied, error: http(403) }],
    ["silence", "a bare 429", { status: "error", applied, error: http(429) }],
    ["silence", "a bare 500", { status: "error", applied, error: http(500) }],
    [
      "silence",
      "a lost connection",
      { status: "error", applied, error: { kind: "network", error: undefined } },
    ],
    ["silence", "a chunk that failed", { status: "error", applied }],
    ["silence", "a request another one replaced", { status: "dropped", applied }],
  ])("reads as %s %s", (verdict, _name, outcome) => {
    expect(verdictOf(outcome)).toBe(verdict);
  });
});

describe("duration", () => {
  it.each([
    ["250", 250],
    ["250ms", 250],
    ["2s", 2000],
    ["15s", 15000],
    ["0.3s", 300],
    ["1.5ms", 1.5],
    ["0", 0],
  ])("reads %s as %d milliseconds", (raw, ms) => {
    expect(duration(raw)).toBe(ms);
  });

  it.each([[null], [undefined], [""], ["soon"], ["-5"], ["5 s"], [".5s"], ["1.s"]])(
    "reads %s as no duration",
    (raw) => {
      expect(duration(raw)).toBeUndefined();
    },
  );
});

describe("pollInterval", () => {
  it.each([
    ["1000", 1000],
    ["86400000", 86400000],
  ])("accepts the bound %s", (raw, ms) => {
    expect(pollInterval(raw)).toBe(ms);
  });

  it.each([["999"], ["86400001"]])("refuses %s past a bound", (raw) => {
    expect(pollInterval(raw)).toBeNull();
  });
});

describe("streaming", () => {
  it("tells a streamed page by the mark on its root", () => {
    expect(streaming(document)).toBe(false);
    document.body.setAttribute("data-next-streamed", "");
    expect(streaming(document)).toBe(true);
    document.body.removeAttribute("data-next-streamed");
  });
});

describe("the router headers", () => {
  it.each([
    ["clear, no_snapshot", "clear", true],
    ["no_snapshot", "clear", false],
    ["no_snapshot,clear", "clear", true],
    ["unclear", "clear", false],
    [null, "clear", false],
  ])("reads %o for the word %s as %s", (value, word, expected) => {
    const headers = value === null ? {} : { "X-Next-Router": value };
    expect(says(new Response(null, { headers }), word)).toBe(expected);
  });

  it("reads no word off a missing response", () => {
    expect(says(undefined, "clear")).toBe(false);
  });

  it.each([
    [{ "content-type": "application/json; charset=utf-8" }, "application/json"],
    [{}, ""],
  ])("reads the media type off %o as %o", (headers, expected) => {
    expect(mime(new Response(null, { headers }))).toBe(expected);
  });

  it("drops the fragment of a URL and keeps its query", () => {
    expect(bare("/b/?q=1#part#more")).toBe("/b/?q=1");
  });
});

describe("webUrl", () => {
  it.each([
    ["/a/?b=1", `${location.origin}/a/?b=1`],
    ["https://example.com/x", "https://example.com/x"],
    ["http://example.com/x", "http://example.com/x"],
  ])("resolves %j", (url, expected) => {
    expect(webUrl(url, document)).toBe(expected);
  });

  it.each([
    "javascript:alert(1)",
    "JAVASCRIPT:1",
    "data:text/html,x",
    "http://",
    "https://[::1",
  ])("refuses %j", (url) => {
    expect(webUrl(url, document)).toBeUndefined();
  });
});

describe("asUrl", () => {
  it("parses a URL against its base", () => {
    expect(asUrl("/a/?b=1", location.href)?.href).toBe(`${location.origin}/a/?b=1`);
    expect(asUrl("https://example.com/x")?.href).toBe("https://example.com/x");
  });

  it.each(["https://[::1", "http://exa mple.com/", "/a/"])(
    "parses %j with no base as no URL",
    (url) => {
      expect(asUrl(url)).toBeUndefined();
    },
  );
});

describe("sameOrigin", () => {
  it.each([
    ["/a/", `${location.origin}/a/`],
    ["//evil.example/x", `${location.origin}//evil.example/x`],
    [`${location.origin}/b/`, `${location.origin}/b/`],
  ])("resolves %j on this origin", (url, expected) => {
    expect(sameOrigin(url, document)).toBe(expected);
  });

  it.each(["https://elsewhere.example/a/", "https://[::1", "http://exa mple.com/"])(
    "refuses %j",
    (url) => {
      expect(sameOrigin(url, document)).toBeUndefined();
    },
  );
});

describe("resolveUrl", () => {
  // The base goes first, so the address put back resolves on this origin.
  afterEach(() => {
    document.head.innerHTML = "";
    window.history.replaceState(null, "", "/");
  });

  it.each([
    ["ssh/", "/a/1/ssh/"],
    ["../b/", "/a/b/"],
    ["./x", "/a/1/x"],
    ["?q=1", "/a/1/?q=1"],
    ["#top", "/a/1/#top"],
    ["/abs/", "/abs/"],
    ["//evil.example/x", "//evil.example/x"],
    ["ssh/?t=1#top", "/a/1/ssh/?t=1#top"],
  ])("resolves %j from /a/1/ to %j on this origin", (url, path) => {
    window.history.replaceState(null, "", "/a/1/");
    expect(resolveUrl(url, document)).toBe(`${location.origin}${path}`);
  });

  it.each([
    ["?page=2", "//attacker.example/x/?page=2"],
    ["y", "//attacker.example/x/y"],
  ])(
    "keeps %j from a page on the path //attacker.example/x/ on this origin",
    (url, path) => {
      window.history.replaceState(null, "", `${location.origin}//attacker.example/x/`);
      expect(resolveUrl(url, document)).toBe(`${location.origin}${path}`);
    },
  );

  it("keeps a foreign origin for its consumer to refuse", () => {
    expect(resolveUrl("https://elsewhere.example/a/#x", document)).toBe(
      "https://elsewhere.example/a/#x",
    );
  });

  it("resolves a relative URL against the base the page declares", () => {
    window.history.replaceState(null, "", "/a/1/");
    document.head.innerHTML = '<base href="/docs/">';
    expect(resolveUrl("ssh/", document)).toBe(`${location.origin}/docs/ssh/`);
    expect(resolveUrl("/abs/", document)).toBe(`${location.origin}/abs/`);
  });

  it("answers a URL resolved once, so a later push leaves it as it was", () => {
    window.history.replaceState(null, "", "/a/1/");
    const url = resolveUrl("ssh/", document);
    window.history.pushState(null, "", "/a/1/ssh/");
    expect(url).toBe(`${location.origin}/a/1/ssh/`);
    expect(resolveUrl("ssh/", document)).toBe(`${location.origin}/a/1/ssh/ssh/`);
  });

  it.each(["https://[::1", "http://exa mple.com/"])("parses %j as no URL", (url) => {
    expect(resolveUrl(url, document)).toBeUndefined();
  });

  it("brands a URL object as its absolute href", () => {
    expect(absolute(new URL("https://example.com/a/?b=1#c"))).toBe(
      "https://example.com/a/?b=1#c",
    );
  });
});

describe("linkUrl and actionUrl", () => {
  // The base goes first, so the address put back resolves on this origin.
  afterEach(() => {
    document.head.innerHTML = "";
    window.history.replaceState(null, "", "/");
  });

  it.each([
    ["", "ssh/", `${location.origin}/a/1/ssh/`],
    ["", "//shop.example/cart/", `${location.protocol}//shop.example/cart/`],
    ["", "?q=1#c", `${location.origin}/a/1/?q=1#c`],
    ['<base href="https://cdn.example/docs/">', "/abs/", "https://cdn.example/abs/"],
    [
      '<base href="https://cdn.example/docs/">',
      "ssh/",
      "https://cdn.example/docs/ssh/",
    ],
  ])("under %j resolves the markup URL %j as the browser does", (head, raw, url) => {
    window.history.replaceState(null, "", "/a/1/");
    document.head.innerHTML = head;
    expect(linkUrl(raw, document)).toBe(url);
    expect(actionUrl(raw, document)).toBe(url);
  });

  it.each(["https://[::1", "http://exa mple.com/"])("parses %j as no URL", (raw) => {
    expect(linkUrl(raw, document)).toBeUndefined();
    expect(actionUrl(raw, document)).toBeUndefined();
  });

  it("names the page itself for an empty action, whatever base the page declares", () => {
    window.history.replaceState(null, "", "/a/1/?q=1#c");
    document.head.innerHTML = '<base href="https://cdn.example/docs/">';
    expect(actionUrl("", document)).toBe(`${location.origin}/a/1/?q=1#c`);
    expect(linkUrl("", document)).toBe("https://cdn.example/docs/");
  });
});

describe("the page an element sits on", () => {
  it.each([
    ["of a layer", '<dialog data-next-dialog="layer:2"><p></p></dialog>', "layer:2 z"],
    ["of the base page", "<p></p>", " z"],
    ["of a dialog the page opens", "<dialog><p></p></dialog>", " z"],
    ["of a dialog the page marks", "<dialog data-next-dialog><p></p></dialog>", " z"],
    [
      "of a dialog of the page inside a layer",
      '<dialog data-next-dialog="layer:1"><dialog data-next-dialog><p></p></dialog></dialog>',
      "layer:1 z",
    ],
  ])("names an element %s", (_name, html, key) => {
    document.body.innerHTML = html;
    const el = document.querySelector("p")!;
    const layer = document.querySelector('[data-next-dialog^="layer"]');
    expect(pageOf(el)).toBe(layer ?? document.body);
    expect(pageOf(pageOf(el))).toBe(pageOf(el));
    expect(screenKey(el, "z")).toBe(key);
    document.body.innerHTML = "";
  });

  it("names the base page for an element out of the document and for none", () => {
    expect(pageOf(document.createElement("p"))).toBe(document.body);
    expect(screenKey(document.createElement("p"), "z")).toBe(" z");
    expect(screenKey(undefined, "z")).toBe(" z");
  });
});

describe("uid", () => {
  it("draws a new id of the shape the server takes for the number of a form", () => {
    const ids = Array.from({ length: 50 }, uid);
    expect(new Set(ids).size).toBe(50);
    for (const id of ids) expect(id).toMatch(/^[A-Za-z0-9-]{16,128}$/);
  });
});

describe("assetKey", () => {
  it("resolves an asset URL against the page and drops its fragment", () => {
    expect(assetKey("/a.css?v=1#x", document)).toBe(`${location.origin}/a.css?v=1`);
  });

  it("keys a URL that parses as none as itself", () => {
    expect(assetKey("https://[::1", document)).toBe("https://[::1");
  });
});
