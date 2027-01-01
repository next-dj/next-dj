import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { parseEnvelope } from "./apply";
import type {
  Applied,
  ApplyOptions,
  Asset,
  AssetBridge,
  BeforeApply,
  Envelope,
  LayerBridge,
  MountRegistry,
  Target,
} from "./apply";
import { createDirtyTracker } from "./dirty";
import { createLayers } from "./layers";
import type { Bounds } from "./morph";
import { createDiagnostics } from "./diagnostics";
import type { Place } from "./order";
import { none } from "./protocol";
import { createStack } from "./stack";
import type { Stack } from "./stack";
import {
  applierOf,
  fireOf,
  landed,
  layerSeams,
  navigationOf,
  placeOf,
  resolved,
  stubBridge,
  zoneIn,
} from "./test-doubles";

interface Dispatched {
  event: string;
  detail: Record<string, unknown>;
}

// A dev applier carries the dev chunk's diagnostics, as it does once the chunk loads.
function makeApplier(dev = false) {
  const dispatched: Dispatched[] = [];
  const merged: Record<string, unknown>[] = [];
  const diagnostics = createDiagnostics();
  const applier = applierOf({
    dispatch: (event, detail) => dispatched.push({ event, detail }),
    mergeContext: (data) => merged.push(data),
    document,
    dev,
    ...(dev ? { diagnostics: () => diagnostics } : {}),
  });
  return { applier, dispatched, merged };
}

function envelope(ops: unknown[], extra: Record<string, unknown> = {}): unknown {
  return { version: "v1", ops, assets: [], form: null, ...extra };
}

// Both boundary channels at once, so asserting one also asserts the other's silence.
function spyConsole() {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
  const debug = vi.spyOn(console, "debug").mockImplementation(() => {});
  return {
    warn,
    debug,
    restore: () => {
      warn.mockRestore();
      debug.mockRestore();
    },
  };
}

describe("morph events opt-in", () => {
  it.each([
    [
      "the zone",
      '<div data-next-zone="z" data-next-morph-events><p class="a">x</p></div>',
    ],
    [
      "an ancestor",
      '<main data-next-morph-events><div data-next-zone="z"><p class="a">x</p></div></main>',
    ],
  ])("fires the morph events under %s that opts in", (_where, html) => {
    document.body.innerHTML = html;
    const { applier } = makeApplier();
    const seen: string[] = [];
    document.addEventListener("next:morph-attribute", (e) => seen.push(e.type));
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { zone: "z" },
          html: '<div data-next-zone="z"><p class="b">x</p></div>',
        },
      ]),
    );
    expect(seen.length).toBeGreaterThan(0);
  });

  it("fires none for a zone nothing opted in", () => {
    document.body.innerHTML = '<div data-next-zone="z"><p class="a">x</p></div>';
    const { applier } = makeApplier();
    const seen = vi.fn();
    document.addEventListener("next:morph-attribute", seen);
    document.addEventListener("next:morph-element", seen);
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { zone: "z" },
          html: '<div data-next-zone="z"><p class="b">x</p></div>',
        },
      ]),
    );
    expect(seen).not.toHaveBeenCalled();
    expect(document.querySelector("p")!.className).toBe("b");
  });
});

describe("parseEnvelope", () => {
  it("collapses absent meta to empty values", () => {
    const parsed = parseEnvelope({ version: "v1" });
    expect(parsed.ops).toEqual([]);
    expect(parsed.assets).toEqual([]);
    expect(parsed.form).toBeNull();
    expect(parsed.csrf).toBeUndefined();
    expect(parsed.request_id).toBeUndefined();
  });

  it("reads csrf and request_id when present", () => {
    const parsed = parseEnvelope({
      version: "v1",
      csrf: { header: "X-CSRFToken", token: "abc" },
      request_id: "r1",
    });
    expect(parsed.csrf).toEqual({ header: "X-CSRFToken", token: "abc" });
    expect(parsed.request_id).toBe("r1");
  });

  it("drops a partial csrf object", () => {
    const parsed = parseEnvelope({ version: "v1", csrf: { header: "X" } });
    expect(parsed.csrf).toBeUndefined();
  });

  it("throws when the value is not an object", () => {
    expect(() => parseEnvelope("nope")).toThrow(TypeError);
  });

  it("throws when version is missing", () => {
    expect(() => parseEnvelope({ ops: [] })).toThrow(TypeError);
  });

  it("drops a non-record op rather than carrying it into apply", () => {
    const parsed = parseEnvelope({
      version: "v1",
      ops: [null, { op: "inner" }, "nope", 7],
    });
    expect(parsed.ops).toEqual([{ op: "inner" }]);
  });

  it("drops a record that names no verb and one whose verb is not a string", () => {
    const parsed = parseEnvelope({
      version: "v1",
      ops: [{}, { op: 7 }, { op: "inner" }, { target: { zone: "z" }, html: "hi" }],
    });
    expect(parsed.ops).toEqual([{ op: "inner" }]);
  });

  it("counts an op-less record among the malformed ops in dev", () => {
    const logs = spyConsole();
    parseEnvelope(
      { version: "v1", ops: [{}, { op: 7 }, { op: "inner" }] },
      createDiagnostics(),
    );
    expect(logs.warn).toHaveBeenCalledExactlyOnceWith(
      "[next] dropped malformed ops: 2",
    );
    logs.restore();
  });

  it("collapses a non-record form-errors value to an empty map", () => {
    const parsed = parseEnvelope({
      version: "v1",
      form: { uid: "u1", valid: false, errors: "nope" },
    });
    expect(parsed.form).toEqual({ uid: "u1", valid: false, errors: {} });
  });

  it("drops a form-errors field whose messages are not all strings", () => {
    const parsed = parseEnvelope({
      version: "v1",
      form: {
        uid: "u1",
        valid: false,
        errors: { email: ["bad"], tags: ["ok", 7] },
      },
    });
    expect(parsed.form!.errors).toEqual({ email: ["bad"] });
  });

  it("defaults a form uid to an empty string when absent", () => {
    const parsed = parseEnvelope({ version: "v1", form: { valid: true } });
    expect(parsed.form).toEqual({ uid: "", valid: true, errors: {} });
  });

  it("drops a malformed asset rather than carrying it past the boundary", () => {
    const parsed = parseEnvelope({
      version: "v1",
      assets: [
        { kind: "css", url: "/ok.css", load: "link" },
        null,
        { kind: "js" },
        { url: "/no-kind.js" },
        "nope",
        { kind: "css", url: "/also-ok.css", load: "link" },
      ],
    });
    expect(parsed.assets).toEqual([
      { kind: "css", url: "/ok.css", load: "link" },
      { kind: "css", url: "/also-ok.css", load: "link" },
    ]);
  });

  it("keeps an inline asset carrying a body but no url", () => {
    const parsed = parseEnvelope({
      version: "v1",
      assets: [
        { kind: "css", url: "", inline: ".z{color:red}", load: "link" },
        { kind: "js", inline: "console.log(1)", load: "script" },
        { kind: "css" },
      ],
    });
    expect(parsed.assets).toEqual([
      { kind: "css", url: "", inline: ".z{color:red}", load: "link" },
      { kind: "js", inline: "console.log(1)", load: "script" },
    ]);
  });

  it("drops an inline body whose kind name is the only thing naming a verb", () => {
    // The module kind registers no inline wrapper, so guessing the verb from the
    // name would execute a body the full render prints verbatim.
    const parsed = parseEnvelope({
      version: "v1",
      assets: [
        { kind: "module", url: "", inline: "mount()" },
        { kind: "css", url: "/a.css", load: "link" },
      ],
    });
    expect(parsed.assets).toEqual([{ kind: "css", url: "/a.css", load: "link" }]);
  });

  it("drops a url-form entry that carries no insertion verb", () => {
    const parsed = parseEnvelope({
      version: "v1",
      assets: [{ kind: "module", url: "/island.mjs" }],
    });
    expect(parsed.assets).toEqual([]);
  });

  it("drops an entry whose kind is not a string, the type it is read as", () => {
    const logs = spyConsole();
    const parsed = parseEnvelope(
      { version: "v1", assets: [{ kind: 42, load: "link", url: "/a.css" }] },
      createDiagnostics(),
    );
    // The boundary and the dev breakdown call the same entry broken, so the
    // console cannot report an asset the loader went on to insert.
    expect(parsed.assets).toEqual([]);
    expect(logs.warn).toHaveBeenCalledExactlyOnceWith(
      "[next] dropped malformed assets: 1",
    );
    logs.restore();
  });

  it("keeps a custom kind that carries a server insertion verb", () => {
    const parsed = parseEnvelope({
      version: "v1",
      assets: [
        { kind: "styles", url: "/theme.css", load: "link" },
        { kind: "island", url: "/island.mjs", load: "module" },
        { kind: "boot", inline: "boot()", load: "script" },
      ],
    });
    expect(parsed.assets).toEqual([
      { kind: "styles", url: "/theme.css", load: "link" },
      { kind: "island", url: "/island.mjs", load: "module" },
      { kind: "boot", inline: "boot()", load: "script" },
    ]);
  });

  it("drops an entry whose load is not one of the insertion verbs", () => {
    const parsed = parseEnvelope({
      version: "v1",
      assets: [
        { kind: "js", url: "/a.js", load: "worklet" },
        { kind: "css", url: "/b.css", load: 7 },
        { kind: "css", url: "/c.css" },
      ],
    });
    expect(parsed.assets).toEqual([]);
  });

  it("counts an entry with an unknown load among the malformed ones", () => {
    const logs = spyConsole();
    parseEnvelope(
      { version: "v1", assets: [{ kind: "css", url: "/b.css", load: 7 }] },
      createDiagnostics(),
    );
    expect(logs.warn).toHaveBeenCalledExactlyOnceWith(
      "[next] dropped malformed assets: 1",
    );
    expect(logs.debug).not.toHaveBeenCalled();
    logs.restore();
  });

  it("takes the verb from the server, whatever the kind name says", () => {
    const parsed = parseEnvelope({
      version: "v1",
      assets: [{ kind: "css", url: "/island.mjs", load: "module" }],
    });
    expect(parsed.assets).toEqual([
      { kind: "css", url: "/island.mjs", load: "module" },
    ]);
  });

  it("names a kind whose verb the client cannot resolve in the skip line", () => {
    const logs = spyConsole();
    const parsed = parseEnvelope(
      {
        version: "v1",
        assets: [
          { kind: "island", url: "/island.mjs", load: "module" },
          { kind: "wasm", url: "/lib.wasm" },
        ],
      },
      createDiagnostics(),
    );
    expect(logs.warn).not.toHaveBeenCalled();
    expect(logs.debug).toHaveBeenCalledExactlyOnceWith(
      "[next] skipped assets of unsupported kind (1): wasm",
    );
    expect(parsed.assets).toHaveLength(1);
    logs.restore();
  });

  it("counts the malformed ops in dev and says nothing about the assets", () => {
    const logs = spyConsole();
    const parsed = parseEnvelope(
      { version: "v1", ops: [null, { op: "inner" }] },
      createDiagnostics(),
    );
    expect(logs.warn).toHaveBeenCalledExactlyOnceWith(
      "[next] dropped malformed ops: 1",
    );
    expect(logs.debug).not.toHaveBeenCalled();
    expect(parsed.ops).toEqual([{ op: "inner" }]);
    logs.restore();
  });

  it("counts the malformed assets in dev and says nothing about the ops", () => {
    const logs = spyConsole();
    const parsed = parseEnvelope(
      {
        version: "v1",
        ops: [{ op: "inner" }],
        assets: [
          { kind: "css", url: "/ok.css", load: "link" },
          "nope",
          { url: "/no-kind.js" },
          { kind: "js" },
        ],
      },
      createDiagnostics(),
    );
    expect(logs.warn).toHaveBeenCalledExactlyOnceWith(
      "[next] dropped malformed assets: 3",
    );
    expect(logs.debug).not.toHaveBeenCalled();
    expect(parsed.assets).toEqual([{ kind: "css", url: "/ok.css", load: "link" }]);
    logs.restore();
  });

  it("reports a custom asset kind as a skip rather than as damage", () => {
    const logs = spyConsole();
    const parsed = parseEnvelope(
      {
        version: "v1",
        assets: [
          { kind: "css", url: "/components/poll_chart.css", load: "link" },
          { kind: "vue", url: "/dist/page-CBz.js" },
          { kind: "vue", url: "/dist/component-Dlb.js" },
        ],
      },
      createDiagnostics(),
    );
    expect(logs.warn).not.toHaveBeenCalled();
    expect(logs.debug).toHaveBeenCalledExactlyOnceWith(
      "[next] skipped assets of unsupported kind (2): vue",
    );
    expect(parsed.assets).toEqual([
      { kind: "css", url: "/components/poll_chart.css", load: "link" },
    ]);
    logs.restore();
  });

  it("names each unsupported kind once in the skip line", () => {
    const logs = spyConsole();
    parseEnvelope(
      {
        version: "v1",
        assets: [
          { kind: "vue", url: "/a.js" },
          { kind: "wasm", inline: "AGFzbQ==" },
          { kind: "vue", url: "/b.js" },
          { kind: "js", url: "/c.js", load: "script" },
        ],
      },
      createDiagnostics(),
    );
    expect(logs.warn).not.toHaveBeenCalled();
    expect(logs.debug).toHaveBeenCalledExactlyOnceWith(
      "[next] skipped assets of unsupported kind (3): vue, wasm",
    );
    logs.restore();
  });

  it("reports all three categories of a mixed envelope in dev", () => {
    const logs = spyConsole();
    const parsed = parseEnvelope(
      {
        version: "v1",
        ops: [null, "nope", { op: "inner" }],
        assets: [
          { kind: "css", url: "/ok.css", load: "link" },
          { url: "/no-kind.js" },
          { kind: "vue", url: "/page.js" },
        ],
      },
      createDiagnostics(),
    );
    expect(logs.warn.mock.calls).toEqual([
      ["[next] dropped malformed ops: 2"],
      ["[next] dropped malformed assets: 1"],
    ]);
    expect(logs.debug).toHaveBeenCalledExactlyOnceWith(
      "[next] skipped assets of unsupported kind (1): vue",
    );
    expect(parsed.ops).toEqual([{ op: "inner" }]);
    expect(parsed.assets).toEqual([{ kind: "css", url: "/ok.css", load: "link" }]);
    logs.restore();
  });

  it("stays silent on the same malformed envelope without dev", () => {
    const logs = spyConsole();
    const wire = {
      version: "v1",
      ops: [null, { op: "inner" }],
      assets: [
        { kind: "css", url: "/ok.css", load: "link" },
        { url: "/no-kind.js" },
        "nope",
        { kind: "vue", url: "/page.js" },
      ],
    };
    const parsed = parseEnvelope(wire);
    expect(logs.warn).not.toHaveBeenCalled();
    expect(logs.debug).not.toHaveBeenCalled();
    expect(parsed).toEqual(parseEnvelope(wire, undefined));
    expect(parsed.ops).toEqual([{ op: "inner" }]);
    expect(parsed.assets).toEqual([{ kind: "css", url: "/ok.css", load: "link" }]);
    logs.restore();
  });

  it("keeps quiet in dev when nothing is dropped", () => {
    const logs = spyConsole();
    const parsed = parseEnvelope(
      {
        version: "v1",
        ops: [{ op: "inner" }],
        assets: [
          { kind: "css", url: "/ok.css", load: "link" },
          { kind: "js", inline: "console.log(1)", load: "script" },
        ],
      },
      createDiagnostics(),
    );
    expect(logs.warn).not.toHaveBeenCalled();
    expect(logs.debug).not.toHaveBeenCalled();
    expect(parsed.ops).toHaveLength(1);
    logs.restore();
  });

  it("keeps quiet in dev on an envelope carrying no ops and no assets", () => {
    const logs = spyConsole();
    const parsed = parseEnvelope({ version: "v1" }, createDiagnostics());
    expect(logs.warn).not.toHaveBeenCalled();
    expect(logs.debug).not.toHaveBeenCalled();
    expect(parsed.ops).toEqual([]);
    expect(parsed.assets).toEqual([]);
    logs.restore();
  });

  it("names an ops field that is present but not a list", () => {
    const logs = spyConsole();
    // A backend serialising one op as an object instead of a list drops the
    // whole envelope's ops, the most common serialisation slip there is.
    const parsed = parseEnvelope(
      { version: "v1", ops: { op: "morph", html: "<p>x</p>" } },
      createDiagnostics(),
    );
    expect(logs.warn).toHaveBeenCalledExactlyOnceWith(
      "[next] envelope ops is not an array, all ops dropped",
    );
    expect(parsed.ops).toEqual([]);
    logs.restore();
  });

  it("names an assets field that is present but not a list", () => {
    const logs = spyConsole();
    const parsed = parseEnvelope(
      { version: "v1", ops: [{ op: "inner" }], assets: { kind: "css", url: "/a.css" } },
      createDiagnostics(),
    );
    expect(logs.warn).toHaveBeenCalledExactlyOnceWith(
      "[next] envelope assets is not an array, all assets dropped",
    );
    expect(parsed.assets).toEqual([]);
    logs.restore();
  });

  it("names a null ops field, a field the server did spell", () => {
    const logs = spyConsole();
    parseEnvelope({ version: "v1", ops: null, assets: null }, createDiagnostics());
    expect(logs.warn.mock.calls).toEqual([
      ["[next] envelope ops is not an array, all ops dropped"],
      ["[next] envelope assets is not an array, all assets dropped"],
    ]);
    logs.restore();
  });

  it("stays silent on a non-list ops field without dev", () => {
    const logs = spyConsole();
    const parsed = parseEnvelope({ version: "v1", ops: { op: "morph" } });
    expect(logs.warn).not.toHaveBeenCalled();
    expect(parsed.ops).toEqual([]);
    logs.restore();
  });
});

