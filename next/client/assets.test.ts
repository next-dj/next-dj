import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createAssets, nativeLinkLoader } from "./assets";
import type { AssetsDeps, LinkLoader } from "./assets";
import type { Asset } from "./apply";
import type { LeavesDeps } from "./leave";
import { PlainWire, fireOf, leavesOf, memorySession } from "./test-doubles";
import type { Clock } from "./wire";

interface Dispatched {
  event: string;
  detail: Record<string, unknown>;
}

function fakeClock(): Clock {
  return { now: () => 0, setTimeout: () => 1, clearTimeout: () => undefined };
}

function css(url: string): Asset {
  return { kind: "css", url, load: "link" };
}

// An inline body spells its verb out only when the kind's wrapper is the
// element the runtime builds, so a body without a load carries no verb.
function inlineCss(body: string): Asset {
  return { kind: "css", url: "", inline: body, load: "link" };
}

function inlineJs(body: string): Asset {
  return { kind: "js", url: "", inline: body, load: "script" };
}

// The module verb builds a typed script no inline wrapper can name, so no
// built-in kind produces this pair unless a source spells the verb out.
function inlineModule(body: string): Asset {
  return { kind: "module", url: "", inline: body, load: "module" };
}

function makeAssets({
  reload = () => undefined,
  session = memorySession(),
  backoff,
  ...over
}: Partial<
  Omit<AssetsDeps, "leaves"> & Pick<LeavesDeps, "reload" | "session" | "backoff">
> = {}) {
  const leaves = leavesOf({ reload, session, ...(backoff && { backoff }) });
  const dispatched: Dispatched[] = [];
  const loaded: string[] = [];
  const loadLink: LinkLoader = (url, _nonce, done) => {
    loaded.push(url);
    done(true);
  };
  const assets = createAssets({
    fire: fireOf((event, detail) => dispatched.push({ event, detail })),
    document,
    clock: fakeClock(),
    loadLink,
    leaves,
    cssTimeoutMs: 10,
    ...over,
  });
  return { assets, dispatched, loaded, leaves };
}

