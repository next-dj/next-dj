import { describe, expect, it } from "vitest";
import {
  MAX_TIMEOUT_MS,
  REQUEST_TIMEOUT_MS,
  absolute,
  assetKey,
  asUrl,
  bare,
  duration,
  entry,
  entryOf,
  mime,
  pageKey,
  pageOf,
  pollInterval,
  requestTimeout,
  sameOrigin,
  says,
  screenKey,
  streaming,
  uid,
  verdictOf,
  webUrl,
} from "./protocol";
import type { Judged } from "./protocol";
import { resolved } from "./test-doubles";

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
  it.each(["https://example.com/x", "http://example.com/x"])("passes %j", (url) => {
    expect(webUrl(resolved(url))).toBe(url);
  });

  it.each(["javascript:alert(1)", "JAVASCRIPT:1", "data:text/html,x"])(
    "refuses %j",
    (url) => {
      expect(webUrl(resolved(url))).toBeUndefined();
    },
  );

  it("has nothing for a URL that parsed as none", () => {
    expect(webUrl(undefined)).toBeUndefined();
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

it("brands a URL object as its absolute href", () => {
  expect(absolute(new URL("https://example.com/a/?b=1#c"))).toBe(
    "https://example.com/a/?b=1#c",
  );
});

describe("pageKey", () => {
  it("keys a same-origin URL by path and search, a foreign one by itself", () => {
    expect(pageKey(`${location.origin}/a/?b=1#c`, document)).toBe("/a/?b=1");
    expect(pageKey("https://attacker.example/a/", document)).toBe(
      "https://attacker.example/a/",
    );
  });
});

describe("the state of a history entry", () => {
  it("reads back the names it was written with", () => {
    const names = { page: "p", key: "k" };
    expect(entry(names)).toEqual({ next: 1, ...names });
    expect(entryOf(entry(names))).toEqual(names);
    expect(entryOf({ ...entry(names), tab: 2 })).toEqual(names);
  });

  it("takes an entry of a release without page names as a page of its own", () => {
    expect(entryOf({ next: 1, kind: "nav", key: "k" })).toEqual({
      page: "k",
      key: "k",
    });
  });

  it.each([null, 7, "k", [1], { key: "k" }, { next: 2, key: "k" }, { next: 1 }])(
    "reads no names off %j, which another script wrote",
    (state) => {
      expect(entryOf(state)).toBeUndefined();
    },
  );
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