describe("Applier verbs", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("replace swaps a zone wholesale", () => {
    document.body.innerHTML = '<div data-next-zone="z"><span>old</span></div>';
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        { op: "replace", target: { zone: "z" }, html: '<p data-next-zone="z">new</p>' },
      ]),
    );
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");
    expect(document.querySelectorAll('[data-next-zone="z"]')).toHaveLength(1);
  });

  it("inner replaces only the contents", () => {
    document.body.innerHTML = '<div data-next-zone="z"><span>old</span></div>';
    const { applier } = makeApplier();
    applier.apply(
      envelope([{ op: "inner", target: { zone: "z" }, html: "<b>hi</b>" }]),
    );
    const zone = document.querySelector('[data-next-zone="z"]')!;
    expect(zone.innerHTML).toBe("<b>hi</b>");
  });

  it("remove deletes a target by selector", () => {
    document.body.innerHTML = '<div id="row-42">x</div>';
    const { applier } = makeApplier();
    applier.apply(envelope([{ op: "remove", target: { css: "#row-42" } }]));
    expect(document.querySelector("#row-42")).toBeNull();
  });

  it("resolves a form target by data-next-action", () => {
    document.body.innerHTML = '<form data-next-action="u1"><i>old</i></form>';
    const { applier } = makeApplier();
    applier.apply(
      envelope([{ op: "inner", target: { form: "u1" }, html: "<i>new</i>" }]),
    );
    expect(document.querySelector('[data-next-action="u1"]')!.textContent).toBe("new");
  });

  it("resolves a field target by form uid and name", () => {
    document.body.innerHTML = '<form data-next-action="u1"><input name="email"></form>';
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "replace",
          target: { field: ["u1", "email"] },
          html: '<input name="email" value="x">',
        },
      ]),
    );
    const input = document.querySelector<HTMLInputElement>('[name="email"]')!;
    expect(input.value).toBe("x");
  });

  it("event dispatches a CustomEvent on document and the bus", () => {
    const { applier, dispatched } = makeApplier();
    const onDoc = vi.fn();
    document.addEventListener("request-created", onDoc);
    applier.apply(
      envelope([{ op: "event", name: "request-created", detail: { id: 42 } }]),
    );
    expect(onDoc).toHaveBeenCalledOnce();
    expect((onDoc.mock.calls[0]![0] as CustomEvent).detail).toEqual({ id: 42 });
    expect(dispatched).toContainEqual({
      event: "request-created",
      detail: { id: 42 },
    });
    document.removeEventListener("request-created", onDoc);
  });

  it("skips an unknown op and emits partial:error, applying the rest", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { applier, dispatched } = makeApplier();
    applier.apply(
      envelope([
        { op: "frobnicate", target: { zone: "z" } },
        { op: "inner", target: { zone: "z" }, html: "new" },
      ]),
    );
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.kind).toBe("op");
    expect(err!.detail.op).toBe("frobnicate");
    expect((err!.detail.error as Error).message).toBe("unknown op frobnicate");
  });

  it("marks partial:applied as degraded when an unknown op is skipped", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "frobnicate", target: { zone: "z" } }]));
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail.ok).toBe(false);
  });

  it("skips a non-record op without poisoning the rest of the envelope", () => {
    document.body.innerHTML =
      '<div data-next-zone="a">stale</div><div data-next-zone="b">stale</div>';
    const { applier, dispatched } = makeApplier();
    applier.apply(
      envelope([
        { op: "inner", target: { zone: "a" }, html: "fresh" },
        null,
        { op: "inner", target: { zone: "b" }, html: "fresh" },
      ]),
    );
    expect(document.querySelector('[data-next-zone="a"]')!.textContent).toBe("fresh");
    expect(document.querySelector('[data-next-zone="b"]')!.textContent).toBe("fresh");
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail.ok).toBe(true);
  });

  it("is a no-op when the target is absent from the document", () => {
    const { applier } = makeApplier();
    expect(() =>
      applier.apply(
        envelope([{ op: "inner", target: { zone: "missing" }, html: "x" }]),
      ),
    ).not.toThrow();
  });

  it("is a no-op for a target object with no recognised key", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { applier } = makeApplier();
    applier.apply(envelope([{ op: "inner", target: {}, html: "x" }]));
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("old");
  });

  it("is a no-op for a remove without a target", () => {
    const { applier } = makeApplier();
    expect(() => applier.apply(envelope([{ op: "remove" }]))).not.toThrow();
  });

  it("coerces a non-record event detail to an empty object", () => {
    const { applier, dispatched } = makeApplier();
    const onDoc = vi.fn();
    document.addEventListener("ping", onDoc);
    applier.apply(envelope([{ op: "event", name: "ping", detail: "scalar" }]));
    expect((onDoc.mock.calls[0]![0] as CustomEvent).detail).toEqual({});
    expect(dispatched).toContainEqual({ event: "ping", detail: {} });
    document.removeEventListener("ping", onDoc);
  });

  it("contains a throwing op and surfaces it as partial:error", () => {
    const { applier, dispatched } = makeApplier();
    applier.defineOp("boom", () => {
      throw new Error("op blew up");
    });
    applier.apply(envelope([{ op: "boom" }]));
    const err = dispatched.find((d) => d.event === "partial:error");
    expect((err!.detail.error as Error).message).toBe("op blew up");
    expect(err!.detail.kind).toBe("op");
    expect(err!.detail.op).toBe("boom");
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail.ok).toBe(false);
  });

  it("url without an href is a no-op", () => {
    const calls: string[] = [];
    const applier = applierOf({
      dispatch: () => undefined,
      mergeContext: () => undefined,
      document,
      navigation: () =>
        navigationOf({
          dispatch: () => undefined,
          history: {
            push: (h: string) => calls.push(h),
            replace: (h: string) => calls.push(h),
          },
        }),
    });
    applier.apply(envelope([{ op: "url" }]));
    expect(calls).toEqual([]);
  });

  it("url is a no-op for an applier built with no navigation", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "url", href: "/elsewhere/" }]));
    expect(dispatched.filter((d) => d.event === "partial:error")).toEqual([]);
  });

  it("skips an event op without a name", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "event", detail: { a: 1 } }]));
    expect(
      dispatched.filter(
        (d) => d.event !== "partial:before-apply" && d.event !== "partial:applied",
      ),
    ).toEqual([]);
  });

  it("context merges server-serialised values into the client context", () => {
    const { applier, merged } = makeApplier();
    applier.apply(envelope([{ op: "context", data: { user: "x", count: 3 } }]));
    expect(merged).toEqual([{ user: "x", count: 3 }]);
  });

  it("context is a known op and emits no partial:error", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "context", data: { ok: true } }]));
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
  });

  it("context with an empty data object merges nothing of substance", () => {
    const { applier, merged } = makeApplier();
    applier.apply(envelope([{ op: "context", data: {} }]));
    expect(merged).toEqual([{}]);
  });

  it("context without a data payload skips the merge", () => {
    const { applier, merged } = makeApplier();
    applier.apply(envelope([{ op: "context" }]));
    expect(merged).toEqual([]);
  });

  it("context with a null data payload skips the merge", () => {
    const { applier, merged } = makeApplier();
    applier.apply(envelope([{ op: "context", data: null }]));
    expect(merged).toEqual([]);
  });

  it("meta sets document.title from the plain-text title", () => {
    document.title = "Before";
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "meta", title: "Board <7> & co" }]));
    expect(document.title).toBe("Board <7> & co");
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail.ok).toBe(true);
  });

  it("meta with a non-string title leaves document.title untouched", () => {
    document.title = "Before";
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "meta", title: 7 }, { op: "meta" }]));
    expect(document.title).toBe("Before");
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail.ok).toBe(true);
  });

  it("meta is a built-in verb, so a defineOp handler under that name never runs", () => {
    document.title = "Before";
    const { applier } = makeApplier();
    const handler = vi.fn();
    applier.defineOp("meta", handler);
    applier.apply(envelope([{ op: "meta", title: "After" }]));
    expect(document.title).toBe("After");
    expect(handler).not.toHaveBeenCalled();
  });
});