describe("assets registry and delta", () => {
  beforeEach(() => {
    document.head.innerHTML = "";
    document.body.innerHTML = "";
  });

  it("seeds from the DOM and only loads the delta", () => {
    document.head.innerHTML = '<link rel="stylesheet" href="http://x/a.css">';
    const { assets, loaded } = makeAssets();
    assets.seed();
    assets.loadCss([css("http://x/a.css"), css("http://x/b.css")], () => undefined);
    expect(loaded).toEqual(["http://x/b.css"]);
  });

  it("empties the registry on reset and loads a seeded url again", () => {
    document.head.innerHTML = '<link rel="stylesheet" href="http://x/kept.css">';
    const { assets, loaded } = makeAssets();
    assets.seed();
    assets._reset();
    // Reset drops the registry but keeps the seeded flag, so no rescan restores
    // the key and the sheet on the page counts as missing again.
    assets.loadCss([css("http://x/kept.css")], () => undefined);
    expect(loaded).toEqual(["http://x/kept.css"]);
  });

  it("seeds script srcs so the js delta skips an already-loaded script", () => {
    document.head.innerHTML = '<script src="http://x/seeded.js"></script>';
    const { assets } = makeAssets();
    assets.seed();
    assets.loadJs([{ kind: "js", url: "http://x/seeded.js", load: "script" }]);
    expect(
      document.head.querySelectorAll('script[src="http://x/seeded.js"]'),
    ).toHaveLength(1);
  });

  it("does not insert a module the server already rendered into the page", () => {
    document.head.innerHTML =
      '<script type="module" src="http://x/island.mjs"></script>';
    const { assets } = makeAssets();
    assets.seed();
    assets.loadJs([{ kind: "module", url: "http://x/island.mjs", load: "module" }]);
    expect(
      document.head.querySelectorAll('script[src="http://x/island.mjs"]'),
    ).toHaveLength(1);
  });

  it("scans on the first js delta when nobody seeded the registry", () => {
    document.head.innerHTML =
      '<script type="module" src="http://x/island.mjs"></script>';
    const { assets } = makeAssets();
    assets.loadJs([{ kind: "module", url: "http://x/island.mjs", load: "module" }]);
    expect(
      document.head.querySelectorAll('script[src="http://x/island.mjs"]'),
    ).toHaveLength(1);
  });

  it("scans on the first css delta when nobody seeded the registry", () => {
    document.head.innerHTML = '<link rel="stylesheet" href="http://x/a.css">';
    const { assets, loaded } = makeAssets();
    assets.loadCss([css("http://x/a.css")], () => undefined);
    expect(loaded).toEqual([]);
  });

  it("takes the lazy first scan once, not on every delta", () => {
    const { assets } = makeAssets();
    assets.loadJs([{ kind: "js", url: "http://x/first.js", load: "script" }]);
    const scan = vi.spyOn(document, "querySelectorAll");
    assets.loadJs([{ kind: "js", url: "http://x/second.js", load: "script" }]);
    assets.loadCss([css("http://x/second.css")], () => undefined);
    expect(scan).not.toHaveBeenCalled();
  });

  it("leaves the page scope of a sheet to the router", () => {
    const urls: string[] = [];
    const loadLink: LinkLoader = (url, _nonce, done) => {
      urls.push(url);
      done(true);
    };
    const { assets } = makeAssets({ loadLink });
    assets.loadCss(
      [
        { ...css("http://x/page.css"), scope: "page" },
        { ...inlineCss(".p{}"), scope: "page" },
      ],
      () => undefined,
    );
    expect(urls).toEqual(["http://x/page.css"]);
    const style = document.head.querySelector("style")!;
    expect(style.hasAttribute("data-next-asset")).toBe(false);
  });

  it("seeds an inline style so the inline css delta skips it", () => {
    document.head.innerHTML = "<style>.z{}</style>";
    const { assets } = makeAssets();
    assets.seed();
    assets.loadCss([inlineCss(".z{}")], () => undefined);
    expect(document.head.querySelectorAll("style")).toHaveLength(1);
  });

  it("seeds an inline script so the inline js delta does not re-execute it", () => {
    document.head.innerHTML = "<script>void 0</script>";
    const { assets } = makeAssets();
    assets.seed();
    assets.loadJs([inlineJs("void 0")]);
    expect(document.head.querySelectorAll("script:not([src])")).toHaveLength(1);
  });

  it("seeds inline bodies from the body, not just the head", () => {
    document.body.innerHTML = "<style>.b{}</style><script>void 1</script>";
    const { assets } = makeAssets();
    assets.seed();
    assets.loadCss([inlineCss(".b{}")], () => undefined);
    assets.loadJs([inlineJs("void 1")]);
    expect(document.head.querySelectorAll("style")).toHaveLength(0);
    expect(document.head.querySelectorAll("script:not([src])")).toHaveLength(0);
  });

  it("inserts an inline asset that omits url entirely", () => {
    const { assets, loaded } = makeAssets();
    const done = vi.fn();
    assets.loadCss([{ kind: "css", inline: ".n{}", load: "link" } as Asset], done);
    assets.loadJs([{ kind: "js", inline: "void 2", load: "script" } as Asset]);
    expect(document.head.querySelector("style")!.textContent).toBe(".n{}");
    expect(document.head.querySelector("script:not([src])")!.textContent).toBe(
      "void 2",
    );
    expect(loaded).toEqual([]);
    expect(done).toHaveBeenCalledTimes(1);
  });

  it("still inserts an inline body that differs from the seeded one", () => {
    document.head.innerHTML = "<style>.z{}</style>";
    const { assets } = makeAssets();
    assets.seed();
    assets.loadCss([inlineCss(".y{}")], () => undefined);
    expect(document.head.querySelectorAll("style")).toHaveLength(2);
  });

  it("gates the done callback until the last of several sheets settles", () => {
    const settlers: ((ok: boolean) => void)[] = [];
    const loadLink: LinkLoader = (_url, _nonce, done) => settlers.push(done);
    const { assets } = makeAssets({ loadLink });
    const done = vi.fn();
    assets.loadCss([css("http://x/one.css"), css("http://x/two.css")], done);
    expect(done).not.toHaveBeenCalled();
    settlers[0]!(true);
    expect(done).not.toHaveBeenCalled();
    settlers[1]!(true);
    expect(done).toHaveBeenCalledTimes(1);
  });

  it("fires one partial:error even when several sheets fail", () => {
    const settlers: ((ok: boolean) => void)[] = [];
    const loadLink: LinkLoader = (_url, _nonce, done) => settlers.push(done);
    const { assets, dispatched } = makeAssets({ loadLink });
    const done = vi.fn();
    assets.loadCss([css("http://x/a.css"), css("http://x/b.css")], done);
    settlers[0]!(false);
    settlers[1]!(false);
    expect(done).toHaveBeenCalledTimes(1);
    const errors = dispatched.filter((d) => d.event === "partial:error");
    expect(errors).toHaveLength(1);
    expect(errors[0]!.detail.kind).toBe("asset");
  });

  it("holds a second delta naming a loading sheet until that load settles", () => {
    const settlers: ((ok: boolean) => void)[] = [];
    const loadLink: LinkLoader = (_url, _nonce, done) => settlers.push(done);
    const { assets } = makeAssets({ loadLink });
    const first = vi.fn();
    const second = vi.fn();
    assets.loadCss([css("http://x/slow.css")], first);
    assets.loadCss([css("http://x/slow.css")], second);
    expect(settlers).toHaveLength(1);
    expect(second).not.toHaveBeenCalled();
    settlers[0]!(true);
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledTimes(1);
  });

  it("reports the styling gap to a delta that waited on a sheet that failed", () => {
    const settlers: ((ok: boolean) => void)[] = [];
    const loadLink: LinkLoader = (_url, _nonce, done) => settlers.push(done);
    const { assets, dispatched } = makeAssets({ loadLink });
    const second = vi.fn();
    assets.loadCss([css("http://x/gone.css")], () => undefined);
    assets.loadCss([css("http://x/gone.css")], second);
    settlers[0]!(false);
    expect(second).toHaveBeenCalledTimes(1);
    expect(dispatched.filter((d) => d.event === "partial:error")).toHaveLength(2);
  });

  it("names the zones of the envelope on a stylesheet failure", () => {
    const loadLink: LinkLoader = (_url, _nonce, done) => done(false);
    const { assets, dispatched } = makeAssets({ loadLink });
    assets.loadCss([css("http://x/broken.css")], () => undefined, ["cart"]);
    const error = dispatched.find((d) => d.event === "partial:error")!.detail;
    expect(error).toEqual({
      kind: "asset",
      error: expect.any(Error),
      zones: ["cart"],
    });
  });

  it("stops holding a delta once the sheet it names has settled", () => {
    const { assets, loaded } = makeAssets();
    assets.loadCss([css("http://x/done.css")], () => undefined);
    const later = vi.fn();
    assets.loadCss([css("http://x/done.css")], later);
    expect(loaded).toEqual(["http://x/done.css"]);
    expect(later).toHaveBeenCalledTimes(1);
  });

  it("inserts a doubled sheet once and runs done once it settles", () => {
    const settlers: ((ok: boolean) => void)[] = [];
    const loadLink: LinkLoader = (_url, _nonce, done) => settlers.push(done);
    const { assets } = makeAssets({ loadLink });
    const done = vi.fn();
    assets.loadCss([css("http://x/twice.css"), css("http://x/twice.css")], done);
    expect(settlers).toHaveLength(1);
    settlers[0]!(true);
    expect(done).toHaveBeenCalledTimes(1);
  });

  it("keeps a load keyed after reset when the load before it settles late", () => {
    const settlers: ((ok: boolean) => void)[] = [];
    const loadLink: LinkLoader = (_url, _nonce, done) => settlers.push(done);
    const { assets } = makeAssets({ loadLink });
    const stale = vi.fn();
    const fresh = vi.fn();
    const later = vi.fn();
    assets.loadCss([css("http://x/again.css")], stale);
    assets._reset();
    assets.loadCss([css("http://x/again.css")], fresh);
    expect(settlers).toHaveLength(2);
    settlers[0]!(true);
    expect(stale).toHaveBeenCalledTimes(1);
    expect(fresh).not.toHaveBeenCalled();
    assets.loadCss([css("http://x/again.css")], later);
    expect(later).not.toHaveBeenCalled();
    settlers[1]!(true);
    expect(fresh).toHaveBeenCalledTimes(1);
    expect(later).toHaveBeenCalledTimes(1);
  });

  it("calls done synchronously when nothing is missing", () => {
    const { assets } = makeAssets();
    const done = vi.fn();
    assets.loadCss([], done);
    expect(done).toHaveBeenCalledTimes(1);
  });

  it("applies ops anyway and fires partial:error on a css error", () => {
    const loadLink: LinkLoader = (_url, _nonce, done) => done(false);
    const { assets, dispatched } = makeAssets({ loadLink });
    const done = vi.fn();
    assets.loadCss([css("http://x/late.css")], done);
    expect(done).toHaveBeenCalledTimes(1);
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(true);
  });

  it("inserts js once per url after the ops", () => {
    const { assets } = makeAssets();
    assets.loadJs([{ kind: "js", url: "http://x/w.js", load: "script" }]);
    assets.loadJs([{ kind: "js", url: "http://x/w.js", load: "script" }]);
    const scripts = document.head.querySelectorAll('script[src="http://x/w.js"]');
    expect(scripts.length).toBe(1);
  });

  it("ignores a malformed manifest entry", () => {
    const { assets, loaded } = makeAssets();
    assets.loadCss([{ kind: "css" } as never, css("http://x/ok.css")], () => undefined);
    expect(loaded).toEqual(["http://x/ok.css"]);
  });

  it("keys a manifest url that parses as no URL as itself", () => {
    const { assets, loaded } = makeAssets();
    assets.loadCss([css("https://[::1")], () => undefined);
    assets.loadCss([css("https://[::1")], () => undefined);
    expect(loaded).toEqual(["https://[::1"]);
  });

  it("only loads the css kind from a mixed manifest", () => {
    const { assets, loaded } = makeAssets();
    assets.loadCss(
      [{ kind: "js", url: "http://x/j.js", load: "script" }, css("http://x/s.css")],
      () => undefined,
    );
    expect(loaded).toEqual(["http://x/s.css"]);
  });

  it("injects an inline style with the body and skips the link loader", () => {
    const { assets, loaded } = makeAssets();
    const done = vi.fn();
    assets.loadCss([inlineCss(".z{color:red}")], done);
    const style = document.head.querySelector("style")!;
    expect(style.textContent).toBe(".z{color:red}");
    expect(loaded).toEqual([]);
    expect(done).toHaveBeenCalledTimes(1);
  });

  it("dedupes an inline style by body across applies", () => {
    const { assets } = makeAssets();
    const inline = inlineCss(".z{color:red}");
    assets.loadCss([inline], () => undefined);
    assets.loadCss([inline], () => undefined);
    expect(document.head.querySelectorAll("style")).toHaveLength(1);
  });

  it("injects an inline script with its body as textContent", () => {
    const { assets } = makeAssets();
    assets.loadJs([inlineJs("globalThis.__x = 1")]);
    const script = document.head.querySelector("script:not([src])")!;
    expect(script.textContent).toBe("globalThis.__x = 1");
  });

  it("dedupes an inline script by body across applies", () => {
    const { assets } = makeAssets();
    const inline = inlineJs("globalThis.__x = 1");
    assets.loadJs([inline]);
    assets.loadJs([inline]);
    expect(document.head.querySelectorAll("script:not([src])")).toHaveLength(1);
  });

  it("keeps inline and url assets of the same kind apart", () => {
    const { assets, loaded } = makeAssets();
    assets.loadCss(
      [inlineCss(".z{color:red}"), css("http://x/u.css")],
      () => undefined,
    );
    expect(document.head.querySelector("style")!.textContent).toBe(".z{color:red}");
    expect(loaded).toEqual(["http://x/u.css"]);
  });

  it("inserts a module as a type=module script kept in order", () => {
    const { assets } = makeAssets();
    assets.loadJs([{ kind: "module", url: "http://x/island.mjs", load: "module" }]);
    const script = document.head.querySelector<HTMLScriptElement>(
      'script[src="http://x/island.mjs"]',
    )!;
    expect(script.type).toBe("module");
    expect(script.async).toBe(false);
  });

  it("inserts a classic script without the module type", () => {
    const { assets } = makeAssets();
    assets.loadJs([{ kind: "js", url: "http://x/plain.js", load: "script" }]);
    const script = document.head.querySelector<HTMLScriptElement>(
      'script[src="http://x/plain.js"]',
    )!;
    expect(script.type).toBe("");
    expect(script.async).toBe(false);
  });

  it("inserts scripts and modules in manifest order", () => {
    const { assets } = makeAssets();
    assets.loadJs([
      { kind: "module", url: "http://x/first.mjs", load: "module" },
      { kind: "js", url: "http://x/second.js", load: "script" },
      { kind: "module", url: "http://x/third.mjs", load: "module" },
    ]);
    const srcs = Array.from(
      document.head.querySelectorAll<HTMLScriptElement>("script[src]"),
    ).map((script) => script.src);
    expect(srcs).toEqual([
      "http://x/first.mjs",
      "http://x/second.js",
      "http://x/third.mjs",
    ]);
  });

  it("loads a custom kind by the verb the server derived for it", () => {
    const { assets, loaded } = makeAssets();
    assets.loadCss(
      [{ kind: "theme", url: "http://x/theme.css", load: "link" }],
      () => undefined,
    );
    assets.loadJs([
      { kind: "island", url: "http://x/island.js", load: "script" },
      { kind: "widget", url: "http://x/widget.js", load: "module" },
    ]);
    expect(loaded).toEqual(["http://x/theme.css"]);
    expect(
      document.head.querySelector<HTMLScriptElement>(
        'script[src="http://x/island.js"]',
      )!.type,
    ).toBe("");
    expect(
      document.head.querySelector<HTMLScriptElement>(
        'script[src="http://x/widget.js"]',
      )!.type,
    ).toBe("module");
  });

  it("skips a kind whose renderer left no verb on the wire", () => {
    const { assets, loaded } = makeAssets();
    const done = vi.fn();
    assets.loadCss([{ kind: "wasm", url: "http://x/lib.wasm" }], done);
    assets.loadJs([{ kind: "wasm", url: "http://x/lib.wasm" }]);
    expect(loaded).toEqual([]);
    expect(document.head.querySelectorAll("script")).toHaveLength(0);
    expect(done).toHaveBeenCalledTimes(1);
  });

  it("takes the verb from the server, whatever the kind name says", () => {
    const { assets, loaded } = makeAssets();
    assets.loadCss(
      [{ kind: "js", url: "http://x/odd.css", load: "link" }],
      () => undefined,
    );
    // A url of its own, so only the verb guard can keep it out of the head.
    assets.loadJs([{ kind: "js", url: "http://x/other.css", load: "link" }]);
    expect(loaded).toEqual(["http://x/odd.css"]);
    expect(document.head.querySelectorAll("script")).toHaveLength(0);
  });

  it("injects an inline module as a type=module script", () => {
    const { assets } = makeAssets();
    assets.loadJs([inlineModule("mount()")]);
    const script = document.head.querySelector<HTMLScriptElement>("script:not([src])")!;
    expect(script.type).toBe("module");
    expect(script.textContent).toBe("mount()");
  });

  it("leaves an inline body of the module kind alone when no verb spells it out", () => {
    // The module kind registers no inline wrapper, so the server withholds the
    // verb and a type=module script here would execute what a render only prints.
    const { assets } = makeAssets();
    assets.loadJs([{ kind: "module", url: "", inline: "mount()" }]);
    expect(document.head.querySelectorAll("script")).toHaveLength(0);
  });

  it("seeds an inline module so the inline module delta does not re-run it", () => {
    document.head.innerHTML = '<script type="module">mount()</script>';
    const { assets } = makeAssets();
    assets.seed();
    assets.loadJs([inlineModule("mount()")]);
    expect(document.head.querySelectorAll("script:not([src])")).toHaveLength(1);
  });

  it("keeps an inline module and an inline script with the same body apart", () => {
    document.head.innerHTML = "<script>mount()</script>";
    const { assets } = makeAssets();
    assets.seed();
    // The seeded body ran as a classic script, so the module form still inserts.
    assets.loadJs([inlineModule("mount()")]);
    const scripts =
      document.head.querySelectorAll<HTMLScriptElement>("script:not([src])");
    expect(scripts).toHaveLength(2);
    expect(scripts[1]!.type).toBe("module");
  });

  it("dedupes an inline module by body across applies", () => {
    const { assets } = makeAssets();
    const inline = inlineModule("mount()");
    assets.loadJs([inline]);
    assets.loadJs([inline]);
    expect(document.head.querySelectorAll("script:not([src])")).toHaveLength(1);
  });

  it("copies the bootstrap nonce onto inserted scripts", () => {
    const boot = document.createElement("script");
    boot.nonce = "nonce-7a3f";
    Object.defineProperty(document, "currentScript", {
      value: boot,
      configurable: true,
    });
    const { assets } = makeAssets();
    Object.defineProperty(document, "currentScript", {
      value: null,
      configurable: true,
    });
    assets.loadJs([{ kind: "js", url: "http://x/n.js", load: "script" }]);
    const script = document.head.querySelector<HTMLScriptElement>(
      'script[src="http://x/n.js"]',
    )!;
    expect(script.nonce).toBe("nonce-7a3f");
  });

  it("reads the nonce off a nonced script when a module runtime has no currentScript", () => {
    const boot = document.createElement("script");
    boot.type = "module";
    boot.setAttribute("nonce", "nonce-mod");
    document.head.append(boot);
    const { assets } = makeAssets();
    boot.remove();
    assets.loadJs([{ kind: "js", url: "http://x/m.js", load: "script" }]);
    expect(
      document.head.querySelector<HTMLScriptElement>('script[src="http://x/m.js"]')!
        .nonce,
    ).toBe("nonce-mod");
  });

  it("copies the bootstrap nonce onto inline assets", () => {
    const boot = document.createElement("script");
    boot.nonce = "nonce-7a3f";
    Object.defineProperty(document, "currentScript", {
      value: boot,
      configurable: true,
    });
    const { assets } = makeAssets();
    Object.defineProperty(document, "currentScript", {
      value: null,
      configurable: true,
    });
    assets.loadCss([inlineCss(".z{}")], () => undefined);
    assets.loadJs([inlineJs("void 0")]);
    expect(document.head.querySelector<HTMLStyleElement>("style")!.nonce).toBe(
      "nonce-7a3f",
    );
    expect(
      document.head.querySelector<HTMLScriptElement>("script:not([src])")!.nonce,
    ).toBe("nonce-7a3f");
  });
});