describe("Applier script neutralisation", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("removes every script from a patch before insertion", () => {
    document.body.innerHTML = '<div data-next-zone="z"></div>';
    const ran = vi.fn();
    (window as unknown as { __ran: () => void }).__ran = ran;
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "inner",
          target: { zone: "z" },
          html: "<p>safe</p><script>window.__ran()</script>",
        },
      ]),
    );
    expect(document.querySelector('[data-next-zone="z"] script')).toBeNull();
    expect(ran).not.toHaveBeenCalled();
  });

  it("sweeps scripts out of template content, nested templates included", () => {
    document.body.innerHTML = '<div data-next-zone="z"></div>';
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "inner",
          target: { zone: "z" },
          html:
            '<template data-next-consented="marketing"><b>embed</b>' +
            "<script>document.body.dataset.ran = '1'</script>" +
            "<template><script>document.body.dataset.ran = '2'</script></template>" +
            "</template>",
        },
      ]),
    );
    const outer = document.querySelector("template")!;
    expect(outer.content.querySelector("script")).toBeNull();
    expect(
      outer.content.querySelector("template")!.content.querySelector("script"),
    ).toBeNull();
    expect(outer.content.querySelector("b")).not.toBeNull();
  });

  it("warns on each neutralised script in dev builds", () => {
    document.body.innerHTML = '<div data-next-zone="z"></div>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { applier } = makeApplier(true);
    applier.apply(
      envelope([
        {
          op: "inner",
          target: { zone: "z" },
          html: "<script>1</script><script>2</script>",
        },
      ]),
    );
    expect(warn).toHaveBeenCalledTimes(2);
    warn.mockRestore();
  });

  it("stays silent on neutralised scripts in non-dev builds", () => {
    document.body.innerHTML = '<div data-next-zone="z"></div>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { applier } = makeApplier(false);
    applier.apply(
      envelope([{ op: "inner", target: { zone: "z" }, html: "<script>1</script>" }]),
    );
    expect(warn).not.toHaveBeenCalled();
    warn.mockRestore();
  });

  it("names an address that refuses to serialise as no target", () => {
    document.body.innerHTML = '<form data-next-action="u1"><input name="email"></form>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { applier } = makeApplier(true);
    // The uid and the name still resolve the field, only the description of the
    // address is impossible, and a warn is not worth an exception.
    const field: unknown[] = ["u1", "email"];
    field.push(field);
    applier.apply(
      envelope([{ op: "inner", target: { field }, html: "<script>1</script>" }]),
    );
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("targeting no target"));
    warn.mockRestore();
  });

  it("carries dev into the morph engine so markup slips are diagnosed", () => {
    document.body.innerHTML =
      '<ul data-next-zone="z"><li id="x" data-next-key="x">old</li></ul>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { applier } = makeApplier(true);
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { zone: "z" },
          html: '<ul data-next-zone="z"><li id="x" data-next-key="x">new</li></ul>',
        },
      ]),
    );
    expect(warn).toHaveBeenCalled();
    expect(document.querySelector("#x")!.textContent).toBe("new");
    warn.mockRestore();
  });

  it("stays silent on the same markup slip in non-dev builds", () => {
    document.body.innerHTML =
      '<ul data-next-zone="z"><li id="x" data-next-key="x">old</li></ul>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { applier } = makeApplier(false);
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { zone: "z" },
          html: '<ul data-next-zone="z"><li id="x" data-next-key="x">new</li></ul>',
        },
      ]),
    );
    expect(warn).not.toHaveBeenCalled();
    expect(document.querySelector("#x")!.textContent).toBe("new");
    warn.mockRestore();
  });

  it("counts dropped ops through apply in dev builds", () => {
    document.body.innerHTML = '<div data-next-zone="z"></div>';
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { applier } = makeApplier(true);
    applier.apply(envelope([null, { op: "inner", target: { zone: "z" }, html: "hi" }]));
    expect(warn).toHaveBeenCalledWith("[next] dropped malformed ops: 1");
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("hi");
    warn.mockRestore();
  });
});

describe("Applier dev timing", () => {
  // The user timing runs for real, the spies only record the names the runtime writes.
  function spyTiming() {
    return {
      mark: vi.spyOn(performance, "mark"),
      measure: vi.spyOn(performance, "measure"),
      clear: vi.spyOn(performance, "clearMarks"),
      clearSpans: vi.spyOn(performance, "clearMeasures"),
      debug: vi.spyOn(console, "debug").mockImplementation(() => undefined),
    };
  }

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("measures a zone patch under its zone name", () => {
    document.body.innerHTML = '<div data-next-zone="cart">old</div>';
    const timing = spyTiming();
    const { applier } = makeApplier(true);
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { zone: "cart" },
          html: '<div data-next-zone="cart">new</div>',
        },
      ]),
    );
    expect(timing.mark).toHaveBeenCalledWith("next:apply:cart:start:1");
    expect(timing.measure).toHaveBeenCalledWith(
      "next:apply:cart",
      "next:apply:cart:start:1",
    );
    expect(timing.clear).toHaveBeenCalledWith("next:apply:cart:start:1");
    // A dev tab lives for hours, so neither half of the span stays in the buffer.
    expect(timing.clearSpans).toHaveBeenCalledWith("next:apply:cart");
    expect(timing.debug).toHaveBeenCalledWith(
      expect.stringMatching(/^\[next] zone "cart" morph in \d+\.\d ms$/),
    );
  });

  it("falls back to the verb when the op names no zone", () => {
    const timing = spyTiming();
    const { applier } = makeApplier(true);
    applier.apply(envelope([{ op: "toast", text: "saved" }]));
    expect(timing.mark).toHaveBeenCalledWith("next:apply:toast:start:1");
    expect(timing.measure).toHaveBeenCalledWith(
      "next:apply:toast",
      "next:apply:toast:start:1",
    );
    expect(timing.debug).toHaveBeenCalledWith(
      expect.stringMatching(/^\[next] op "toast" in \d+\.\d ms$/),
    );
  });

  it("falls back to the verb when the target names something other than a zone", () => {
    document.body.innerHTML = '<div id="slot">old</div>';
    const timing = spyTiming();
    const { applier } = makeApplier(true);
    applier.apply(envelope([{ op: "inner", target: { css: "#slot" }, html: "new" }]));
    expect(timing.mark).toHaveBeenCalledWith("next:apply:inner:start:1");
    expect(timing.debug).toHaveBeenCalledWith(
      expect.stringMatching(/^\[next] op "inner" in \d+\.\d ms$/),
    );
  });

  it("closes the measure of a throwing op and still reports the failure", () => {
    const timing = spyTiming();
    const { applier, dispatched } = makeApplier(true);
    applier.defineOp("boom", () => {
      throw new Error("op blew up");
    });
    applier.apply(envelope([{ op: "boom" }]));
    expect(timing.measure).toHaveBeenCalledWith(
      "next:apply:boom",
      "next:apply:boom:start:1",
    );
    expect(timing.clear).toHaveBeenCalledWith("next:apply:boom:start:1");
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.op).toBe("boom");
  });

  it("stays silent outside dev builds", () => {
    document.body.innerHTML = '<div data-next-zone="cart">old</div>';
    const timing = spyTiming();
    const { applier } = makeApplier(false);
    applier.apply(envelope([{ op: "inner", target: { zone: "cart" }, html: "new" }]));
    expect(timing.mark).not.toHaveBeenCalled();
    expect(timing.measure).not.toHaveBeenCalled();
    expect(timing.debug).not.toHaveBeenCalled();
    expect(document.querySelector('[data-next-zone="cart"]')!.textContent).toBe("new");
  });

  it("gives each op its own start mark so a nested apply cannot clear it", () => {
    document.body.innerHTML = '<div data-next-zone="cart">old</div>';
    const timing = spyTiming();
    const { applier, dispatched } = makeApplier(true);
    // A custom op re-entering the applier under the same label is the shape of
    // a next:morph-element listener applying its own patch.
    applier.defineOp("nested", () => {
      applier.apply(envelope([{ op: "inner", target: { zone: "cart" }, html: "new" }]));
    });
    applier.apply(envelope([{ op: "nested", target: { zone: "cart" } }]));
    const marks = timing.mark.mock.calls.map((call) => call[0]);
    expect(marks).toHaveLength(2);
    expect(new Set(marks).size).toBe(2);
    expect(timing.measure.mock.calls.map((call) => call[0])).toEqual([
      "next:apply:cart",
      "next:apply:cart",
    ]);
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
    expect(
      dispatched
        .filter((d) => d.event === "partial:applied")
        .every((d) => d.detail.ok === true),
    ).toBe(true);
    expect(document.querySelector('[data-next-zone="cart"]')!.textContent).toBe("new");
  });

  it("keeps a cleared entry buffer from failing the op it was timing", () => {
    const timing = spyTiming();
    const { applier, dispatched } = makeApplier(true);
    applier.defineOp("clears", () => {
      performance.clearMarks();
    });
    applier.apply(envelope([{ op: "clears" }]));
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail.ok).toBe(true);
    expect(timing.debug).toHaveBeenCalledWith(
      expect.stringMatching(/^\[next] op "clears" in \d+\.\d ms$/),
    );
  });

  it("applies the op of a page whose user timing refuses the start mark", () => {
    const timing = spyTiming();
    timing.mark.mockImplementation(() => {
      throw new Error("user timing unavailable");
    });
    document.body.innerHTML = '<div data-next-zone="cart">old</div>';
    const { applier, dispatched } = makeApplier(true);
    applier.apply(envelope([{ op: "inner", target: { zone: "cart" }, html: "new" }]));
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
    expect(dispatched.find((d) => d.event === "partial:applied")!.detail.ok).toBe(true);
    expect(document.querySelector('[data-next-zone="cart"]')!.textContent).toBe("new");
  });

  it("keeps a replaced console.debug from failing the op it reports on", () => {
    const timing = spyTiming();
    // Analytics wrappers and dev overlays replace console.debug, and a throwing
    // stub in the finally would turn a clean op into partial:error.
    timing.debug.mockImplementation(() => {
      throw new Error("console hijacked");
    });
    document.body.innerHTML = '<div data-next-zone="cart">old</div>';
    const { applier, dispatched } = makeApplier(true);
    applier.apply(envelope([{ op: "inner", target: { zone: "cart" }, html: "new" }]));
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
    expect(dispatched.find((d) => d.event === "partial:applied")!.detail.ok).toBe(true);
    expect(document.querySelector('[data-next-zone="cart"]')!.textContent).toBe("new");
  });

  it("keeps the real error of a throwing op whose timing line was refused", () => {
    const timing = spyTiming();
    timing.debug.mockImplementation(() => {
      throw new Error("console hijacked");
    });
    const { applier, dispatched } = makeApplier(true);
    applier.defineOp("boom", () => {
      throw new Error("op blew up");
    });
    applier.apply(envelope([{ op: "boom" }]));
    const err = dispatched.find((d) => d.event === "partial:error");
    expect((err!.detail.error as Error).message).toBe("op blew up");
  });

  it("keeps the real error of a throwing op whose mark was cleared", () => {
    const timing = spyTiming();
    const { applier, dispatched } = makeApplier(true);
    applier.defineOp("clears", () => {
      performance.clearMarks();
      throw new Error("op blew up");
    });
    applier.apply(envelope([{ op: "clears" }]));
    const err = dispatched.find((d) => d.event === "partial:error");
    expect((err!.detail.error as Error).message).toBe("op blew up");
    expect(timing.debug).toHaveBeenCalled();
  });

  it("measures a refresh under the zone it re-GETs", () => {
    const timing = spyTiming();
    const { applier } = makeApplier(true);
    applier.apply(envelope([{ op: "refresh", zone: "feed" }]));
    expect(timing.measure).toHaveBeenCalledWith("next:apply:feed", expect.any(String));
    expect(timing.debug).toHaveBeenCalledWith(
      expect.stringMatching(/^\[next] zone "feed" refresh in \d+\.\d ms$/),
    );
  });

  it("measures a layer.open under the zone it seeds", () => {
    const timing = spyTiming();
    const { applier } = makeApplier(true);
    applier.apply(envelope([{ op: "layer.open", zone: "cart", href: "/cart/" }]));
    expect(timing.measure).toHaveBeenCalledWith("next:apply:cart", expect.any(String));
  });

  it("falls back to the verb for a layer.open naming no zone", () => {
    const timing = spyTiming();
    const { applier } = makeApplier(true);
    applier.apply(envelope([{ op: "layer.open" }]));
    expect(timing.measure).toHaveBeenCalledWith(
      "next:apply:layer.open",
      expect.any(String),
    );
  });

  it("ignores a top-level zone on a verb that does not address one", () => {
    document.body.innerHTML = '<div data-next-zone="cart">old</div>';
    const timing = spyTiming();
    const { applier } = makeApplier(true);
    // inner reads its address from target only, so a stray top-level zone must
    // not name the measurement after a zone the op never touched.
    applier.apply(
      envelope([{ op: "inner", target: { css: "[data-next-zone]" }, zone: "cart" }]),
    );
    expect(timing.measure).toHaveBeenCalledWith("next:apply:inner", expect.any(String));
  });

  it("degrades the applied signal for an unknown verb while timing it", () => {
    const timing = spyTiming();
    const { applier, dispatched } = makeApplier(true);
    applier.apply(envelope([{ op: "frobnicate" }]));
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail.ok).toBe(false);
    expect(timing.debug).toHaveBeenCalledWith(
      expect.stringMatching(/^\[next] op "frobnicate" in \d+\.\d ms$/),
    );
  });

  it("reports the span the op took, not the clock reading it started at", () => {
    const timing = spyTiming();
    // The op moves the mocked clock, so the reported number can only be the difference.
    let clock = 100;
    vi.spyOn(performance, "now").mockImplementation(() => clock);
    const { applier } = makeApplier(true);
    applier.defineOp("slow", () => {
      clock = 103.2;
    });
    applier.apply(envelope([{ op: "slow" }]));
    expect(timing.debug).toHaveBeenCalledWith('[next] op "slow" in 3.2 ms');
  });

  it("stays silent when dev is left at its default", () => {
    const timing = spyTiming();
    const applier = applierOf({
      dispatch: () => undefined,
      mergeContext: () => undefined,
      document,
    });
    applier.apply(envelope([{ op: "toast", text: "saved" }]));
    expect(timing.mark).not.toHaveBeenCalled();
    expect(timing.debug).not.toHaveBeenCalled();
  });
});

describe("Applier op errors name their target", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("a throwing op carries the human-readable address it aimed at", () => {
    const { applier, dispatched } = makeApplier();
    applier.defineOp("boom", () => {
      throw new Error("op blew up");
    });
    applier.apply(envelope([{ op: "boom", target: { zone: "cart" } }]));
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.target).toBe('zone "cart"');
  });

  it("an unknown verb carries its address too", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "frobnicate", target: { form: "a1b2" } }]));
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.target).toBe('form "a1b2"');
  });

  it("omits the key when the op names no target", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "frobnicate" }]));
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail).not.toHaveProperty("target");
  });

  it("omits the key for a target object with no recognised address", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "frobnicate", target: {} }]));
    const bare = dispatched.find((d) => d.event === "partial:error");
    expect(bare!.detail).not.toHaveProperty("target");
    const foreign = makeApplier();
    foreign.applier.apply(envelope([{ op: "frobnicate", target: { region: "cart" } }]));
    const err = foreign.dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail).not.toHaveProperty("target");
  });

  it("omits the key when the target is not an object", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "frobnicate", target: "cart" }]));
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail).not.toHaveProperty("target");
  });

  it("names the address the resolver reads, not the first key serialised", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(
      envelope([{ op: "frobnicate", target: { css: "#slot", zone: "cart" } }]),
    );
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.target).toBe('zone "cart"');
  });

  it("prefers form over the field and css addresses under it", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "frobnicate",
          target: { css: "#slot", field: ["u1", "email"], form: "a1b2" },
        },
      ]),
    );
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.target).toBe('form "a1b2"');
  });

  it("prefers field over the css address under it", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(
      envelope([
        { op: "frobnicate", target: { css: "#slot", field: ["u1", "email"] } },
      ]),
    );
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail.target).toBe('field ["u1","email"]');
  });

  it("omits the key when the recognised address carries no value", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "frobnicate", target: { zone: undefined } }]));
    const err = dispatched.find((d) => d.event === "partial:error");
    expect(err!.detail).not.toHaveProperty("target");
  });

  it("contains a throwing op whose target refuses to serialise", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { applier, dispatched } = makeApplier();
    applier.defineOp("boom", () => {
      throw new Error("op blew up");
    });
    const cyclic: Record<string, unknown> = {};
    cyclic.self = cyclic;
    applier.apply(
      envelope([
        { op: "boom", target: { zone: cyclic } },
        { op: "inner", target: { zone: "z" }, html: "new" },
      ]),
    );
    const err = dispatched.find((d) => d.event === "partial:error");
    expect((err!.detail.error as Error).message).toBe("op blew up");
    expect(err!.detail).not.toHaveProperty("target");
    // A target's description never decides whether the rest of the envelope applies.
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail.ok).toBe(false);
  });

  it("skips an unknown verb whose target refuses to serialise", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { applier, dispatched } = makeApplier();
    const cyclic: Record<string, unknown> = {};
    cyclic.self = cyclic;
    applier.apply(
      envelope([
        { op: "frobnicate", target: { zone: cyclic } },
        { op: "inner", target: { zone: "z" }, html: "new" },
      ]),
    );
    const err = dispatched.find((d) => d.event === "partial:error");
    expect((err!.detail.error as Error).message).toBe("unknown op frobnicate");
    expect(err!.detail).not.toHaveProperty("target");
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");
  });
});

describe("Applier lifecycle events", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("emits before-apply then applied", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([]));
    const names = dispatched.map((d) => d.event);
    expect(names).toEqual(["partial:before-apply", "partial:applied"]);
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail.ok).toBe(true);
  });

  it("closes the pair with a stale applied when the envelope is superseded", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { applier, dispatched } = makeApplier();
    const done = vi.fn();
    applier.apply(envelope([{ op: "inner", target: { zone: "z" }, html: "new" }]), {
      place: placeOf({ live: () => false }),
      done,
    });
    expect(dispatched.map((d) => d.event)).toEqual([
      "partial:before-apply",
      "partial:applied",
    ]);
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail).toMatchObject({ ok: false, nodes: [], stale: true });
    expect(done).toHaveBeenCalledWith(applied!.detail);
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("old");
  });

  // The place of an answer one zone shows a newer one than.
  const past = (zone: string): Place =>
    placeOf({ admits: (el) => !el?.closest(`[data-next-zone="${zone}"]`) });

  it("drops the ops aimed at a zone that shows a newer answer and applies the rest", () => {
    document.body.innerHTML =
      '<div data-next-zone="a">a0</div><div data-next-zone="b">b0</div>';
    const { applier, dispatched } = makeApplier();
    const noted: unknown[] = [];
    applier.defineOp("note", (patch) => noted.push(patch.text));
    applier.apply(
      envelope([
        { op: "inner", target: { zone: "a" }, html: "a1" },
        { op: "inner", target: { zone: "b" }, html: "b1" },
        { op: "note", text: "saved" },
      ]),
      { place: past("a") },
    );
    expect(document.querySelector('[data-next-zone="a"]')!.textContent).toBe("a0");
    expect(document.querySelector('[data-next-zone="b"]')!.textContent).toBe("b1");
    expect(noted).toEqual(["saved"]);
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail).toMatchObject({
      ok: true,
      nodes: [document.querySelector('[data-next-zone="b"]')],
    });
  });

  it.each([
    [1798647747907, 1798647747907],
    ["soon", undefined],
    [undefined, undefined],
  ])("reads the time %s of a reply ahead of its ops", (rendered, time) => {
    document.body.innerHTML = '<div data-next-zone="a">a0</div>';
    const { applier } = makeApplier();
    const seen: unknown[] = [];
    const place = placeOf({
      read: (read) => void seen.push(read.rendered),
      admits: () => seen.length > 0,
    });
    const ops = [{ op: "inner", target: { zone: "a" }, html: "a1" }];
    applier.apply(envelope(ops, { rendered }), { place });
    expect(seen).toEqual([time]);
    expect(document.body.textContent).toBe("a1");
  });

  it("drops the ops whose target sits inside such a zone and keeps page-level ops", () => {
    document.body.innerHTML =
      '<div data-next-zone="a"><p id="inside">i0</p></div><p id="outside">o0</p>';
    const { applier, merged } = makeApplier();
    applier.apply(
      envelope([
        { op: "inner", target: { css: "#inside" }, html: "i1" },
        { op: "inner", target: { css: "#outside" }, html: "o1" },
        { op: "context", data: { saved: true } },
      ]),
      { place: past("a") },
    );
    expect(document.getElementById("inside")!.textContent).toBe("i0");
    expect(document.getElementById("outside")!.textContent).toBe("o1");
    expect(merged).toEqual([{ saved: true }]);
  });

  it("tells the ops hooks of no target in a zone that shows a newer answer", () => {
    document.body.innerHTML =
      '<div data-next-zone="a">a0</div><div data-next-zone="b">b0</div>';
    const seen: unknown[] = [];
    const applier = applierOf({
      dispatch: () => undefined,
      mergeContext: () => undefined,
      document,
      hooks: { before: [], ops: [(...told) => void seen.push(told)], applied: [] },
    });
    applier.apply(
      envelope([
        { op: "inner", target: { zone: "a" }, html: "a1" },
        { op: "inner", target: { zone: "b" }, html: "b1" },
      ]),
      { place: past("a") },
    );
    expect(seen).toEqual([[[document.querySelector('[data-next-zone="b"]')], false]]);
  });

  it("applies the ops beside one whose selector no browser reads", () => {
    document.body.innerHTML =
      '<div data-next-zone="a">a0</div><div data-next-zone="b">b0</div>';
    const seen: unknown[] = [];
    const { applier, dispatched } = makeApplier();
    const told = applierOf({
      hooks: {
        before: [({ boundaries }) => void seen.push(boundaries)],
        ops: [(targets) => void seen.push(targets)],
        applied: [],
      },
    });
    const ops = [
      { op: "inner", target: { zone: "a" }, html: "a1" },
      { op: "remove", target: { css: "[[" } },
      { op: "inner", target: { zone: "b" }, html: "b1" },
    ];
    applier.apply(envelope(ops));
    expect(document.body.textContent).toBe("a1b1");
    expect(dispatched.map(({ event }) => event)).toContain("partial:error");
    told.apply(envelope(ops));
    expect(seen).toEqual([[], [...document.querySelectorAll("[data-next-zone]")]]);
  });

  it("tells the ops hooks that a page takes the place of the one on screen", () => {
    const seen: boolean[] = [];
    const applier = applierOf({
      hooks: {
        before: [],
        ops: [(_targets, page) => void seen.push(page)],
        applied: [],
      },
    });
    applier.apply(envelope([]), { place: placeOf({ page: true }) });
    applier.apply(envelope([]));
    expect(seen).toEqual([true, false]);
  });

  it("runs what an ops hook returned as its own apply lands, a nested one first", () => {
    document.body.innerHTML = '<div data-next-zone="a">a0</div>';
    const seen: string[] = [];
    const name = ({ envelope: { ops } }: Applied): string =>
      String((ops[0] as { target?: { zone?: string } }).target?.zone);
    let nested = false;
    const applier = applierOf({
      hooks: {
        before: [],
        ops: [() => (applied) => void seen.push(`landed ${name(applied)}`)],
        applied: [(applied) => void seen.push(`applied ${name(applied)}`)],
      },
      mount: {
        run() {
          if (nested) return;
          nested = true;
          applier.apply(envelope([{ op: "remove", target: { zone: "in" } }]));
        },
      },
    });
    applier.apply(envelope([{ op: "inner", target: { zone: "a" }, html: "a1" }]));
    expect(seen).toEqual(["landed in", "applied in", "landed a", "applied a"]);
  });

  it("runs what an ops hook returned past an op that failed", () => {
    const landed = vi.fn();
    const applier = applierOf({
      hooks: { before: [], ops: [() => landed], applied: [] },
    });
    applier.apply(envelope([{ op: "unheard" }]));
    expect(landed).toHaveBeenCalledWith(expect.objectContaining({ ok: false }));
  });

  it("runs what an ops hook returned past a mount callback that throws", () => {
    document.body.innerHTML = '<div data-next-zone="a">a0</div>';
    const landed = vi.fn();
    const applier = applierOf({
      hooks: { before: [], ops: [() => landed], applied: [] },
      mount: {
        run() {
          throw new Error("mount blew up");
        },
      },
    });
    const ops = [{ op: "inner", target: { zone: "a" }, html: "a1" }];
    expect(() => applier.apply(envelope(ops))).toThrow("mount blew up");
    expect(landed).toHaveBeenCalledOnce();
  });

  it("names the zones of the request on an op error, none when it named none", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "frobnicate" }]), { zones: ["cart", "list"] });
    applier.apply(envelope([{ op: "frobnicate" }]));
    applier.defineOp("boom", () => {
      throw new Error("op blew up");
    });
    applier.apply(envelope([{ op: "boom" }]), { zones: ["cart"] });
    const errors = dispatched.filter((d) => d.event === "partial:error");
    expect(errors.map((d) => d.detail.zones)).toEqual([
      ["cart", "list"],
      undefined,
      ["cart"],
    ]);
    expect("zones" in errors[1]!.detail).toBe(false);
  });

  it("names the nodes the ops touched on applied", () => {
    document.body.innerHTML = '<div data-next-zone="z"></div><p id="gone"></p>';
    const { applier, dispatched } = makeApplier();
    applier.apply(
      envelope([
        { op: "inner", target: { zone: "z" }, html: "<b>new</b>" },
        { op: "replace", target: { css: "#gone" }, html: "<i>a</i><u>b</u>" },
      ]),
    );
    const applied = dispatched.find((d) => d.event === "partial:applied");
    expect(applied!.detail.nodes).toEqual([
      document.querySelector('[data-next-zone="z"]'),
      document.querySelector("i"),
      document.querySelector("u"),
    ]);
  });

  it("a cancelled before-apply skips the ops", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { applier } = makeApplier();
    document.addEventListener("partial:before-apply", (e) => e.preventDefault(), {
      once: true,
    });
    applier.apply(envelope([{ op: "inner", target: { zone: "z" }, html: "new" }]));
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("old");
  });

  it("names the boundaries a batch will touch on before-apply", () => {
    document.body.innerHTML =
      '<div data-next-zone="z"><div id="b1" data-next-boundary="b1"></div></div>' +
      '<p id="p" data-next-boundary="b2"></p><p id="q"></p>';
    const [b1, p] = ["b1", "p"].map((id) => document.getElementById(id));
    const { applier, dispatched } = makeApplier();
    let seen: Element[] = [];
    document.addEventListener(
      "partial:before-apply",
      (event) => (seen = (event as CustomEvent<BeforeApply>).detail.boundaries),
      { once: true },
    );
    applier.apply(
      envelope([
        { op: "inner", target: { zone: "z" }, html: "new" },
        { op: "inner", target: { css: "#p" }, html: "p" },
        { op: "inner", target: { css: "#q" }, html: "q" },
        { op: "context", data: {} },
      ]),
    );
    expect(seen).toEqual([b1, p]);
    const before = dispatched.find((d) => d.event === "partial:before-apply")!.detail;
    expect(before).not.toHaveProperty("nodes");
    expect(before.hold).toEqual(expect.any(Function));
  });

  it("resolves the boundaries only when a listener reads them", () => {
    document.body.innerHTML =
      '<div data-next-zone="z"><div id="b1" data-next-boundary="b1"></div></div>';
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "inner", target: { zone: "z" }, html: "new" }]));
    const before = dispatched.find((d) => d.event === "partial:before-apply")!.detail;
    expect(Object.getOwnPropertyDescriptor(before, "boundaries")).toHaveProperty(
      "get",
      expect.any(Function),
    );
    expect(before.boundaries).toEqual([]);
  });

  it("names no boundary when the batch touches none", () => {
    document.body.innerHTML = '<div data-next-zone="z"></div>';
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "inner", target: { zone: "z" }, html: "new" }]));
    const before = dispatched.find((d) => d.event === "partial:before-apply")!.detail;
    expect(before.boundaries).toEqual([]);
  });
});