describe("url dedup keys", () => {
  beforeEach(() => {
    document.head.innerHTML = "";
    document.body.innerHTML = "";
  });

  function absolute(path: string): string {
    return new URL(path, document.baseURI).href;
  }

  it("does not re-insert server-rendered assets a relative manifest names", () => {
    document.head.innerHTML =
      '<link rel="stylesheet" href="/static/x.css">' +
      '<script type="module" src="/static/m.js"></script>';
    const { assets, loaded } = makeAssets();
    assets.seed();
    assets.loadCss([css("/static/x.css")], () => undefined);
    assets.loadJs([{ kind: "module", url: "/static/m.js", load: "module" }]);
    expect(loaded).toEqual([]);
    expect(document.head.querySelectorAll("link")).toHaveLength(1);
    expect(document.head.querySelectorAll("script[src]")).toHaveLength(1);
  });

  it("dedupes an absolute manifest url against a relative document one", () => {
    document.head.innerHTML =
      '<link rel="stylesheet" href="/static/a.css">' +
      '<script src="/static/a.js"></script>';
    const { assets, loaded } = makeAssets();
    assets.seed();
    assets.loadCss([css(absolute("/static/a.css"))], () => undefined);
    assets.loadJs([{ kind: "js", url: absolute("/static/a.js") }]);
    expect(loaded).toEqual([]);
    expect(document.head.querySelectorAll("script[src]")).toHaveLength(1);
  });

  it("dedupes a relative manifest url against an absolute document one", () => {
    document.head.innerHTML =
      `<link rel="stylesheet" href="${absolute("/static/b.css")}">` +
      `<script src="${absolute("/static/b.js")}"></script>`;
    const { assets, loaded } = makeAssets();
    assets.seed();
    assets.loadCss([css("/static/b.css")], () => undefined);
    assets.loadJs([{ kind: "js", url: "/static/b.js", load: "script" }]);
    expect(loaded).toEqual([]);
    expect(document.head.querySelectorAll("script[src]")).toHaveLength(1);
  });

  it("dedupes a manifest path with no leading slash", () => {
    document.head.innerHTML = `<link rel="stylesheet" href="${absolute("static/r.css")}">`;
    const { assets, loaded } = makeAssets();
    assets.seed();
    assets.loadCss([css("static/r.css")], () => undefined);
    expect(loaded).toEqual([]);
  });

  it("dedupes a cross-origin cdn url", () => {
    document.head.innerHTML =
      '<link rel="stylesheet" href="https://cdn.example.com/p.css">';
    const { assets, loaded } = makeAssets();
    assets.seed();
    assets.loadCss([css("https://cdn.example.com/p.css")], () => undefined);
    expect(loaded).toEqual([]);
  });

  it("dedupes a protocol-relative manifest url", () => {
    document.head.innerHTML = `<link rel="stylesheet" href="${absolute("//cdn.example.com/q.css")}">`;
    const { assets, loaded } = makeAssets();
    assets.seed();
    assets.loadCss([css("//cdn.example.com/q.css")], () => undefined);
    expect(loaded).toEqual([]);
  });

  it("resolves the key against <base href> rather than the location", () => {
    document.head.innerHTML =
      '<base href="http://cdn.example.com/build/">' +
      '<script type="module" src="http://cdn.example.com/build/app.mjs"></script>';
    const { assets } = makeAssets();
    assets.seed();
    // Keyed against the location, or the relative url would evaluate twice.
    assets.loadJs([{ kind: "module", url: "app.mjs", load: "module" }]);
    expect(document.head.querySelectorAll("script[src]")).toHaveLength(1);
  });

  it("keeps a version query part of the asset identity", () => {
    const { assets, loaded } = makeAssets();
    assets.loadCss(
      [css("/static/x.css?v=1"), css("/static/x.css?v=2")],
      () => undefined,
    );
    expect(loaded).toEqual(["/static/x.css?v=1", "/static/x.css?v=2"]);
  });

  it("keeps a fragment out of the asset identity", () => {
    const { assets } = makeAssets();
    assets.loadJs([
      { kind: "module", url: "/static/m.js#zone-a", load: "module" },
      { kind: "module", url: "/static/m.js#zone-b", load: "module" },
    ]);
    expect(document.head.querySelectorAll("script[src]")).toHaveLength(1);
  });

  it("skips a stylesheet entry whose url is empty rather than keying the page", () => {
    const { assets, loaded } = makeAssets();
    // An empty url resolves to the document itself, so the entry would fetch the
    // page as a stylesheet and claim a real asset's key.
    assets.loadCss(
      [{ kind: "css", url: "", load: "link" }, css(document.baseURI)],
      () => undefined,
    );
    expect(loaded).toEqual([document.baseURI]);
  });

  it("skips a script entry whose url is empty rather than keying the page", () => {
    const { assets } = makeAssets();
    assets.loadJs([
      { kind: "js", url: "", load: "script" },
      { kind: "js", url: document.baseURI, load: "script" },
    ]);
    const srcs = Array.from(
      document.head.querySelectorAll<HTMLScriptElement>("script[src]"),
    ).map((script) => script.getAttribute("src"));
    expect(srcs).toEqual([document.baseURI]);
  });

  it("keys an unresolvable manifest url by its raw string", () => {
    const { assets, loaded } = makeAssets();
    assets.loadCss([css("http://"), css("http://")], () => undefined);
    assets.loadJs([
      { kind: "js", url: "https://", load: "script" },
      { kind: "js", url: "https://", load: "script" },
    ]);
    expect(loaded).toEqual(["http://"]);
    expect(document.head.querySelectorAll("script[src]")).toHaveLength(1);
  });
});