describe("Applier before-apply hold", () => {
  beforeEach(() => {
    document.body.innerHTML =
      '<div data-next-zone="a">a0</div><div data-next-zone="b">b0</div>';
  });

  const text = (name: string): string | null =>
    document.querySelector(`[data-next-zone="${name}"]`)!.textContent;
  const note = (value: string): unknown => envelope([{ op: "note", text: value }]);

  function heldApplier() {
    const made = makeApplier();
    const noted: unknown[] = [];
    made.applier.defineOp("note", (patch) => noted.push(patch.text));
    return { ...made, noted };
  }

  interface Taken {
    resume: () => void;
    hold: () => () => void;
  }

  function holdNext(): Taken {
    const taken: Taken = { resume: () => undefined, hold: () => () => undefined };
    document.addEventListener(
      "partial:before-apply",
      (event) => {
        const { hold } = (event as CustomEvent<BeforeApply>).detail;
        taken.hold = hold;
        taken.resume = hold();
      },
      { once: true },
    );
    return taken;
  }

  it("queues held batches and applies them in order on resume", () => {
    const { applier, dispatched, noted } = heldApplier();
    const taken = holdNext();
    applier.apply(note("first"));
    applier.apply(note("second"));
    expect(noted).toEqual([]);
    expect(dispatched.map((d) => d.event)).toEqual([
      "partial:before-apply",
      "partial:before-apply",
    ]);
    taken.resume();
    expect(noted).toEqual(["first", "second"]);
    taken.resume();
    applier.apply(note("third"));
    expect(noted).toEqual(["first", "second", "third"]);
  });

  it("drops a held batch whose request was superseded before the resume", () => {
    const { applier, dispatched, noted } = heldApplier();
    const taken = holdNext();
    let current = true;
    applier.apply(note("first"));
    applier.apply(note("stale"), { place: placeOf({ live: () => current }) });
    applier.apply(note("third"));
    current = false;
    taken.resume();
    expect(noted).toEqual(["first", "third"]);
    const applied = dispatched.filter((d) => d.event === "partial:applied");
    expect(applied.map((d) => d.detail.stale)).toEqual([undefined, true, undefined]);
  });

  it("runs the before hook once the holds release, right ahead of the ops", () => {
    const { applier, noted } = heldApplier();
    const taken = holdNext();
    const seen: unknown[][] = [];
    applier.apply(note("first"), { before: () => seen.push([...noted]) });
    expect(seen).toEqual([]);
    taken.resume();
    expect(seen).toEqual([[]]);
    expect(noted).toEqual(["first"]);
  });

  it("skips the before hook of a batch a newer request superseded", () => {
    const { applier, noted } = heldApplier();
    const before = vi.fn();
    applier.apply(note("stale"), { place: placeOf({ live: () => false }), before });
    expect(before).not.toHaveBeenCalled();
    expect(noted).toEqual([]);
  });

  it("waits for every hold taken on one event", () => {
    const { applier, noted } = heldApplier();
    const resumes: (() => void)[] = [];
    for (let i = 0; i < 2; i += 1) {
      document.addEventListener(
        "partial:before-apply",
        (event) => resumes.push((event as CustomEvent<BeforeApply>).detail.hold()),
        { once: true },
      );
    }
    applier.apply(note("x"));
    resumes[0]!();
    resumes[0]!();
    expect(noted).toEqual([]);
    resumes[1]!();
    expect(noted).toEqual(["x"]);
  });

  it("stops the drain when a hold opens between two held batches", () => {
    const { applier, noted } = heldApplier();
    const taken = holdNext();
    applier.apply(note("first"));
    applier.apply(note("second"));
    let again: () => void = () => undefined;
    document.addEventListener("partial:applied", () => (again = taken.hold()), {
      once: true,
    });
    taken.resume();
    expect(noted).toEqual(["first"]);
    again();
    expect(noted).toEqual(["first", "second"]);
  });

  it("keeps a cancelled batch out of the held queue", () => {
    const { applier, noted } = heldApplier();
    const taken = holdNext();
    applier.apply(note("first"));
    document.addEventListener("partial:before-apply", (e) => e.preventDefault(), {
      once: true,
    });
    applier.apply(note("cancelled"));
    taken.resume();
    expect(noted).toEqual(["first"]);
  });

  it("drops open holds and held batches on reset", () => {
    const { applier } = makeApplier();
    const taken = holdNext();
    applier.apply(envelope([{ op: "inner", target: { zone: "a" }, html: "a1" }]));
    applier._reset();
    applier.apply(envelope([{ op: "inner", target: { zone: "b" }, html: "b1" }]));
    expect(text("b")).toBe("b1");
    taken.resume();
    expect(text("a")).toBe("a0");
  });
});

describe("Applier next:removed before detach", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  // Capture next:removed at the document, the bus the layer adapter delegates on,
  // recording the target, whether it was connected at fire time, and the flags.
  function captureRemoved() {
    const seen: {
      target: Element;
      connected: boolean;
      bubbles: boolean;
      cancelable: boolean;
    }[] = [];
    const listener = (event: Event): void => {
      const target = event.target as Element;
      seen.push({
        target,
        connected: target.isConnected,
        bubbles: event.bubbles,
        cancelable: event.cancelable,
      });
    };
    document.addEventListener("next:removed", listener);
    return {
      seen,
      stop: () => document.removeEventListener("next:removed", listener),
    };
  }

  it("replace fires next:removed on the old node before it detaches", () => {
    document.body.innerHTML = '<div data-next-zone="z"><span>old</span></div>';
    const old = document.querySelector('[data-next-zone="z"]')!;
    const { applier } = makeApplier();
    const { seen, stop } = captureRemoved();
    applier.apply(
      envelope([
        { op: "replace", target: { zone: "z" }, html: '<p data-next-zone="z">new</p>' },
      ]),
    );
    stop();
    expect(seen).toHaveLength(1);
    expect(seen[0]!.target).toBe(old);
    expect(seen[0]!.connected).toBe(true);
    expect(seen[0]!.bubbles).toBe(true);
    expect(seen[0]!.cancelable).toBe(false);
  });

  it("inner fires next:removed on each old child before the swap", () => {
    document.body.innerHTML =
      '<div data-next-zone="z"><span>a</span><span>b</span></div>';
    const zone = document.querySelector('[data-next-zone="z"]')!;
    const children = Array.from(zone.children);
    const { applier } = makeApplier();
    const { seen, stop } = captureRemoved();
    applier.apply(envelope([{ op: "inner", target: { zone: "z" }, html: "<i>x</i>" }]));
    stop();
    expect(seen.map((s) => s.target)).toEqual(children);
    expect(seen.every((s) => s.connected)).toBe(true);
    expect(seen.every((s) => s.bubbles && !s.cancelable)).toBe(true);
  });

  it("remove fires next:removed on the target before it detaches", () => {
    document.body.innerHTML = '<div id="row-42">x</div>';
    const node = document.querySelector("#row-42")!;
    const { applier } = makeApplier();
    const { seen, stop } = captureRemoved();
    applier.apply(envelope([{ op: "remove", target: { css: "#row-42" } }]));
    stop();
    expect(seen).toHaveLength(1);
    expect(seen[0]!.target).toBe(node);
    expect(seen[0]!.connected).toBe(true);
  });

  it("merge fires next:removed on a deduped node it replaces in place", () => {
    document.body.innerHTML =
      '<ul data-next-zone="z"><li data-next-key="a">old</li></ul>';
    const old = document.querySelector('[data-next-key="a"]')!;
    const { applier } = makeApplier();
    const { seen, stop } = captureRemoved();
    applier.apply(
      envelope([
        {
          op: "append",
          target: { zone: "z" },
          html: '<li data-next-key="a">new</li>',
        },
      ]),
    );
    stop();
    expect(seen).toHaveLength(1);
    expect(seen[0]!.target).toBe(old);
    expect(seen[0]!.connected).toBe(true);
    expect(seen[0]!.cancelable).toBe(false);
  });

  it("morph fires next:removed on a discarded trailing child", () => {
    document.body.innerHTML =
      '<ul data-next-zone="z"><li id="a">a</li><li id="b">b</li></ul>';
    const tail = document.querySelector("#b")!;
    const { applier } = makeApplier();
    const { seen, stop } = captureRemoved();
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { zone: "z" },
          html: '<ul data-next-zone="z"><li id="a">a</li></ul>',
        },
      ]),
    );
    stop();
    expect(seen.some((s) => s.target === tail && s.connected)).toBe(true);
    expect(seen.every((s) => s.bubbles && !s.cancelable)).toBe(true);
  });
});

describe("Applier custom ops and reset", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("runs a registered custom op", () => {
    const { applier } = makeApplier();
    const seen: unknown[] = [];
    applier.defineOp("confetti", (patch) => seen.push(patch.origin));
    applier.apply(envelope([{ op: "confetti", origin: "button" }]));
    expect(seen).toEqual(["button"]);
  });

  it("_reset drops custom ops and keeps built-ins", () => {
    const { applier, dispatched } = makeApplier();
    applier.defineOp("confetti", () => undefined);
    applier._reset();
    applier.apply(envelope([{ op: "confetti" }]));
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(true);
  });
});

describe("Applier morph verb", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("morph reuses the live node and preserves an active value", () => {
    document.body.innerHTML =
      '<form data-next-action="u1"><input name="email" value="server"></form>';
    const input = document.querySelector<HTMLInputElement>('[name="email"]')!;
    input.value = "typed";
    input.focus();
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { form: "u1" },
          html: '<form data-next-action="u1"><input name="email" value="server"></form>',
        },
      ]),
    );
    expect(document.querySelector('[name="email"]')).toBe(input);
    expect(input.value).toBe("typed");
  });

  it("morph syncs an inactive field to the server value", () => {
    document.body.innerHTML = '<div data-next-zone="z"><p>old</p></div>';
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { zone: "z" },
          html: '<div data-next-zone="z"><p>new</p></div>',
        },
      ]),
    );
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");
  });

  it("morph neutralises scripts before the engine sees them", () => {
    document.body.innerHTML = '<div data-next-zone="z"></div>';
    const ran = vi.fn();
    (window as unknown as { __ran: () => void }).__ran = ran;
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { zone: "z" },
          html: '<div data-next-zone="z"><p>safe</p><script>window.__ran()</script></div>',
        },
      ]),
    );
    expect(document.querySelector('[data-next-zone="z"] script')).toBeNull();
    expect(ran).not.toHaveBeenCalled();
  });

  it("morph with extract carves the target out of a full document", () => {
    document.body.innerHTML = '<div data-next-zone="z"><span>old</span></div>';
    const { applier } = makeApplier();
    const full =
      "<html><body><header>chrome</header>" +
      '<div data-next-zone="z"><span>fresh</span></div></body></html>';
    applier.apply(
      envelope([{ op: "morph", target: { zone: "z" }, html: full, extract: true }]),
    );
    const zone = document.querySelector('[data-next-zone="z"]')!;
    expect(zone.textContent).toBe("fresh");
    expect(document.querySelector("header")).toBeNull();
  });

  it("morph with extract keeps a table row in its table context", () => {
    document.body.innerHTML =
      '<table><tbody><tr data-next-zone="r"><td>old</td></tr></tbody></table>';
    const { applier } = makeApplier();
    // A full-document reply: text/html parsing seats the tr inside its table, so
    // extract finds an intact <tr> rather than a stripped fragment.
    const full =
      "<html><body><table><tbody>" +
      '<tr data-next-zone="r"><td>fresh</td></tr></tbody></table></body></html>';
    applier.apply(
      envelope([{ op: "morph", target: { zone: "r" }, html: full, extract: true }]),
    );
    const row = document.querySelector('[data-next-zone="r"]')!;
    expect(row.tagName).toBe("TR");
    expect(row.textContent).toBe("fresh");
  });

  it("morph with extract fails the op when the target is absent from the document", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { applier, dispatched } = makeApplier();
    let applied: { ok: boolean } | undefined;
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { zone: "z" },
          html: '<html><body><div id="other">another div</div></body></html>',
          extract: true,
        },
      ]),
      { done: (result) => (applied = result) },
    );
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("old");
    expect(applied).toMatchObject({ ok: false });
    const errors = dispatched.filter((d) => d.event === "partial:error");
    expect(errors).toHaveLength(1);
    expect(errors[0]!.detail).toMatchObject({ kind: "op", op: "morph" });
  });

  it("morph with extract never turns the submitted form into another form of the reply", () => {
    document.body.innerHTML =
      '<form data-next-action="u1" action="/_next/form/u1/">' +
      '<input name="title" value="typed"></form>';
    const { applier, dispatched } = makeApplier();
    const full =
      '<html><body><form id="search" action="/search/"><input name="q"></form>' +
      "<p>You may no longer edit this.</p></body></html>";
    applier.apply(
      envelope([{ op: "morph", target: { form: "u1" }, html: full, extract: true }]),
    );
    const form = document.querySelector("form")!;
    expect(form.getAttribute("action")).toBe("/_next/form/u1/");
    expect(form.getAttribute("data-next-action")).toBe("u1");
    expect(form.querySelector("input")!.getAttribute("name")).toBe("title");
    expect(dispatched.filter((d) => d.event === "partial:error")).toHaveLength(1);
  });

  it("resolves a form target to the instance carrying the request key", () => {
    document.body.innerHTML =
      '<form data-next-action="u1" data-next-key="a"><i>A</i></form>' +
      '<form data-next-action="u1" data-next-key="b"><i>B</i></form>';
    const { applier } = makeApplier();
    applier.apply(
      envelope([{ op: "inner", target: { form: "u1" }, html: "<i>hit</i>" }]),
      { key: "b" },
    );
    const forms = document.querySelectorAll('[data-next-action="u1"]');
    expect(forms[0]!.textContent).toBe("A");
    expect(forms[1]!.textContent).toBe("hit");
  });

  it("resolves a form target to the first match when no request key is set", () => {
    document.body.innerHTML =
      '<form data-next-action="u1" data-next-key="a"><i>A</i></form>' +
      '<form data-next-action="u1" data-next-key="b"><i>B</i></form>';
    const { applier } = makeApplier();
    applier.apply(
      envelope([{ op: "inner", target: { form: "u1" }, html: "<i>hit</i>" }]),
    );
    const forms = document.querySelectorAll('[data-next-action="u1"]');
    expect(forms[0]!.textContent).toBe("hit");
    expect(forms[1]!.textContent).toBe("B");
  });

  it.each([
    ["the form without a key when no form has the key", ["a", null], ["A", "hit"]],
    ["the form with the key ahead of one without any", [null, "3"], ["A", "hit"]],
    ["no form when every one has another key", ["a", "b"], ["A", "B"]],
  ])("resolves the form of a keyed request to %s", (_name, keys, texts) => {
    document.body.innerHTML = keys
      .map((key, at) => {
        const attr = key === null ? "" : `data-next-key="${key}"`;
        return `<form data-next-action="u1" ${attr}><b>${"AB"[at]!}</b></form>`;
      })
      .join("");
    const { applier, dispatched } = makeApplier();
    applier.apply(
      envelope([{ op: "inner", target: { form: "u1" }, html: "<i>hit</i>" }]),
      { key: "3" },
    );
    const forms = [...document.querySelectorAll("form")];
    expect(forms.map((form) => form.textContent)).toEqual(texts);
    expect(dispatched.filter((d) => d.event === "partial:error")).toEqual([]);
  });

  it.each([
    ["the row of its key", "b", ["b"]],
    ["no row of another key", "3", []],
  ])("resolves a field of a keyed request to %s", (_name, key, removed) => {
    const row = (name: string): string =>
      `<form data-next-action="u1" data-next-key="${name}"><input name="f"></form>`;
    document.body.innerHTML = row("a") + row("b");
    const { applier } = makeApplier();
    applier.apply(envelope([{ op: "remove", target: { field: ["u1", "f"] } }]), {
      key,
    });
    const bare = [...document.querySelectorAll("form:not(:has(input))")];
    expect(bare.map((form) => form.getAttribute("data-next-key"))).toEqual(removed);
  });

  it("extract carves the form instance matching the request key", () => {
    document.body.innerHTML =
      '<form data-next-action="u1" data-next-key="a"><i>A</i></form>' +
      '<form data-next-action="u1" data-next-key="b"><i>B</i></form>';
    const { applier } = makeApplier();
    const full =
      "<html><body>" +
      '<form data-next-action="u1" data-next-key="a"><i>A-fresh</i></form>' +
      '<form data-next-action="u1" data-next-key="b"><i>B-fresh</i></form>' +
      "</body></html>";
    applier.apply(
      envelope([{ op: "morph", target: { form: "u1" }, html: full, extract: true }]),
      { key: "b" },
    );
    const forms = document.querySelectorAll('[data-next-action="u1"]');
    expect(forms[0]!.textContent).toBe("A");
    expect(forms[1]!.textContent).toBe("B-fresh");
  });

  it("morph is a no-op when the target is missing", () => {
    const { applier } = makeApplier();
    expect(() =>
      applier.apply(
        envelope([{ op: "morph", target: { zone: "missing" }, html: "<p>x</p>" }]),
      ),
    ).not.toThrow();
  });

  it("treats every field as clean under a snapshot with no dirty predicate wired", () => {
    document.body.innerHTML =
      '<form data-next-action="u1"><input name="email" value="old"></form>';
    const input = document.querySelector<HTMLInputElement>('[name="email"]')!;
    input.value = "typed";
    // The tracker saw no touch, so it reports no field dirty for the threaded snapshot
    // and the server value still wins.
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { form: "u1" },
          html: '<form data-next-action="u1"><input name="email" value="new"></form>',
        },
      ]),
      { snapshot: 0 },
    );
    expect(input.value).toBe("new");
  });

  it("morph treats every field as clean when no snapshot threads in", () => {
    document.body.innerHTML =
      '<form data-next-action="u1"><input name="email" value="old"></form>';
    const input = document.querySelector<HTMLInputElement>('[name="email"]')!;
    input.value = "typed";
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { form: "u1" },
          html: '<form data-next-action="u1"><input name="email" value="new"></form>',
        },
      ]),
    );
    expect(input.value).toBe("new");
  });

  it("morph by field target resolves a named field inside a form", () => {
    document.body.innerHTML =
      '<form data-next-action="u1"><input name="email" value="old"></form>';
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { field: ["u1", "email"] },
          html: '<input name="email" value="new">',
        },
      ]),
    );
    expect(document.querySelector<HTMLInputElement>('[name="email"]')!.value).toBe(
      "new",
    );
  });

  it("morph by field target is a no-op when the form is missing", () => {
    const { applier } = makeApplier();
    expect(() =>
      applier.apply(
        envelope([
          { op: "morph", target: { field: ["gone", "email"] }, html: "<input>" },
        ]),
      ),
    ).not.toThrow();
  });

  it("does not sync a dirty field built from the wire snapshot", () => {
    document.body.innerHTML =
      '<form data-next-action="u1"><input name="email" value="old"></form>';
    const input = document.querySelector<HTMLInputElement>('[name="email"]')!;
    input.value = "typed";
    const dispatched: Dispatched[] = [];
    const applier = applierOf({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      mergeContext: () => undefined,
      document,
      dirty: { ...createDirtyTracker(), isDirtySince: () => (el) => el === input },
    });
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { form: "u1" },
          html: '<form data-next-action="u1"><input name="email" value="new"></form>',
        },
      ]),
      { snapshot: 0 },
    );
    expect(input.value).toBe("typed");
  });

  it("keeps a tick over every answer whose request left before it", () => {
    const boxes = (...values: string[]): string =>
      '<form data-next-action="u1">' +
      values
        .map((v, at) => `<input type="checkbox" id="c${at}" name="c" value="${v}">`)
        .join("") +
      "</form>";
    document.body.innerHTML = boxes("a", "b");
    const dirty = createDirtyTracker();
    dirty.install(document);
    const snapshot = dirty.snapshot();
    document.querySelector<HTMLInputElement>("#c1")!.click();
    const applier = applierOf({ dirty });
    const html = boxes("new", "a", "b");
    const answer = envelope([{ op: "morph", target: { form: "u1" }, html }]);
    applier.apply(answer, { snapshot });
    applier.apply(answer, { snapshot });
    dirty._reset();
    expect(new FormData(document.querySelector("form")!).getAll("c")).toEqual(["b"]);
  });

  it("keeps a touched details open under a patch the user never asked for", () => {
    document.body.innerHTML =
      '<div data-next-zone="z"><details id="d" open></details></div>';
    const details = document.querySelector<HTMLDetailsElement>("#d")!;
    const dispatched: Dispatched[] = [];
    const applier = applierOf({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      mergeContext: () => undefined,
      document,
      // The user toggled the detail before this poll response, so it reads as
      // touched even though its stamp predates the request snapshot.
      dirty: { ...createDirtyTracker(), isTouched: (el) => el === details },
    });
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { zone: "z" },
          html: '<div data-next-zone="z"><details id="d"></details></div>',
        },
      ]),
      { snapshot: 0 },
    );
    expect(document.querySelector("#d")!.hasAttribute("open")).toBe(true);
  });

  it("syncs an untouched details from the server", () => {
    document.body.innerHTML =
      '<div data-next-zone="z"><details id="d" open></details></div>';
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { zone: "z" },
          html: '<div data-next-zone="z"><details id="d"></details></div>',
        },
      ]),
    );
    expect(document.querySelector("#d")!.hasAttribute("open")).toBe(false);
  });
});

describe("Applier verbs default an absent html to empty", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("morph with no html parses an empty fragment without throwing", () => {
    document.body.innerHTML = '<div data-next-zone="z"><span>old</span></div>';
    const { applier } = makeApplier();
    expect(() =>
      applier.apply(envelope([{ op: "morph", target: { zone: "z" } }])),
    ).not.toThrow();
    expect(document.querySelector('[data-next-zone="z"]')).not.toBeNull();
  });

  it("replace with no html drops the target with no replacement node", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { applier } = makeApplier();
    applier.apply(envelope([{ op: "replace", target: { zone: "z" } }]));
    expect(document.querySelector('[data-next-zone="z"]')).toBeNull();
  });

  it("inner with no html clears the target contents", () => {
    document.body.innerHTML = '<div data-next-zone="z"><span>old</span></div>';
    const { applier } = makeApplier();
    applier.apply(envelope([{ op: "inner", target: { zone: "z" } }]));
    expect(document.querySelector('[data-next-zone="z"]')!.innerHTML).toBe("");
  });

  it("append with no html appends nothing", () => {
    document.body.innerHTML = '<ul data-next-zone="z"><li>a</li></ul>';
    const { applier } = makeApplier();
    applier.apply(envelope([{ op: "append", target: { zone: "z" } }]));
    expect(document.querySelectorAll("li")).toHaveLength(1);
  });
});

describe("Applier replace stays a wholesale opt-out", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("replace is a no-op when the target is missing", () => {
    const { applier } = makeApplier();
    expect(() =>
      applier.apply(
        envelope([{ op: "replace", target: { zone: "gone" }, html: "<p>x</p>" }]),
      ),
    ).not.toThrow();
  });

  it("replace swaps the node and does not preserve a live value", () => {
    document.body.innerHTML =
      '<form data-next-action="u1"><input name="email" value="server"></form>';
    const old = document.querySelector<HTMLInputElement>('[name="email"]')!;
    old.value = "typed";
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "replace",
          target: { form: "u1" },
          html: '<form data-next-action="u1"><input name="email" value="server"></form>',
        },
      ]),
    );
    const fresh = document.querySelector<HTMLInputElement>('[name="email"]')!;
    expect(fresh).not.toBe(old);
    expect(fresh.value).toBe("server");
  });
});

describe("Applier csrf rotation", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("rotates the token in every form of the document", () => {
    document.body.innerHTML =
      '<form><input name="csrfmiddlewaretoken" value="old"></form>' +
      '<form><input name="csrfmiddlewaretoken" value="old"></form>';
    const { applier } = makeApplier();
    const result: Envelope = applier.apply(
      envelope([], { csrf: { header: "X-CSRFToken", token: "fresh" } }),
    );
    const inputs = document.querySelectorAll<HTMLInputElement>(
      'input[name="csrfmiddlewaretoken"]',
    );
    expect([...inputs].map((i) => i.value)).toEqual(["fresh", "fresh"]);
    expect(result.csrf).toEqual({ header: "X-CSRFToken", token: "fresh" });
  });
});