describe("seeding across the parse window", () => {
  // seed() runs while the parser is still mid-document, above the asset tags.
  function readyState(state: DocumentReadyState): void {
    Object.defineProperty(document, "readyState", {
      value: state,
      configurable: true,
    });
  }

  function parseTag(html: string): void {
    document.head.insertAdjacentHTML("beforeend", html);
  }

  function finishParsing(): void {
    readyState("interactive");
    document.dispatchEvent(new Event("DOMContentLoaded"));
  }

  beforeEach(() => {
    document.head.innerHTML = "";
    document.body.innerHTML = "";
    readyState("loading");
  });

  afterEach(() => {
    Reflect.deleteProperty(document, "readyState");
  });

  it("seeds a module parsed after the bootstrap ran", () => {
    const { assets } = makeAssets();
    assets.seed();
    parseTag('<script type="module" src="/static/m.js"></script>');
    finishParsing();
    assets.loadJs([{ kind: "module", url: "/static/m.js", load: "module" }]);
    expect(document.querySelectorAll('script[src="/static/m.js"]')).toHaveLength(1);
  });

  it("seeds a classic script parsed after the bootstrap ran", () => {
    const { assets } = makeAssets();
    assets.seed();
    parseTag('<script src="/static/c.js"></script>');
    finishParsing();
    assets.loadJs([{ kind: "js", url: "/static/c.js", load: "script" }]);
    expect(document.querySelectorAll('script[src="/static/c.js"]')).toHaveLength(1);
  });

  it("seeds a stylesheet parsed after the bootstrap ran", () => {
    const { assets, loaded } = makeAssets();
    assets.seed();
    parseTag('<link rel="stylesheet" href="/static/late.css">');
    finishParsing();
    assets.loadCss([css("/static/late.css")], () => undefined);
    expect(loaded).toEqual([]);
  });

  it("defers a js delta taken inside the window to the end of the parse", () => {
    const { assets } = makeAssets();
    assets.seed();
    parseTag('<script type="module" src="/static/w.js"></script>');
    assets.loadJs([{ kind: "module", url: "/static/w.js", load: "module" }]);
    // The delta waits, so the module is not evaluated a second time.
    expect(document.querySelectorAll('script[src="/static/w.js"]')).toHaveLength(1);
    finishParsing();
    expect(document.querySelectorAll('script[src="/static/w.js"]')).toHaveLength(1);
  });

  it("defers a stylesheet delta taken inside the window to the end of the parse", () => {
    const { assets, loaded } = makeAssets();
    // Seeded up front, so a load zone firing mid-parse holds its delta until the
    // whole document has arrived instead of reading the unparsed tail as missing.
    assets.seed();
    parseTag('<link rel="stylesheet" href="/static/mid.css">');
    assets.loadCss([css("/static/mid.css")], () => undefined);
    finishParsing();
    expect(loaded).toEqual([]);
  });

  it("re-seeds for a deferred script running before DOMContentLoaded", () => {
    const { assets } = makeAssets();
    assets.seed();
    parseTag('<script src="/static/d.js"></script>');
    // readyState flipped but the event has not fired, so the catch-up gates the rescan.
    readyState("interactive");
    assets.loadJs([{ kind: "js", url: "/static/d.js", load: "script" }]);
    expect(document.querySelectorAll('script[src="/static/d.js"]')).toHaveLength(1);
  });

  it("holds the js delta until parsing ends, seeing a tag parsed after seed", () => {
    // A lazy load zone GETs mid-parse for a script the parser has not reached, so
    // an eager delta doubles it. Deferred to DOMContentLoaded, the scan sees it.
    const { assets } = makeAssets();
    assets.seed();
    assets.loadJs([{ kind: "js", url: "/static/react-dom.js", load: "script" }]);
    parseTag('<script src="/static/react-dom.js"></script>');
    finishParsing();
    expect(
      document.querySelectorAll('script[src="/static/react-dom.js"]'),
    ).toHaveLength(1);
  });

  it("runs a delta at once on a streamed page that is still parsing", () => {
    const { assets, loaded } = makeAssets();
    const done = vi.fn();
    assets.seed();
    parseTag('<link rel="stylesheet" href="/static/shell.css">');
    document.documentElement.setAttribute("data-next-streamed", "");
    assets.loadCss([css("/static/shell.css"), css("/static/reload.css")], done);
    assets.loadJs([{ kind: "js", url: "/static/reload.js", load: "script" }]);
    document.documentElement.removeAttribute("data-next-streamed");
    expect(loaded).toEqual(["/static/reload.css"]);
    expect(done).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll('script[src="/static/reload.js"]')).toHaveLength(
      1,
    );
  });

  it("holds the css delta and its done until parsing ends", () => {
    const { assets, loaded } = makeAssets();
    const done = vi.fn();
    assets.seed();
    assets.loadCss([css("/static/mid.css")], done);
    // The sheet is still parsing when the load zone answers, so the delta and
    // the done that runs the ops both wait for the whole document.
    expect(done).not.toHaveBeenCalled();
    parseTag('<link rel="stylesheet" href="/static/mid.css">');
    finishParsing();
    expect(loaded).toEqual([]);
    expect(done).toHaveBeenCalledTimes(1);
  });

  it("drops a deferred asset phase on reset so it never fires after parsing", () => {
    const { assets } = makeAssets();
    assets.seed();
    assets.loadJs([{ kind: "js", url: "/static/orphan.js", load: "script" }]);
    assets._reset();
    finishParsing();
    expect(document.querySelectorAll('script[src="/static/orphan.js"]')).toHaveLength(
      0,
    );
  });

  it("stops rescanning once the document has finished parsing", () => {
    const { assets } = makeAssets();
    assets.seed();
    finishParsing();
    const scan = vi.spyOn(document, "querySelectorAll");
    assets.loadJs([{ kind: "js", url: "/static/after.js", load: "script" }]);
    assets.loadCss([css("/static/after.css")], () => undefined);
    expect(scan).not.toHaveBeenCalled();
  });

  it("never watches a document that is already parsed", () => {
    readyState("complete");
    const listen = vi.spyOn(document, "addEventListener");
    const { assets } = makeAssets();
    assets.seed();
    expect(listen).not.toHaveBeenCalled();
  });

  it("watches the parse window once across repeated seeds", () => {
    const listen = vi.spyOn(document, "addEventListener");
    const { assets } = makeAssets();
    assets.seed();
    assets.seed();
    expect(
      listen.mock.calls.filter(([type]) => type === "DOMContentLoaded"),
    ).toHaveLength(1);
  });

  it("drops the catch-up listener on reset", () => {
    const listen = vi.spyOn(document, "addEventListener");
    const forget = vi.spyOn(document, "removeEventListener");
    const { assets } = makeAssets();
    assets.seed();
    assets._reset();
    const handler = listen.mock.calls.find(([type]) => type === "DOMContentLoaded")![1];
    expect(forget).toHaveBeenCalledWith("DOMContentLoaded", handler);
    parseTag('<script src="/static/dead.js"></script>');
    finishParsing();
    assets.loadJs([{ kind: "js", url: "/static/dead.js", load: "script" }]);
    expect(document.querySelectorAll('script[src="/static/dead.js"]')).toHaveLength(2);
  });

  it("resets a settled registry without a listener to drop", () => {
    readyState("complete");
    const forget = vi.spyOn(document, "removeEventListener");
    const { assets } = makeAssets();
    assets.seed();
    assets._reset();
    expect(forget).not.toHaveBeenCalled();
  });

  it("seeds what a streamed page parsed between two deltas", async () => {
    const { assets, loaded } = makeAssets();
    assets.seed();
    document.body.setAttribute("data-next-streamed", "");
    assets.loadCss([css("/static/chunk.css")], () => undefined);
    await Promise.resolve();
    parseTag('<link rel="stylesheet" href="/static/tail.css">');
    assets.loadCss([css("/static/tail.css")], () => undefined);
    document.body.removeAttribute("data-next-streamed");
    expect(loaded).toEqual(["/static/chunk.css"]);
  });

  const SCRIPT: Asset = { kind: "js", url: "/static/chunk.js", load: "script" };

  function scansOf(run: (assets: ReturnType<typeof makeAssets>["assets"]) => void) {
    const pending: ((ok: boolean) => void)[] = [];
    const { assets } = makeAssets({
      loadLink: (_url, _nonce, done) => void pending.push(done),
    });
    assets.seed();
    document.body.setAttribute("data-next-streamed", "");
    const scans = vi.spyOn(document, "querySelectorAll");
    run(assets);
    for (const done of pending) done(true);
    document.body.removeAttribute("data-next-streamed");
    return scans.mock.calls.filter(([selector]) => selector.startsWith("link[rel"));
  }

  it("scans a streaming document once for the css and the js phase of one apply", () => {
    const sheets = scansOf((assets) =>
      assets.loadCss([inlineCss("p{}")], () => assets.loadJs([SCRIPT])),
    );
    expect(sheets).toHaveLength(1);
  });

  it("scans again for the js phase of an apply whose css phase had to wait", () => {
    const sheets = scansOf((assets) =>
      assets.loadCss([css("/static/chunk.css")], () => assets.loadJs([SCRIPT])),
    );
    expect(sheets).toHaveLength(2);
  });

  it("scans again for the next apply, even one whose done threw", () => {
    const sheets = scansOf((assets) => {
      expect(() =>
        assets.loadCss([], () => {
          throw new Error("ops failed");
        }),
      ).toThrow("ops failed");
      assets.loadCss([], () => undefined);
    });
    expect(sheets).toHaveLength(2);
  });
});