describe("Applier layer, toast, and url verbs", () => {
  function makeLayerApplier() {
    const calls: { verb: string; args: unknown[] }[] = [];
    const layers = stubBridge({
      open: async (opener, href, zone) =>
        void calls.push({ verb: "open", args: [opener, href, zone] }),
      close: (detail) => calls.push({ verb: "close", args: [detail] }),
      head: (patch, owner, page) =>
        calls.push({ verb: "head", args: [patch, owner, page] }),
      toast: (text, variant) => {
        calls.push({ verb: "toast", args: [text, variant] });
        return document.createElement("div");
      },
    });
    const history = {
      push: (href: string) => calls.push({ verb: "push", args: [href] }),
      replace: (href: string) => calls.push({ verb: "replace", args: [href] }),
    };
    const applier = applierOf({
      dispatch: () => undefined,
      mergeContext: () => undefined,
      document,
      layers: () => layers,
      navigation: () => navigationOf({ dispatch: () => undefined, history }),
    });
    return { applier, calls };
  }

  it("layer.open routes an href and zone into the stack with a null opener", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(envelope([{ op: "layer.open", href: "/w/", zone: "wiz" }]));
    expect(calls).toEqual([{ verb: "open", args: [null, resolved("/w/"), "wiz"] }]);
  });

  it.each([
    ["ssh/", "/a/1/ssh/"],
    ["../b/?q=1#c", "/a/b/?q=1#c"],
  ])(
    "layer.open resolves the href %j from /a/1/ to %j as the op runs",
    (href, path) => {
      window.history.replaceState(null, "", "/a/1/");
      try {
        const { applier, calls } = makeLayerApplier();
        applier.apply(envelope([{ op: "layer.open", href, zone: "wiz" }]));
        expect(calls).toEqual([
          { verb: "open", args: [null, `${location.origin}${path}`, "wiz"] },
        ]);
      } finally {
        window.history.replaceState(null, "", "/");
      }
    },
  );

  it.each([
    { op: "layer.open", href: "https://[::1", zone: "wiz" },
    { op: "url", href: "http://exa mple.com/" },
  ])("fails the $op op whose href parses as no URL", (op) => {
    const errors: Record<string, unknown>[] = [];
    const written: string[] = [];
    const open = vi.fn<LayerBridge["open"]>();
    const applier = applierOf({
      dispatch: (event, detail) => {
        if (event === "partial:error") errors.push(detail);
      },
      mergeContext: () => undefined,
      document,
      layers: () => stubBridge({ open }),
      navigation: () =>
        navigationOf({
          dispatch: () => undefined,
          history: {
            push: (href) => written.push(href),
            replace: (href) => written.push(href),
          },
        }),
    });
    applier.apply(envelope([op]));
    expect(open).not.toHaveBeenCalled();
    expect(written).toEqual([]);
    expect(errors).toEqual([{ kind: "op", op: op.op, error: expect.any(TypeError) }]);
  });

  it("layer.open seeds a zone-only open with an undefined href", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(envelope([{ op: "layer.open", zone: "cart" }]));
    expect(calls).toEqual([{ verb: "open", args: [null, undefined, "cart"] }]);
  });

  it("layer.open with an href and no zone is dropped as malformed", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(envelope([{ op: "layer.open", href: "/w/" }]));
    expect(calls).toEqual([]);
  });

  it("layer.open with neither zone nor href still opens a bare modal", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(envelope([{ op: "layer.open" }]));
    expect(calls).toEqual([{ verb: "open", args: [null, undefined, undefined] }]);
  });

  it("toast without text is a no-op", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(envelope([{ op: "toast" }]));
    expect(calls).toEqual([]);
  });

  it("layer.close carries result and dismiss, omitting an absent reason", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(envelope([{ op: "layer.close", result: { id: 7 }, dismiss: false }]));
    expect(calls[0]).toEqual({
      verb: "close",
      args: [{ result: { id: 7 }, dismiss: false }],
    });
  });

  it("layer.close threads an explicit reason to the stack", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(envelope([{ op: "layer.close", dismiss: true, reason: "escape" }]));
    expect(calls[0]).toEqual({
      verb: "close",
      args: [{ result: undefined, dismiss: true, reason: "escape" }],
    });
  });

  it("meta hands the head, the address and the page of the envelope to the stack", () => {
    const { applier, calls } = makeLayerApplier();
    const page = document.body;
    applier.apply(envelope([{ op: "meta", title: "Inbox (3)" }]), { owner: "/inbox/" });
    applier.apply(envelope([{ op: "meta", title: "Live", robots: null }]), {
      page,
      owner: "/b/",
    });
    applier.apply(envelope([{ op: "meta", title: "Saved" }]));
    expect(calls).toEqual([
      { verb: "head", args: [{ title: "Inbox (3)" }, "/inbox/", undefined] },
      { verb: "head", args: [{ title: "Live", robots: null }, "/b/", page] },
      { verb: "head", args: [{ title: "Saved" }, undefined, undefined] },
    ]);
  });

  it("two meta ops in one envelope reach the stack once, the later tag winning", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(
      envelope([
        { op: "meta", title: "First", description: "kept" },
        { op: "meta", title: "Second" },
      ]),
    );
    expect(calls).toEqual([
      {
        verb: "head",
        args: [{ title: "Second", description: "kept" }, undefined, undefined],
      },
    ]);
  });

  it("an envelope moving the address bar writes it, then heads the top of the stack", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(
      envelope([
        { op: "meta", title: "Page 2" },
        { op: "url", href: "/list/?page=2" },
      ]),
      { owner: "/list/?page=2" },
    );
    expect(calls).toEqual([
      { verb: "push", args: [resolved("/list/?page=2")] },
      { verb: "head", args: [{ title: "Page 2" }, undefined, undefined] },
    ]);
  });

  it("meta with no readable tag never reaches the stack", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(envelope([{ op: "meta", title: 7, canonical: false }]));
    expect(calls).toEqual([]);
  });

  it("toast hands text and a defaulted variant to the stack", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(envelope([{ op: "toast", text: "saved" }]));
    expect(calls).toEqual([{ verb: "toast", args: ["saved", "info"] }]);
  });

  it("the toast item the stack returns joins the mount pass and the applied nodes", () => {
    const item = document.createElement("div");
    document.body.append(item);
    const run = vi.fn<MountRegistry["run"]>();
    let nodes: unknown;
    const applier = applierOf({
      dispatch: (event, detail) => {
        if (event === "partial:applied") nodes = detail.nodes;
      },
      mergeContext: () => undefined,
      document,
      layers: () => stubBridge({ toast: () => item }),
      mount: { run },
    });
    applier.apply(envelope([{ op: "toast", text: "saved" }]));
    item.remove();
    expect(run.mock.calls).toEqual([[item]]);
    expect(nodes).toEqual([item]);
  });

  it("url pushes by default and replaces on the explicit action", () => {
    const { applier, calls } = makeLayerApplier();
    applier.apply(
      envelope([
        { op: "url", href: "/a/" },
        { op: "url", action: "replace", href: "/b/" },
      ]),
    );
    expect(calls).toEqual([
      { verb: "push", args: [resolved("/a/")] },
      { verb: "replace", args: [resolved("/b/")] },
    ]);
  });

  it("a zone target resolves through the layer bridge first", () => {
    document.body.innerHTML = '<div data-next-zone="z">page</div>';
    const { applier } = makeLayerApplier();
    applier.apply(envelope([{ op: "inner", target: { zone: "z" }, html: "patched" }]));
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("patched");
  });

  it("a form target resolves through the layer stack, modal form first", () => {
    document.body.innerHTML =
      '<form data-next-action="u1" id="page-form"></form>' +
      '<dialog><div><form data-next-action="u1" id="modal-form"></form></div></dialog>';
    const layers = stubBridge({
      resolveZone: () => null,
      resolveSelector: (selector) => document.querySelector(`dialog ${selector}`),
    });
    const applier = applierOf({
      dispatch: () => undefined,
      mergeContext: () => undefined,
      document,
      layers: () => layers,
    });
    applier.apply(envelope([{ op: "inner", target: { form: "u1" }, html: "patched" }]));
    expect(document.getElementById("modal-form")!.innerHTML).toBe("patched");
    expect(document.getElementById("page-form")!.innerHTML).toBe("");
  });
});

describe("Applier target lookup", () => {
  it.each([
    ["morph", '<div data-next-zone="a">x</div>'],
    ["replace", '<div data-next-zone="a">x</div>'],
    ["inner", "<b>x</b>"],
    ["append", "<b>x</b>"],
    ["prepend", "<b>x</b>"],
    ["remove", ""],
  ])("finds the node of a %s once, to judge it and to write it", (op, html) => {
    document.body.innerHTML = '<div data-next-zone="a"></div>';
    const resolveZone = vi.fn(zoneIn);
    const layers = stubBridge({ resolveZone });
    const applier = applierOf({ layers: () => layers });
    const place = placeOf();
    applier.apply(envelope([{ op, target: { zone: "a" }, html }]), { place });
    expect(document.body.textContent).toBe(html && "x");
    expect(resolveZone).toHaveBeenCalledTimes(1);
  });
});

describe("Applier layer.close shuts the layer its request came from", () => {
  interface Opened {
    lower: HTMLDialogElement;
    host: string;
  }

  let layers: Stack;
  let closed: string[];

  beforeEach(async () => {
    document.body.innerHTML = "";
    closed = [];
    const fire = fireOf((event, detail) => {
      if (event === "partial:layer-accepted")
        closed.push(`accepted ${String(detail.result)}`);
      if (event === "partial:layer-dismissed")
        closed.push(`dismissed ${String(detail.reason)}`);
    });
    const navigation = navigationOf({ dispatch: () => undefined });
    layers = createStack({
      fire,
      chunk: landed(createLayers),
      build: (factory) =>
        factory({
          fire,
          ...layerSeams,
          fetch: async () => none("ok"),
          document,
          dialog: { open: () => () => undefined },
          navigation,
        }),
      navigation,
      navigate: () => undefined,
    });
  });

  afterEach(() => {
    layers._reset();
    window.history.replaceState(null, "", "/");
  });

  it.each<[string, (opened: Opened) => ApplyOptions, string[], boolean[]]>([
    [
      "the lower layer a sender inside it names",
      ({ lower }) => ({ page: lower }),
      ["dismissed parent", "accepted 1"],
      [false, false],
    ],
    [
      "no layer for a sender outside every layer, whatever its address",
      () => ({ page: document.body, owner: "/b/" }),
      [],
      [true, true],
    ],
    [
      "the top layer for a caller naming neither",
      () => ({}),
      ["accepted 1"],
      [true, false],
    ],
    [
      "the layer showing the page of a stream",
      () => ({ owner: "/a/" }),
      ["dismissed parent", "accepted 1"],
      [false, false],
    ],
    [
      "no layer for a stream of the host page",
      ({ host }) => ({ owner: host }),
      [],
      [true, true],
    ],
    [
      "no layer for a stream of a page none shows",
      () => ({ owner: "/gone/" }),
      [],
      [true, true],
    ],
  ])("closes %s", async (_name, options, events, open) => {
    const host = location.pathname;
    await layers.open(null, "/a/", "a");
    await layers.open(null, "/b/", "b");
    const [lower, upper] = document.querySelectorAll("dialog");
    const applier = applierOf({
      dispatch: () => undefined,
      mergeContext: () => undefined,
      document,
      layers: () => layers,
    });
    applier.apply(
      envelope([{ op: "layer.close", result: 1 }]),
      options({ lower: lower!, host }),
    );
    expect(closed).toEqual(events);
    expect([lower!.isConnected, upper!.isConnected]).toEqual(open);
  });
});

describe("Applier page-scoped zone resolve", () => {
  function makeRecordingApplier() {
    const asked: [page: Element | undefined, alone: boolean][] = [];
    const layers = stubBridge({
      resolveZone: (name, page, alone = false) => {
        asked.push([page, alone]);
        return zoneIn(name);
      },
      resolveSelector: (selector, page, alone = false) => {
        asked.push([page, alone]);
        return document.querySelector(selector);
      },
    });
    const applier = applierOf({
      dispatch: () => undefined,
      mergeContext: () => undefined,
      document,
      layers: () => layers,
    });
    return { applier, asked };
  }

  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("threads the page of an envelope into the layer resolve", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { applier, asked } = makeRecordingApplier();
    applier.apply(envelope([{ op: "inner", target: { zone: "z" }, html: "new" }]), {
      page: document.body,
    });
    expect(asked).toEqual([[document.body, false]]);
    expect(document.querySelector('[data-next-zone="z"]')!.textContent).toBe("new");
  });

  it("a direct apply resolves zones with no page", () => {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const { applier, asked } = makeRecordingApplier();
    applier.apply(envelope([{ op: "inner", target: { zone: "z" }, html: "new" }]));
    expect(asked).toEqual([[undefined, false]]);
  });

  describe("of an answer sent from one page about a zone found on another", () => {
    const found = document.createElement("dialog");
    const sender = document.createElement("dialog");
    const close = { op: "layer.close" };

    it.each<[string, Target, unknown[], [Element, boolean]]>([
      ["a zone the request named, only where it was", { zone: "z" }, [], [found, true]],
      ["any other zone, from the sender on", { zone: "y" }, [], [sender, false]],
      ["a form, only by the sender", { form: "u1" }, [], [sender, true]],
      ["a field, only by the sender", { field: ["u1", "f"] }, [], [sender, true]],
      [
        "a zone the request named, from the sender on once the answer closes its layer",
        { zone: "z" },
        [close],
        [sender, false],
      ],
      [
        "a form, from the sender on once the answer closes its layer",
        { form: "u1" },
        [close],
        [sender, false],
      ],
    ])("looks for %s", (_name, target, ops, wanted) => {
      const { applier, asked } = makeRecordingApplier();
      applier.apply(envelope([{ op: "remove", target }, ...ops]), {
        page: sender,
        pages: new Map([["z", found]]),
      });
      expect(asked).toEqual([wanted]);
    });
  });

  it("resolves the boundaries of before-apply only when read, against the same page", () => {
    document.body.innerHTML =
      '<div data-next-zone="z"><i data-next-boundary="b"></i></div>';
    const { applier, asked } = makeRecordingApplier();
    const read: Element[][] = [];
    document.addEventListener(
      "partial:before-apply",
      (event) => read.push((event as CustomEvent<BeforeApply>).detail.boundaries),
      { once: true },
    );
    applier.apply(envelope([{ op: "inner", target: { zone: "z" }, html: "new" }]), {
      page: document.body,
    });
    expect(read).toEqual([[expect.objectContaining({ tagName: "I" })]]);
    expect(asked).toEqual([
      [document.body, false],
      [document.body, false],
    ]);
  });
});

describe("Applier visit verb", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  function makeVisitApplier() {
    const visited: string[] = [];
    const dispatched: Dispatched[] = [];
    const applier = applierOf({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      mergeContext: () => undefined,
      document,
      visit: (href) => visited.push(href),
    });
    return { applier, visited, dispatched };
  }

  it("visit navigates to an internal href and emits no error", () => {
    const { applier, visited, dispatched } = makeVisitApplier();
    applier.apply(envelope([{ op: "visit", href: "/dashboard/" }]));
    expect(visited).toEqual([`${location.origin}/dashboard/`]);
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
  });

  it("visit navigates to a cross-origin href through the same seam", () => {
    const { applier, visited } = makeVisitApplier();
    applier.apply(envelope([{ op: "visit", href: "https://example.com/oauth/" }]));
    expect(visited).toEqual(["https://example.com/oauth/"]);
  });

  it.each([
    "javascript:alert(1)",
    "JavaScript:alert(1)",
    " \tjava\nscript:alert(1)",
    "data:text/html,x",
    "vbscript:x",
  ])("visit drops the %j scheme", (href) => {
    const { applier, visited } = makeVisitApplier();
    applier.apply(envelope([{ op: "visit", href, external: true }]));
    expect(visited).toEqual([]);
  });

  it("visit resolves a scheme-relative href against the page", () => {
    const { applier, visited } = makeVisitApplier();
    applier.apply(envelope([{ op: "visit", href: "//example.com/x/" }]));
    expect(visited).toEqual([`${location.protocol}//example.com/x/`]);
  });

  it("visit without an href is a no-op", () => {
    const { applier, visited, dispatched } = makeVisitApplier();
    applier.apply(envelope([{ op: "visit" }]));
    expect(visited).toEqual([]);
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
  });

  it("visit goes to the request that asked, with the refusal the server marks", () => {
    const { applier, visited } = makeVisitApplier();
    const visit = vi.fn<NonNullable<ApplyOptions["visit"]>>();
    const login = "/login/?next=/x/";
    applier.apply(envelope([{ op: "visit", href: "/x/" }]), { visit });
    applier.apply(envelope([{ op: "visit", href: login, refused: true }]), { visit });
    applier.apply(envelope([{ op: "visit", href: login, refused: "yes" }]), { visit });
    expect(visit.mock.calls).toEqual([
      [`${location.origin}/x/`, false],
      [`${location.origin}${login}`, true],
      [`${location.origin}${login}`, false],
    ]);
    expect(visited).toEqual([]);
  });
});

describe("an envelope of another release", () => {
  function staleApplier() {
    document.body.innerHTML = '<div data-next-zone="z">old</div>';
    const seen: string[] = [];
    const visited: string[] = [];
    const manifests: (readonly Asset[])[] = [];
    const renew = vi.fn<AssetBridge["renew"]>();
    const applier = applierOf({
      dispatch: (event) => seen.push(event),
      visit: (href) => visited.push(href),
      assets: () => ({
        loadCss: (manifest, done) => {
          manifests.push(manifest);
          done();
        },
        loadJs: (manifest) => manifests.push(manifest),
        stale: (version) => version !== "v1",
        renew,
      }),
    });
    return { applier, seen, visited, manifests, renew };
  }

  const swap = { op: "inner", target: { zone: "z" }, html: "new" };
  const asset = { kind: "js", url: "/static/new.js", load: "script" };
  const zone = (): string | null =>
    document.querySelector('[data-next-zone="z"]')!.textContent;

  it("only visits, dropping the other ops and the assets", () => {
    const h = staleApplier();
    const done = vi.fn<NonNullable<ApplyOptions["done"]>>();
    const visit = { op: "visit", href: "/login/" };
    const applied = h.applier.apply(
      envelope([swap, visit, { op: "url", href: "/moved/" }], {
        version: "v2",
        assets: [asset],
      }),
      { done },
    );
    expect(zone()).toBe("old");
    expect(h.visited).toEqual([`${location.origin}/login/`]);
    expect(h.manifests).toEqual([[], []]);
    expect(h.renew).not.toHaveBeenCalled();
    expect(applied.ops).toEqual([visit]);
    expect(done).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ ok: true }));
  });

  it("loads the page of its release when it visits nowhere, applying nothing", () => {
    const h = staleApplier();
    const done = vi.fn<NonNullable<ApplyOptions["done"]>>();
    const applied = h.applier.apply(envelope([swap], { version: "v2" }), { done });
    expect(zone()).toBe("old");
    expect(h.renew).toHaveBeenCalledExactlyOnceWith("v2", undefined, false, undefined);
    expect([h.seen, h.manifests]).toEqual([[], []]);
    expect(done).toHaveBeenCalledExactlyOnceWith({ envelope: applied, ok: false });
  });

  it("applies whole when the release is the one of the page", () => {
    const h = staleApplier();
    h.applier.apply(envelope([swap, { op: "visit", href: "/x/" }]));
    expect(zone()).toBe("new");
    expect(h.visited).toEqual([`${location.origin}/x/`]);
    expect(h.renew).not.toHaveBeenCalled();
  });
});

describe("Applier keeps overlapping applies apart across the CSS gate", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  // An asset bridge whose loadCss defers done whenever the manifest ships CSS,
  // so a test resumes the gated apply by hand. With no CSS the gate is
  // straight-through, the path a same-tick second apply takes.
  function deferringAssets(): { bridge: AssetBridge; flush: () => void } {
    const pending: (() => void)[] = [];
    const bridge: AssetBridge = {
      loadCss(manifest: Asset[], done: () => void) {
        if (manifest.some((a) => a.kind === "css")) pending.push(done);
        else done();
      },
      loadJs: () => undefined,
      stale: () => false,
      renew: () => true,
    };
    return {
      bridge,
      flush: () => {
        for (const done of pending.splice(0)) done();
      },
    };
  }

  it("binds each envelope's dirty predicate, request key, and touched set to its own apply", () => {
    document.body.innerHTML =
      '<form data-next-action="u1" data-next-key="a"><input name="f" value="server-a"></form>' +
      '<form data-next-action="u1" data-next-key="b"><input name="f" value="server-b"></form>';
    const forms = document.querySelectorAll<HTMLFormElement>('[data-next-action="u1"]');
    const inputA = forms[0]!.querySelector<HTMLInputElement>('[name="f"]')!;
    const inputB = forms[1]!.querySelector<HTMLInputElement>('[name="f"]')!;
    inputA.value = "typed-a";
    inputB.value = "typed-b";
    const { bridge, flush } = deferringAssets();
    // The snapshot picks which field the apply protects, so a predicate leaked
    // from the other apply would protect the wrong form's input. Apply A
    // (snapshot 1) protects its own input a, apply B (snapshot 2) input b.
    const applier = applierOf({
      dispatch: () => undefined,
      mergeContext: () => undefined,
      document,
      assets: () => bridge,
      dirty: {
        ...createDirtyTracker(),
        isDirtySince: (snapshot) => (field) =>
          snapshot === 1 ? field === inputA : field === inputB,
      },
    });
    const mounted: string[] = [];
    const onMount = (event: Event): void => {
      const form = (event.target as Element).closest("form");
      mounted.push(form?.getAttribute("data-next-key") ?? "");
    };
    document.addEventListener("next:mounted", onMount);

    // Apply A ships CSS so its ops defer. It carries key a and a marker on its
    // morph html, so a leaked key would land this marker on form b.
    applier.apply(
      envelope(
        [
          {
            op: "morph",
            target: { form: "u1" },
            html: '<form data-next-action="u1" data-next-key="a" data-from="A"><input name="f" value="server-a-fresh"></form>',
          },
        ],
        { assets: [{ kind: "css", url: "/a.css", load: "link" }] },
      ),
      { snapshot: 1, key: "a" },
    );
    // Apply B runs to completion in the same tick, no CSS to defer behind.
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { form: "u1" },
          html: '<form data-next-action="u1" data-next-key="b" data-from="B"><input name="f" value="server-b-fresh"></form>',
        },
      ]),
      { snapshot: 2, key: "b" },
    );

    // B already ran against its own form, so every mark landed on form b.
    expect(forms[1]!.getAttribute("data-from")).toBe("B");
    expect(inputB.value).toBe("typed-b");
    expect(forms[0]!.hasAttribute("data-from")).toBe(false);
    expect(mounted).toEqual(["b"]);

    // Resume A. With the per-apply state bound, A lands on form a, its own key.
    flush();
    expect(forms[0]!.getAttribute("data-from")).toBe("A");
    expect(forms[1]!.getAttribute("data-from")).toBe("B");
    expect(inputA.value).toBe("typed-a");
    expect(mounted).toEqual(["b", "a"]);

    document.removeEventListener("next:mounted", onMount);
  });
});

describe("Applier boundary target", () => {
  beforeEach(() => {
    document.body.innerHTML = '<div id="b-1" data-next-boundary="b-1">old</div>';
  });

  it("resolves a boundary target by element id", () => {
    const { applier } = makeApplier();
    applier.apply(
      envelope([{ op: "inner", target: { boundary: "b-1" }, html: "new" }]),
    );
    expect(document.getElementById("b-1")!.textContent).toBe("new");
  });

  it("leaves the document alone when the boundary id is absent", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(
      envelope([{ op: "inner", target: { boundary: "b-9" }, html: "new" }]),
    );
    expect(document.getElementById("b-1")!.textContent).toBe("old");
    expect(dispatched.some((d) => d.event === "partial:error")).toBe(false);
  });

  it("names a failed op by the boundary it aimed at", () => {
    const { applier, dispatched } = makeApplier();
    applier.apply(envelope([{ op: "nope", target: { boundary: "b-1" } }]));
    const error = dispatched.find((d) => d.event === "partial:error")!.detail;
    expect(error.target).toBe('boundary "b-1"');
  });
});

describe("Applier morph of a boundary", () => {
  it("replaces the children of a plain wrapper and keeps the wrapper itself", () => {
    document.body.innerHTML =
      '<p id="before"></p><div id="b-1" class="shell" data-next-boundary="b-1" ' +
      'data-next-token="t" data-next-state="loading"><i>loading</i></div>' +
      '<p id="after"></p>';
    const wrapper = document.getElementById("b-1")!;
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { boundary: "b-1" },
          html: '<section class="card">one</section><section>two</section>',
        },
      ]),
    );
    expect(document.getElementById("b-1")).toBe(wrapper);
    expect(wrapper.innerHTML).toBe(
      '<section class="card">one</section><section>two</section>',
    );
    expect(wrapper.getAttribute("class")).toBe("shell");
    expect(wrapper.getAttribute("data-next-token")).toBe("t");
    expect(wrapper.getAttribute("data-next-state")).toBe("loading");
    expect(document.getElementById("before")).not.toBeNull();
    expect(document.getElementById("after")).not.toBeNull();
  });

  it("morphs an adopted root itself into the element the reply carries", () => {
    document.body.innerHTML =
      '<ul><li id="b-1" class="skeleton" data-next-boundary="b-1" data-next-adopted>' +
      '<i>wait</i></li><li id="next"></li></ul>';
    const root = document.getElementById("b-1")!;
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { boundary: "b-1" },
          html: '<li id="b-1" class="row" data-next-adopted><b>done</b></li>',
        },
      ]),
    );
    expect(document.getElementById("b-1")).toBe(root);
    expect(root.outerHTML).toBe(
      '<li id="b-1" class="row" data-next-adopted=""><b>done</b></li>',
    );
    expect(document.getElementById("next")).not.toBeNull();
  });
});

describe("Applier slot and body targets", () => {
  const PAGE =
    '<nav><div id="chrome" data-next-boundary="c" data-next-state="loading"></div>' +
    '</nav><!--s--><main id="m"><p id="old">old</p></main><!--/s-->';

  function slotted(slot?: (target: Target) => Bounds | undefined) {
    const dispatched: Dispatched[] = [];
    const applier = applierOf({
      dispatch: (event, detail) => dispatched.push({ event, detail }),
      mergeContext: () => undefined,
      document,
      ...(slot === undefined ? {} : { slot }),
    });
    return { applier, dispatched };
  }

  function markers(target: Target): Bounds | undefined {
    if (target.body) return [document.body, null, null];
    if (target.slot !== "L1") return undefined;
    const [start, end] = [...document.body.childNodes].filter(
      (node) => node.nodeType === Node.COMMENT_NODE,
    );
    return [document.body, start!, end!];
  }

  beforeEach(() => {
    document.body.innerHTML = PAGE;
  });

  it("morphs between the markers the slot hook resolves and mounts the run", () => {
    const { applier, dispatched } = slotted(markers);
    const main = document.getElementById("m");
    const seen: string[][] = [];
    document.addEventListener(
      "partial:before-apply",
      (event) => {
        const { boundaries } = (event as CustomEvent<BeforeApply>).detail;
        seen.push(boundaries.map((el) => el.id));
      },
      { once: true },
    );
    applier.apply(
      envelope([
        {
          op: "morph",
          target: { slot: "L1" },
          html:
            '<main id="m"><div id="b1" data-next-boundary="k"></div></main>' +
            "<script>window.__slot = 1</script>",
        },
      ]),
    );
    expect(document.getElementById("m")).toBe(main);
    expect(document.getElementById("old")).toBeNull();
    expect(document.querySelector("main script")).toBeNull();
    expect(document.body.innerHTML).toContain("<!--/s-->");
    expect(seen).toEqual([[]]);
    const applied = dispatched.find((d) => d.event === "partial:applied")!;
    expect(applied.detail.nodes).toEqual([main]);
  });

  it("lists only the boundaries inside the slot run", () => {
    document.body.innerHTML = PAGE.replace(
      '<p id="old">old</p>',
      '<div id="in" data-next-boundary="i"></div>',
    );
    const { applier } = slotted(markers);
    const seen: string[][] = [];
    document.addEventListener(
      "partial:before-apply",
      (event) => {
        const { boundaries } = (event as CustomEvent<BeforeApply>).detail;
        seen.push(boundaries.map((el) => el.id));
      },
      { once: true },
    );
    applier.apply(envelope([{ op: "morph", target: { slot: "L1" }, html: "" }]));
    expect(seen).toEqual([["in"]]);
  });

  it("morphs the children of the body for a body target the hook resolves", () => {
    const nav = document.querySelector("nav");
    const morph = { op: "morph", target: { body: true }, html: "<nav></nav><p>b</p>" };
    slotted().applier.apply(envelope([morph]));
    expect(document.body.innerHTML).toBe(PAGE);
    slotted(markers).applier.apply(envelope([morph]));
    expect(document.querySelector("nav")).toBe(nav);
    expect(document.body.innerHTML).toBe("<nav></nav><p>b</p>");
  });

  it("leaves the page alone for a slot nothing resolves", () => {
    for (const { applier } of [slotted(), slotted(markers)]) {
      applier.apply(
        envelope([{ op: "morph", target: { slot: "L9" }, html: "<main>x</main>" }]),
      );
      expect(document.body.innerHTML).toBe(PAGE);
    }
  });

  it("hands the response of the request to before-apply", () => {
    const { applier } = slotted();
    const response = new Response("");
    const seen: unknown[] = [];
    document.addEventListener(
      "partial:before-apply",
      (event) => seen.push((event as CustomEvent<BeforeApply>).detail.response),
      { once: true },
    );
    applier.apply(envelope([]), { response });
    expect(seen).toEqual([response]);
  });
});

describe("Applier keeps data scripts", () => {
  it("strips every script but an inert data block", () => {
    document.body.innerHTML = '<div data-next-zone="z"></div>';
    const { applier } = makeApplier();
    applier.apply(
      envelope([
        {
          op: "inner",
          target: { zone: "z" },
          html:
            '<script id="a">1</script><script id="b" type="module">2</script>' +
            '<script id="c" type=" text/JavaScript ">3</script>' +
            '<script id="d" type="application/json">{}</script>' +
            '<script id="e" type="application/ld+json">{}</script>' +
            '<script id="f" type="speculationrules">{}</script>' +
            '<script id="g" type="importmap">{}</script>' +
            '<script id="h" type="">4</script>' +
            '<script id="i" type="text/x-template"><p></p></script>' +
            '<script id="j" type="application/vnd.app+JSON">{}</script>' +
            '<script id="k" type="text/vbscript">5</script>',
        },
      ]),
    );
    const kept = [...document.querySelectorAll("script")].map((el) => el.id);
    expect(kept).toEqual(["d", "e", "i", "j"]);
  });
});