describe("version safeguard and reload-once", () => {
  beforeEach(() => {
    document.head.innerHTML = "";
  });

  it("asserts nothing while the payload named no version, and learns none", () => {
    const { assets } = makeAssets();
    expect(assets.stale("v1")).toBe(false);
    expect(assets.version()).toBe("");
  });

  it("checks the very first envelope against the pinned payload version", () => {
    const { assets } = makeAssets();
    assets.pin("v1");
    expect(assets.version()).toBe("v1");
    expect(assets.stale("v1")).toBe(false);
    expect(assets.stale("")).toBe(false);
    expect(assets.stale("v2")).toBe(true);
  });

  it("reloads once for a version and reports on the page that reload produced", () => {
    const reload = vi.fn();
    const session = memorySession();
    const made = makeAssets({ reload, session });
    expect(made.assets.renew("v2")).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(made.dispatched).toEqual([]);

    const second = makeAssets({ reload, session });
    expect(second.assets.renew("v2")).toBe(false);
    const err = second.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.kind).toBe("asset");
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it.each([true, false])("answers %s as the action that asks does", (leaves) => {
    const reload = vi.fn();
    const refuse = vi.fn(() => leaves);
    const { assets } = makeAssets({ reload });
    expect(assets.renew("v2", undefined, true, refuse)).toBe(leaves);
    expect(refuse).toHaveBeenCalledExactlyOnceWith("version v2");
    expect(reload).not.toHaveBeenCalled();
  });

  it.each([[["cart"]], [undefined]])(
    "names the zones of the envelope on a version error, here %j",
    (zones) => {
      const session = memorySession();
      makeAssets({ session }).assets.renew("v2");
      const made = makeAssets({ session });
      made.assets.renew("v2", zones);
      expect(made.dispatched).toHaveLength(1);
      expect(made.dispatched[0]!.detail.zones).toEqual(zones);
      expect("zones" in made.dispatched[0]!.detail).toBe(zones !== undefined);
    },
  );

  it("reports one message of a release it waits for, and each answer of an action", () => {
    const session = memorySession();
    makeAssets({ session }).assets.renew("v2");
    const { assets, dispatched, leaves } = makeAssets({ session });
    for (let sent = 0; sent < 3; sent += 1) assets.renew("v2");
    assets.release();
    expect(dispatched).toHaveLength(1);
    for (const refused of [true, false]) {
      const act = leaves.act();
      const load = refused ? act.refuse : undefined;
      expect(assets.renew("v2", undefined, true, load)).toBe(false);
      act.end();
    }
    expect(dispatched).toHaveLength(3);
  });

  it("reloads again for a newer version on the page an earlier reload produced", () => {
    const reload = vi.fn();
    const session = memorySession();
    makeAssets({ reload, session }).assets.renew("v2");
    const second = makeAssets({ reload, session });
    second.assets.renew("v3");
    expect(reload).toHaveBeenCalledTimes(2);
    expect(second.dispatched).toEqual([]);
  });

  it("loads no page at once while the same version keeps mismatching", () => {
    const reload = vi.fn();
    const session = memorySession();
    const pages = [1, 2, 3].map(() => {
      const made = makeAssets({ reload, session });
      made.assets.renew("v2");
      return made.dispatched.filter((d) => d.event === "partial:error").length;
    });
    expect(pages).toEqual([0, 1, 1]);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("reloads again from a page the mismatch spared, as that page hands on nothing", () => {
    const reload = vi.fn();
    const session = memorySession();
    makeAssets({ reload, session }).assets.renew("v2");
    makeAssets({ reload, session }).assets.pin("v2");
    const third = makeAssets({ reload, session });
    third.assets.renew("v2");
    expect(reload).toHaveBeenCalledTimes(2);
    expect(third.dispatched).toEqual([]);
  });
});

describe("the release guard", () => {
  it("reloads the page once for a runtime of another release", () => {
    const reload = vi.fn();
    const session = memorySession();
    const made = makeAssets({ reload, session });
    made.assets.release();
    expect(reload).toHaveBeenCalledTimes(1);
    expect(made.dispatched).toEqual([]);
  });

  it("reports instead of reloading again while the release still differs", () => {
    const reload = vi.fn();
    const session = memorySession();
    makeAssets({ reload, session }).assets.release();
    const second = makeAssets({ reload, session });
    second.assets.release();
    second.assets.release();
    expect(reload).toHaveBeenCalledTimes(1);
    const errors = second.dispatched.filter((d) => d.event === "partial:error");
    expect(errors).toHaveLength(1);
    expect(errors[0]!.detail.kind).toBe("asset");
  });

  it("reloads again from a page that booted on the matching release", () => {
    const reload = vi.fn();
    const session = memorySession();
    makeAssets({ reload, session }).assets.release();
    const matching = makeAssets({ reload, session });
    const later = makeAssets({ reload, session });
    later.assets.release();
    expect(reload).toHaveBeenCalledTimes(2);
    expect([...matching.dispatched, ...later.dispatched]).toEqual([]);
  });
});

describe("an open page over a deploy", () => {
  const SECOND = 1 / 60;
  const HOUR = 60;

  interface Site {
    /** The release that answers a load at a minute, after the loads there were. */
    server: (minute: number, loads: number) => string;
    /** The release that sends the message of a minute. */
    sent?: (minute: number) => string;
    /** The minutes between two messages. */
    every?: number;
    random?: () => number;
  }

  let close = (): void => undefined;

  beforeEach(() => {
    vi.useFakeTimers({
      toFake: ["Date", "performance", "setTimeout", "clearTimeout"],
    });
  });

  afterEach(() => {
    close();
    vi.useRealTimers();
  });

  // One tab over one session store. Each load boots a page of the release that answers,
  // and the stream of that page brings messages of the release that sends them.
  function visit({
    server,
    sent = () => "v2",
    every = 5 * SECOND,
    random = () => 0,
  }: Site) {
    const session = memorySession();
    const wire = new PlainWire({
      dispatch: () => undefined,
      fetch: vi.fn(),
      onEnvelope: vi.fn(),
      csrf: { current: () => undefined, ensure: vi.fn() },
      random,
    });
    const began = Date.now();
    const minute = (): number => (Date.now() - began) / 60_000;
    const loads: number[] = [];
    const errors: number[] = [];
    let release = "";
    let next: ReturnType<typeof setTimeout> | undefined;
    const after = (minutes: number, run: () => void): void => {
      clearTimeout(next);
      next = setTimeout(run, minutes * 60_000);
    };

    function boot(): void {
      close();
      release = server(minute(), loads.length);
      const { assets, leaves } = makeAssets({
        session,
        backoff: (...asked) => wire.backoff(...asked),
        fire: () => {
          errors.push(minute());
          return true;
        },
        reload() {
          loads.push(minute());
          after(SECOND, boot);
        },
      });
      close = () => {
        clearTimeout(next);
        leaves._reset();
      };
      assets.pin(release);
      const message = (): void => {
        after(every, message);
        const version = sent(minute());
        if (assets.stale(version)) assets.renew(version);
      };
      after(every, message);
    }

    boot();
    return {
      loads,
      errors,
      shows: () => release,
      until: (at: number) => void vi.advanceTimersByTime((at - minute()) * 60_000),
    };
  }

  // The most loads any hour holds.
  const busiest = (loads: number[]): number =>
    Math.max(
      ...loads.map(
        (from) => loads.filter((at) => at >= from && at < from + HOUR).length,
      ),
    );

  it.each([
    [1, 2],
    [3, 10],
  ])("gets there after an old server answered %i loads", (answers, minutes) => {
    const tab = visit({ server: (_at, loads) => (loads > answers ? "v2" : "v1") });
    tab.until(10 * SECOND);
    expect([tab.loads.length, tab.shows()]).toEqual([1, "v1"]);
    tab.until(minutes);
    expect(tab.shows()).toBe("v2");
    expect(tab.loads).toHaveLength(answers + 1);
    expect(tab.errors).toHaveLength(answers);
    tab.until(24 * HOUR);
    expect(tab.loads).toHaveLength(answers + 1);
  });

  it.each([
    [5, 0],
    [5, 1],
    [20, 0],
    [20, 1],
    [180, 0],
    [180, 1],
  ])(
    "loads the new release at most half an hour after a deploy of %i minutes, draw %i",
    (over, draw) => {
      const server = (at: number): string => (at > over ? "v2" : "v1");
      const tab = visit({ server, random: () => draw });
      tab.until(over);
      expect(tab.shows()).toBe("v1");
      tab.until(over + 31);
      expect(tab.shows()).toBe("v2");
    },
  );

  it.each<[string, Omit<Site, "server">]>([
    ["with messages all the time", {}],
    ["with the longest pauses", { random: () => 1 }],
    ["with a message every two minutes", { every: 2 }],
    ["with a message every half an hour", { every: 31 }],
    ["with a new version each message", { sent: (at) => `v${at + 2}` }],
  ])("costs a few loads an hour behind a stale CDN %s", (_name, site) => {
    const tab = visit({ server: () => "v1", ...site });
    tab.until(24 * HOUR);
    expect(busiest(tab.loads)).toBeLessThan(10);
    expect(busiest(tab.loads.filter((at) => at > HOUR))).toBeLessThan(5);
    expect(tab.loads.at(-1)).toBeGreaterThan(23 * HOUR);
  });

  it("costs a few loads an hour while two releases stay side by side", () => {
    const other = (count: number): string => (count % 2 ? "v2" : "v1");
    const tab = visit({
      server: (_at, loads) => other(loads),
      sent: (at) => other(Math.round(at * 12)),
    });
    tab.until(24 * HOUR);
    expect(busiest(tab.loads)).toBeLessThan(10);
    expect(busiest(tab.loads.filter((at) => at > HOUR))).toBeLessThan(5);
  });

  it("parts the pages that met the new release in the same moment", () => {
    const server = (_at: number, loads: number): string => (loads > 1 ? "v2" : "v1");
    const second = [0, 0.5, 1].map((draw) => {
      const tab = visit({ server, random: () => draw });
      tab.until(2);
      return Math.round((tab.loads[1]! - tab.loads[0]!) * 60);
    });
    expect(second).toEqual([38, 54, 70]);
  });

  it("goes at once for a second new version that comes while it waits", () => {
    const tab = visit({
      server: (_at, loads) => (loads > 1 ? "v3" : "v1"),
      sent: (at) => (at < 20 * SECOND ? "v2" : "v3"),
    });
    tab.until(15 * SECOND);
    expect(tab.loads).toHaveLength(1);
    tab.until(25 * SECOND);
    expect([tab.loads.length, tab.shows()]).toEqual([2, "v3"]);
    tab.until(24 * HOUR);
    expect(tab.loads).toHaveLength(2);
  });

  it("follows every release on a page no one touches, each within minutes", () => {
    const day = (at: number): string => `v${Math.floor(at / (24 * HOUR)) + 1}`;
    const tab = visit({ server: day, sent: day, random: () => 1 });
    for (let days = 1; days < 8; days += 1) {
      tab.until(days * 24 * HOUR + 2);
      expect(tab.shows()).toBe(`v${days + 1}`);
    }
    expect(tab.loads).toHaveLength(7);
  });
});

describe("the native stylesheet loader", () => {
  // A manual clock, so the timeout is a call rather than a wait.
  function timerClock(): Clock & { fire(): void; cleared: number[] } {
    const cleared: number[] = [];
    let pending: (() => void) | null = null;
    return {
      now: () => 0,
      setTimeout: (handler) => {
        pending = handler;
        return 7;
      },
      clearTimeout: (handle) => void cleared.push(handle),
      cleared,
      fire() {
        const handler = pending;
        pending = null;
        handler?.();
      },
    };
  }

  function inserted(): HTMLLinkElement {
    return document.head.querySelector("link[rel=stylesheet]")!;
  }

  beforeEach(() => {
    document.head.querySelectorAll("link[rel=stylesheet]").forEach((el) => el.remove());
  });

  it("inserts the sheet with its nonce and reports a load", () => {
    const clock = timerClock();
    const outcomes: boolean[] = [];
    nativeLinkLoader(document)(
      "/a.css",
      "sha256-abc",
      (ok) => outcomes.push(ok),
      clock,
      3000,
    );
    const link = inserted();
    expect(link.href).toContain("/a.css");
    expect(link.nonce).toBe("sha256-abc");
    link.dispatchEvent(new Event("load"));
    expect(outcomes).toEqual([true]);
    expect(clock.cleared).toEqual([7]);
  });

  it("leaves the nonce off a page that carries none", () => {
    const clock = timerClock();
    nativeLinkLoader(document)("/a.css", undefined, () => undefined, clock, 3000);
    expect(inserted().nonce).toBe("");
    expect(inserted().hasAttribute("data-next-asset")).toBe(false);
  });

  it("reports a failed sheet", () => {
    const clock = timerClock();
    const outcomes: boolean[] = [];
    nativeLinkLoader(document)(
      "/a.css",
      undefined,
      (ok) => outcomes.push(ok),
      clock,
      10,
    );
    inserted().dispatchEvent(new Event("error"));
    expect(outcomes).toEqual([false]);
  });

  it("gives up on the timeout and ignores the sheet that lands afterwards", () => {
    const clock = timerClock();
    const outcomes: boolean[] = [];
    nativeLinkLoader(document)(
      "/a.css",
      undefined,
      (ok) => outcomes.push(ok),
      clock,
      10,
    );
    clock.fire();
    expect(outcomes).toEqual([false]);
    inserted().dispatchEvent(new Event("load"));
    expect(outcomes).toEqual([false]);
  });
});
