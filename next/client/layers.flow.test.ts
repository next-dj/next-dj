import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createPartial } from "./partial";
import type { PartialAdapters, PartialSurface } from "./partial";
import type { DialogAdapter } from "./layers";
import { createDefer } from "./defer";
import { createReload } from "./reload";
import {
  chunkModules,
  closePage,
  fillingSession,
  livePage,
  manualPollClock,
  memoryHistory,
  playedTransport,
  resolved,
  submit,
  zoneHtml,
  zoneOp,
} from "./test-doubles";
import type { HeldRequest, LivePage, PlayedPipe } from "./test-doubles";
import { jumpTo, traverse } from "./testing/session";

interface Dispatched {
  event: string;
  detail: Record<string, unknown>;
}
interface Call {
  url: string;
  init: RequestInit;
}

const ENVELOPE_TYPE = "application/vnd.next.patches+json";

// A mock dialog adapter that records its dismiss callback per dialog, so a test
// fires Esc, backdrop, or a dialog-form close without jsdom's missing showModal. Like
// the native one it drops its open mark before the focused field gets change and blur.
function mockDialog() {
  const dismissers: ((reason: string) => void)[] = [];
  const adapter: DialogAdapter = {
    open(dialog, onDismiss) {
      dismissers.push(onDismiss);
      dialog.setAttribute("open", "");
      return () => {
        const focused = document.activeElement;
        dialog.removeAttribute("open");
        if (!(focused instanceof HTMLInputElement) || !dialog.contains(focused)) return;
        focused.dispatchEvent(new Event("change", { bubbles: true }));
        focused.blur();
      };
    },
  };
  return { adapter, dismissers };
}

function envelopeResponse(
  body: string,
  init: { status?: number; type?: string; url?: string; redirected?: boolean } = {},
): Response {
  const headers = new Headers({ "content-type": init.type ?? ENVELOPE_TYPE });
  const response = new Response(body, { status: init.status ?? 200, headers });
  Object.defineProperty(response, "url", { value: init.url ?? "/" });
  Object.defineProperty(response, "redirected", { value: init.redirected ?? false });
  return response;
}

function envelope(ops: unknown[]): Record<string, unknown> {
  return { version: "v1", ops, assets: [], form: null };
}

function zoneMorphBody(zone: string, html: string): string {
  return JSON.stringify(envelope([{ op: "morph", target: { zone }, html }]));
}

function zoneMorph(zone: string, html: string): Record<string, unknown> {
  return envelope([{ op: "morph", target: { zone }, html }]);
}

// Drain the microtask queue so the re-GET fetch chain the accept kicks off has
// run through classification and the applier by the time the DOM is asserted.
function flush(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

describe("layer flow through the partial surface", () => {
  let partial: PartialSurface;
  let dispatched: Dispatched[];
  let calls: Call[];
  let loads: string[];
  let dismissers: ((reason: string) => void)[];
  let respond: (call: Call) => Response | Promise<Response>;
  let session: ReturnType<typeof fillingSession>;
  let configure: () => void;
  // Called as a document is about to load.
  let navigating: () => void;

  beforeEach(() => {
    navigating = () => undefined;
    session = fillingSession();
    document.body.innerHTML = "";
    loads = [];
    dispatched = [];
    calls = [];
    const made = mockDialog();
    dismissers = made.dismissers;
    respond = () => envelopeResponse(zoneMorphBody("none", "<div></div>"));
    const adapters: PartialAdapters = {
      document,
      dialog: made.adapter,
      navigate(href) {
        navigating();
        loads.push(href);
      },
      reload: () => void loads.push("reload"),
      session,
      fetch: async (url, init) => {
        const call = { url, init };
        calls.push(call);
        return respond(call);
      },
    };
    partial = createPartial(
      {
        ...chunkModules,
        context: () => ({ $version: "v1" }),
        dispatch: (event, detail) => dispatched.push({ event, detail }),
        mergeContext: () => undefined,
      },
      adapters,
    ).partial;
    configure = () => partial._configure(adapters);
  });

  afterEach(() => {
    partial._reset();
    window.history.replaceState(null, "", "/");
  });

  function headerOf(call: Call, name: string): string | null {
    return new Headers(call.init.headers).get(name);
  }

  it("opens a dialog with the zone container before the request and lands the first morph in it", async () => {
    respond = () =>
      envelopeResponse(
        zoneMorphBody(
          "access-wizard",
          '<div data-next-zone="access-wizard">step</div>',
        ),
      );
    await partial.layers.open(null, "/request/identity/", "access-wizard");
    const container = document.querySelector(
      'dialog [data-next-zone="access-wizard"]',
    )!;
    expect(container).not.toBeNull();
    expect(container.textContent).toBe("step");
    expect(calls[0]!.url).toBe(`${location.origin}/request/identity/`);
    expect(headerOf(calls[0]!, "X-Next-Zone")).toBe("access-wizard");
  });

  it("resolves a same-named zone in the top layer before the one beneath it", async () => {
    document.body.innerHTML = '<div data-next-zone="dup" id="page">page</div>';
    respond = () =>
      envelopeResponse(zoneMorphBody("dup", '<div data-next-zone="dup">layer</div>'));
    await partial.layers.open(null, "/w/", "dup");
    // The applier resolves zone targets top layer down, so this morph addresses
    // the layer's container, never the same-named page zone underneath it.
    partial.apply(zoneMorph("dup", '<div data-next-zone="dup">patched</div>'));
    expect(document.querySelector('dialog [data-next-zone="dup"]')!.textContent).toBe(
      "patched",
    );
    expect(document.querySelector("#page")!.textContent).toBe("page");
  });

  it("resolves a zone in the upper of two stacked layers before the lower", async () => {
    respond = (call) =>
      envelopeResponse(
        zoneMorphBody(
          headerOf(call, "X-Next-Zone") ?? "dup",
          '<div data-next-zone="dup">layer</div>',
        ),
      );
    await partial.layers.open(null, "/lower/", "dup");
    await partial.layers.open(null, "/upper/", "dup");
    expect(partial.layers.size()).toBe(2);
    partial.apply(zoneMorph("dup", '<div data-next-zone="dup">top</div>'));
    const dialogs = document.querySelectorAll('dialog [data-next-zone="dup"]');
    // The last-opened (upper) layer's container is the second dialog, and the
    // top-down resolve addresses it, leaving the lower layer untouched.
    expect(dialogs[0]!.textContent).toBe("layer");
    expect(dialogs[1]!.textContent).toBe("top");
  });

  it("a server-initiated layer.open verb opens a layer through the stack", async () => {
    respond = () =>
      envelopeResponse(
        zoneMorphBody("settings", '<div data-next-zone="settings">x</div>'),
      );
    partial.apply(
      envelope([{ op: "layer.open", href: "/settings/", zone: "settings" }]),
    );
    await flush();
    expect(partial.layers.size()).toBe(1);
    expect(document.querySelector('dialog [data-next-zone="settings"]')).not.toBeNull();
  });

  it("on accept fires layer-accepted and re-GETs the host zone named by the opener", async () => {
    const opener = document.createElement("a");
    opener.setAttribute("href", "/request/identity/");
    opener.setAttribute("data-next-accepted", "request-list");
    document.body.append(opener);
    document.body.append(
      Object.assign(document.createElement("div"), {
        innerHTML: '<div data-next-zone="request-list">stale</div>',
      }),
    );
    respond = (call) =>
      headerOf(call, "X-Next-Zone") === "request-list"
        ? envelopeResponse(
            zoneMorphBody(
              "request-list",
              '<div data-next-zone="request-list">fresh</div>',
            ),
          )
        : envelopeResponse(zoneMorphBody("access-wizard", "<div>wizard</div>"));
    await partial.layers.open(opener, "/request/identity/", "access-wizard");
    calls.length = 0;
    partial.apply(
      envelope([
        { op: "layer.close", result: { id: 42 } },
        { op: "toast", text: "Request created", variant: "success" },
      ]),
    );
    await flush();
    const accepted = dispatched.find((d) => d.event === "partial:layer-accepted");
    expect(accepted?.detail.result).toEqual({ id: 42 });
    expect(calls.some((c) => headerOf(c, "X-Next-Zone") === "request-list")).toBe(true);
    expect(partial.layers.size()).toBe(0);
    expect(
      document.querySelector(':not(dialog) > [data-next-zone="request-list"]')!
        .textContent,
    ).toBe("fresh");
  });

  describe("a close mark on a zone of an open layer", () => {
    const done =
      '<div data-next-zone="export" data-next-close="1"><ul id="rows"></ul></div>';
    const plain = '<div data-next-zone="export"><ul id="rows"></ul></div>';
    const unreadable =
      '<div data-next-zone="export" data-next-close="{oops"><ul id="rows"></ul></div>';

    async function openExport(html: string): Promise<void> {
      window.history.replaceState(null, "", "/feed/");
      respond = () => envelopeResponse(zoneMorphBody("export", html));
      await partial.layers.open(null, "/export/7/", "export");
    }

    function closes(): string[] {
      return dispatched
        .filter((d) => /^partial:layer-(accepted|dismissed)$/.test(d.event))
        .map((d) => `${d.event} ${String(d.detail.result ?? d.detail.reason)}`);
    }

    it("leaves a layer whose body arrives marked open on its own URL", async () => {
      await openExport(done);
      expect(partial.layers.size()).toBe(1);
      expect(location.pathname).toBe("/export/7/");
      expect(closes()).toEqual([]);
    });

    it("closes nothing on a tick that keeps the mark", async () => {
      await openExport(done);
      partial.apply(zoneMorph("export", done));
      expect(partial.layers.size()).toBe(1);
      expect(closes()).toEqual([]);
    });

    it.each([
      ["a morph that adds it", { op: "morph", target: { zone: "export" }, html: done }],
      [
        "a replace that inserts a marked node",
        {
          op: "replace",
          target: { css: "#rows" },
          html: '<ul data-next-close="1"></ul>',
        },
      ],
      [
        "an append that inserts a marked row",
        {
          op: "append",
          target: { css: "#rows" },
          html: '<li data-next-close="1"></li>',
        },
      ],
    ])("accepts the layer on %s and restores the host URL", async (_name, op) => {
      await openExport(plain);
      partial.apply(envelope([op]));
      expect(closes()).toEqual(["partial:layer-accepted 1"]);
      expect(partial.layers.size()).toBe(0);
      expect(location.pathname).toBe("/feed/");
    });

    it.each([
      ["a mark the body brought, removed, then added back", done, [plain]],
      ["an unreadable mark, removed, then a readable one", plain, [unreadable, plain]],
    ])("accepts the layer on %s", async (_name, body, ticks) => {
      await openExport(body);
      for (const html of ticks) partial.apply(zoneMorph("export", html));
      expect(partial.layers.size()).toBe(1);
      partial.apply(zoneMorph("export", done));
      expect(closes()).toEqual(["partial:layer-accepted 1"]);
      expect(partial.layers.size()).toBe(0);
    });
  });

  it("a meta op after layer.close in one envelope keeps its title", async () => {
    document.title = "Feed";
    respond = () =>
      envelopeResponse(zoneMorphBody("z", '<div data-next-zone="z">step</div>'));
    await partial.layers.open(null, "/w/", "z");
    partial.apply(envelope([{ op: "meta", title: "Wizard" }]));
    expect(document.title).toBe("Wizard");
    partial.apply(
      envelope([
        { op: "layer.close", result: 1 },
        { op: "meta", title: "Saved" },
      ]),
    );
    expect(partial.layers.size()).toBe(0);
    expect(document.title).toBe("Saved");
  });

  it("the title a base-page mutation answers waits under a layer opened meanwhile", async () => {
    window.history.replaceState(null, "", "/feed/");
    document.title = "Feed";
    document.body.innerHTML =
      '<form action="/_next/form/u/" data-next-action="u"></form>';
    let release!: (r: Response) => void;
    respond = () => new Promise<Response>((r) => (release = r));
    document
      .querySelector("form")!
      .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    const saved = release;
    respond = () =>
      envelopeResponse(
        JSON.stringify(
          envelope([
            { op: "morph", target: { zone: "photo" }, html: "<div>p</div>" },
            { op: "meta", title: "Photo" },
          ]),
        ),
      );
    await partial.layers.open(null, "/photos/1/", "photo");
    expect(document.title).toBe("Photo");
    saved(envelopeResponse(JSON.stringify(envelope([{ op: "meta", title: "Saved" }]))));
    await flush();
    expect(document.title).toBe("Photo");
    partial.layers.close({ result: undefined });
    expect(document.title).toBe("Saved");
    window.history.replaceState(null, "", "/");
  });

  it("a validation-error envelope morphs the master zone and leaves the layer open", async () => {
    respond = () =>
      envelopeResponse(
        zoneMorphBody(
          "access-wizard",
          '<div data-next-zone="access-wizard">step</div>',
        ),
      );
    await partial.layers.open(null, "/request/identity/", "access-wizard");
    partial.apply(
      zoneMorph(
        "access-wizard",
        '<div data-next-zone="access-wizard"><p class="errorlist">bad</p></div>',
      ),
    );
    // No op addressed the layer, so the modal survives by construction.
    expect(partial.layers.size()).toBe(1);
    const container = document.querySelector(
      'dialog [data-next-zone="access-wizard"]',
    )!;
    expect(container.querySelector(".errorlist")).not.toBeNull();
    expect(dispatched.some((d) => d.event === "partial:layer-dismissed")).toBe(false);
    expect(dispatched.some((d) => d.event === "partial:layer-accepted")).toBe(false);
  });

  it("a double submit inside the layer composition yields a single fetch", async () => {
    let release!: (r: Response) => void;
    respond = () => new Promise<Response>((r) => (release = r));
    const first = partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    const second = partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    release(envelopeResponse(zoneMorphBody("access-wizard", "<div>step</div>")));
    await Promise.all([first, second]);
    expect(calls).toHaveLength(1);
  });

  it("an expired session mid-wizard navigates fully instead of applying a layer patch", async () => {
    const navigated: string[] = [];
    partial._configure({
      document,
      dialog: mockDialog().adapter,
      navigate: (url) => navigated.push(url),
      fetch: async () =>
        envelopeResponse("<html>login</html>", {
          type: "text/html",
          url: "/login/",
          redirected: true,
        }),
    });
    await partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(navigated).toEqual(["/login/"]);
    expect(partial.layers.size()).toBe(0);
  });

  it("a toast op renders its text as textContent, never parsed as markup", () => {
    partial.apply(
      envelope([{ op: "toast", text: "<script>alert(1)</script>", variant: "error" }]),
    );
    const item = document.querySelector("[data-next-toasts] [data-next-toast]")!;
    expect(item.querySelector("script")).toBeNull();
    expect(item.textContent).toBe("<script>alert(1)</script>");
  });

  it("a toast op lands in the page tray and runs the mount pass over its item once", () => {
    document.body.innerHTML =
      '<div data-next-zone="chrome"><div data-next-toasts id="tray"></div></div>';
    partial.ready();
    const enhanced: Element[] = [];
    partial.onMount("[data-next-toast]", (el) => enhanced.push(el));
    const mounted: EventTarget[] = [];
    const onMounted = (event: Event): void => void mounted.push(event.target!);
    let detail: unknown;
    const onToast = (event: Event): void =>
      void (detail = (event as CustomEvent).detail);
    document.addEventListener("next:mounted", onMounted);
    document.addEventListener("next:toast", onToast);
    partial.apply(envelope([{ op: "toast", text: "Saved", variant: "success" }]));
    document.removeEventListener("next:mounted", onMounted);
    document.removeEventListener("next:toast", onToast);
    const item = document.querySelector("#tray > [data-next-toast]")!;
    expect(document.querySelectorAll("[data-next-toasts]")).toHaveLength(1);
    expect(enhanced).toEqual([item]);
    expect(mounted).toEqual([item]);
    expect(detail).toEqual({ text: "Saved", variant: "success", element: item });
  });

  it("a zone morph that drops a toast from the page tray fires next:removed on it", () => {
    const chrome =
      '<div data-next-zone="chrome"><div data-next-toasts id="tray"></div></div>';
    document.body.innerHTML = chrome;
    partial.apply(envelope([{ op: "toast", text: "Saved" }]));
    const item = document.querySelector("#tray > [data-next-toast]")!;
    const removed: EventTarget[] = [];
    const onRemoved = (event: Event): void => void removed.push(event.target!);
    document.addEventListener("next:removed", onRemoved);
    partial.apply(zoneMorph("chrome", chrome));
    document.removeEventListener("next:removed", onRemoved);
    expect(removed).toEqual([item]);
    expect(item.isConnected).toBe(false);
  });

  it("marks the initiator and target busy for the open request and releases the pair", async () => {
    const opener = document.createElement("a");
    document.body.append(opener);
    let release!: (r: Response) => void;
    respond = () => new Promise<Response>((r) => (release = r));
    const opening = partial.layers.open(opener, "/w/", "z");
    const container = document.querySelector('dialog [data-next-zone="z"]')!;
    expect(opener.getAttribute("aria-busy")).toBe("true");
    expect(container.hasAttribute("data-next-busy")).toBe(true);
    release(envelopeResponse(zoneMorphBody("z", '<div data-next-zone="z">done</div>')));
    await opening;
    expect(opener.hasAttribute("aria-busy")).toBe(false);
    expect(container.hasAttribute("data-next-busy")).toBe(false);
  });

  it("a refused layer body reports the status and leaves no busy mark behind", async () => {
    const opener = document.createElement("a");
    document.body.append(opener);
    respond = () =>
      envelopeResponse("<html>403</html>", { status: 403, type: "text/html" });
    const opening = partial.layers.open(opener, "/w/", "z");
    const container = document.querySelector('dialog [data-next-zone="z"]')!;
    expect(container.hasAttribute("data-next-busy")).toBe(true);
    await opening;
    expect(container.textContent).toBe("");
    expect(opener.hasAttribute("aria-busy")).toBe(false);
    expect(container.hasAttribute("data-next-busy")).toBe(false);
    const error = dispatched.find((d) => d.event === "partial:error");
    expect(error!.detail).toEqual({
      kind: "http",
      status: 403,
      body: "<html>403</html>",
      zones: ["z"],
    });
  });

  describe("a refused layer body", () => {
    const refuse = (status: number): void => {
      window.history.replaceState(null, "", "/feed/");
      respond = () =>
        envelopeResponse("no", { status, type: "text/html", url: "/photo/7/" });
    };
    const link = (): HTMLElement => {
      const opener = document.createElement("a");
      document.body.append(opener);
      return opener;
    };
    const dismissals = (): unknown[] =>
      dispatched
        .filter((d) => d.event === "partial:layer-dismissed")
        .map((d) => d.detail);

    it.each<[string, number, () => HTMLElement | null]>([
      ["a 403 to the server", 403, () => null],
      ["a 404 to the server", 404, () => null],
      ["a 429 to the server", 429, () => null],
      ["a 429 to the visitor", 429, link],
    ])("closes the layer alone after %s", async (_name, status, opener) => {
      refuse(status);
      await partial.layers.open(opener(), "/photo/7/", "photo");
      expect(partial.layers.size()).toBe(0);
      expect(document.querySelector("dialog")).toBeNull();
      expect(dismissals()).toEqual([{ reason: "refused" }]);
      expect(location.pathname).toBe("/feed/");
      expect(loads).toEqual([]);
      const errors = dispatched.filter((d) => d.event === "partial:error");
      expect(errors.map((d) => d.detail.status)).toEqual([status]);
    });

    it("loads its page for the visitor over the host, the layer closed first", async () => {
      refuse(403);
      const bars: string[] = [];
      navigating = () => void bars.push(location.pathname);
      await partial.layers.open(link(), "/photo/7/", "photo");
      expect(loads).toEqual(["/photo/7/"]);
      expect(bars).toEqual(["/feed/"]);
      expect(partial.layers.size()).toBe(0);
      expect(dismissals()).toEqual([{ reason: "refused" }]);
    });

    it("closes where the store of the loop guard filled up", async () => {
      session.fill();
      refuse(403);
      await partial.layers.open(link(), "/photo/7/", "photo");
      expect(loads).toEqual([]);
      expect(partial.layers.size()).toBe(0);
      expect(dismissals()).toEqual([{ reason: "refused" }]);
    });

    // A page of another release stands at the address of the layer, so that one stays.
    it.each<[string, number, () => Response]>([
      [
        "a refusal",
        0,
        () => envelopeResponse("no", { status: 403, type: "text/html" }),
      ],
      ["a 409", 1, () => envelopeResponse("", { status: 409, type: "text/html" })],
      ["a login page", 0, () => envelopeResponse("in", { type: "text/html" })],
      [
        "an envelope of another release",
        1,
        () => envelopeResponse(JSON.stringify({ ...envelope([]), version: "v2" })),
      ],
    ])("closes after %s on the page that load led to", async (_name, left, reply) => {
      window.history.replaceState(null, "", "/feed/");
      respond = reply;
      partial.ready();
      await partial.layers.open(link(), "/photo/7/", "photo");
      expect(loads).toHaveLength(1);
      expect(partial.layers.size()).toBe(left);
      // The next page over the same session, whose loop guard keeps it.
      partial.layers.close({ dismiss: true });
      dispatched.length = 0;
      configure();
      partial.ready();
      window.history.replaceState(null, "", "/feed/");
      await partial.layers.open(link(), "/photo/7/", "photo");
      expect(loads).toHaveLength(1);
      expect(partial.layers.size()).toBe(0);
      expect(dismissals()).toEqual([{ reason: "refused" }]);
      expect(location.pathname).toBe("/feed/");
    });

    it.each<[string, () => Response]>([
      [
        "a refusal with an envelope, which it shows",
        () =>
          envelopeResponse(zoneMorphBody("photo", "<div>no access</div>"), {
            status: 403,
          }),
      ],
      ["a server error", () => envelopeResponse("boom", { status: 500 })],
    ])("stays open after %s", async (_name, reply) => {
      respond = reply;
      await partial.layers.open(null, "/photo/7/", "photo");
      expect(partial.layers.size()).toBe(1);
      expect(dismissals()).toEqual([]);
    });
  });

  it("a browser dismiss gesture rejects the matching layer with its reason", async () => {
    respond = () =>
      envelopeResponse(zoneMorphBody("z", '<div data-next-zone="z">step</div>'));
    await partial.layers.open(null, "/w/", "z");
    dismissers[dismissers.length - 1]!("escape");
    const dismissed = dispatched.find((d) => d.event === "partial:layer-dismissed");
    expect(dismissed?.detail.reason).toBe("escape");
    expect(partial.layers.size()).toBe(0);
  });

  it("opens a layer from a delegated click and keeps a plain link a navigation", () => {
    const plain = document.createElement("a");
    plain.setAttribute("href", "/page/");
    document.body.append(plain);
    const opener = document.createElement("a");
    opener.setAttribute("href", "/request/identity/");
    opener.setAttribute("data-next-layer", "access-wizard");
    document.body.append(opener);
    const click = () => new MouseEvent("click", { bubbles: true, cancelable: true });
    const plainEvent = click();
    plain.dispatchEvent(plainEvent);
    expect(plainEvent.defaultPrevented).toBe(false);
    expect(partial.layers.size()).toBe(0);
    const layerEvent = click();
    opener.dispatchEvent(layerEvent);
    expect(layerEvent.defaultPrevented).toBe(true);
    expect(partial.layers.size()).toBe(1);
  });

  it("a filter inside a layer moves the layer's URL and a close restores the host", async () => {
    window.history.replaceState(null, "", "/feed/?page=2");
    respond = () =>
      envelopeResponse(
        zoneMorphBody(
          "photo",
          '<div data-next-zone="photo"><form action="/photos/" data-next-target="grid">' +
            '<input name="q" value="cat" data-next-trigger="input"></form>' +
            '<div data-next-zone="grid">all</div></div>',
        ),
      );
    await partial.layers.open(null, "/photos/", "photo");
    respond = () =>
      envelopeResponse(zoneMorphBody("grid", '<div data-next-zone="grid">cats</div>'));
    document
      .querySelector("dialog input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    await flush();
    expect(location.pathname + location.search).toBe("/photos/?q=cat");
    expect(document.querySelector('dialog [data-next-zone="grid"]')!.textContent).toBe(
      "cats",
    );
    partial.layers.close({ result: undefined });
    expect(location.pathname + location.search).toBe("/feed/?page=2");
    window.history.replaceState(null, "", "/");
  });

  function photoBody(extra = ""): string {
    return JSON.stringify(
      envelope([
        {
          op: "morph",
          target: { zone: "photo-modal" },
          html: `<div data-next-zone="photo-modal">photo${extra}</div>`,
        },
      ]),
    );
  }

  function photoLink(attrs: Record<string, string>): HTMLAnchorElement {
    const link = document.createElement("a");
    link.setAttribute("href", "/photo/7/");
    for (const [name, value] of Object.entries(attrs)) link.setAttribute(name, value);
    document.body.append(link);
    return link;
  }

  function click(el: Element): MouseEvent {
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    el.dispatchEvent(event);
    return event;
  }

  it("a zone link click GETs its own href with the zone and host origin and pushes it", async () => {
    window.history.replaceState(null, "", "/feed/");
    respond = () => envelopeResponse(photoBody());
    const event = click(photoLink({ "data-next-layer": "photo-modal" }));
    await flush();
    expect(event.defaultPrevented).toBe(true);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.url).toBe(`${location.origin}/photo/7/`);
    expect(calls[0]!.init.method).toBe("GET");
    expect(headerOf(calls[0]!, "X-Next-Zone")).toBe("photo-modal");
    expect(headerOf(calls[0]!, "X-Next-Origin")).toBe("/feed/");
    expect(location.pathname).toBe("/photo/7/");
    expect(
      document.querySelector('dialog [data-next-zone="photo-modal"]'),
    ).not.toBeNull();
  });

  it("a plain link to the same URL is neither prevented nor fetched", async () => {
    const event = click(photoLink({}));
    await flush();
    expect(event.defaultPrevented).toBe(false);
    expect(calls).toHaveLength(0);
    expect(partial.layers.size()).toBe(0);
  });

  it("a server layer.open op GETs its href with the zone and host origin and pushes it", async () => {
    window.history.replaceState(null, "", "/feed/");
    respond = () => envelopeResponse(photoBody());
    partial.apply(
      envelope([{ op: "layer.open", href: "/photo/7/", zone: "photo-modal" }]),
    );
    await flush();
    expect(calls).toHaveLength(1);
    expect(calls[0]!.url).toBe(`${location.origin}/photo/7/`);
    expect(headerOf(calls[0]!, "X-Next-Zone")).toBe("photo-modal");
    expect(headerOf(calls[0]!, "X-Next-Origin")).toBe("/feed/");
    expect(location.pathname).toBe("/photo/7/");
    expect(partial.layers.size()).toBe(1);
  });

  function navigations(): Record<string, unknown>[] {
    return dispatched.filter((d) => d.event === "next:navigated").map((d) => d.detail);
  }

  it.each([
    ["ssh/", "/a/1/ssh/"],
    ["../b/?q=1#c", "/a/b/?q=1"],
  ])(
    "a server layer.open op with the relative href %j GETs %j once",
    async (href, path) => {
      window.history.replaceState(null, "", "/a/1/");
      respond = () => envelopeResponse(photoBody());
      partial.apply(envelope([{ op: "layer.open", href, zone: "photo-modal" }]));
      await flush();
      expect(calls.map((call) => call.url)).toEqual([`${location.origin}${path}`]);
      expect(headerOf(calls[0]!, "X-Next-Origin")).toBe("/a/1/");
      expect(location.pathname + location.search).toBe(path);
      expect(partial.layers.size()).toBe(1);
      await traverse(-1);
      expect(partial.layers.size()).toBe(0);
      expect(loads).toEqual([]);
    },
  );

  it.each([
    ["ssh/", "/a/1/ssh/"],
    ["../b/?q=1#c", "/a/b/?q=1"],
  ])(
    "a click on the relative layer link %j commits %j and Back closes it",
    async (href, path) => {
      window.history.replaceState(null, "", "/a/1/");
      respond = () => envelopeResponse(photoBody());
      const link = photoLink({ "data-next-layer": "photo-modal", href });
      expect(click(link).defaultPrevented).toBe(true);
      await flush();
      expect(calls.map((call) => call.url)).toEqual([`${location.origin}${path}`]);
      expect(location.pathname + location.search).toBe(path);
      expect(navigations()).toEqual([
        expect.objectContaining({ path, action: "push" }),
      ]);
      await traverse(-1);
      expect(partial.layers.size()).toBe(0);
      expect(loads).toEqual([]);
      expect(location.pathname).toBe("/a/1/");
    },
  );

  describe("Back through the steps of a layer", () => {
    const shown = (): string | null | undefined =>
      document.querySelector("dialog [data-next-zone=w]")?.textContent;
    const stepBody = (html: string): Response =>
      envelopeResponse(zoneMorphBody("w", `<div data-next-zone="w">${html}</div>`));
    const typed = (): HTMLInputElement =>
      document.querySelector<HTMLInputElement>("dialog input")!;

    beforeEach(async () => {
      window.history.pushState(null, "", "/feed/");
      respond = ({ url }) => stepBody(`<input name="v">${new URL(url).pathname}`);
      await partial.layers.open(null, "/w/1/", "w");
      partial.apply(
        envelope([
          { op: "url", href: "/w/2/", action: "push" },
          {
            op: "morph",
            target: { zone: "w" },
            html: '<div data-next-zone="w"><input name="v">/w/2/</div>',
          },
        ]),
      );
      typed().value = "typed in the second";
      calls.length = 0;
      dispatched.length = 0;
    });

    it("fetches each one for its zone over the host", async () => {
      await traverse(-1);
      await flush();
      expect(calls.map((call) => call.url)).toEqual([`${location.origin}/w/1/`]);
      expect(headerOf(calls[0]!, "X-Next-Zone")).toBe("w");
      expect(headerOf(calls[0]!, "X-Next-Origin")).toBe("/feed/");
      expect(shown()).toBe("/w/1/");
      expect(typed().value).toBe("");
      expect(location.pathname).toBe("/w/1/");
      expect(navigations()).toEqual([
        expect.objectContaining({ path: "/w/1/", action: "pop" }),
      ]);
      await traverse(1);
      await flush();
      expect(shown()).toBe("/w/2/");
      expect(location.pathname).toBe("/w/2/");
      await traverse(-2);
      expect(partial.layers.size()).toBe(0);
      expect(location.pathname).toBe("/feed/");
      expect(loads).toEqual([]);
    });

    it("closes the layer over the host where the server refuses one", async () => {
      respond = ({ url }) =>
        envelopeResponse("no", { status: 403, type: "text/html", url });
      await traverse(-1);
      await flush();
      expect(partial.layers.size()).toBe(0);
      expect(location.pathname).toBe("/feed/");
      expect(loads).toEqual([]);
    });
  });

  describe("requests made from inside an open layer", () => {
    async function openPhoto(extra: string): Promise<void> {
      window.history.replaceState(null, "", "/feed/");
      respond = () => envelopeResponse(photoBody(extra));
      await partial.layers.open(null, "/photo/7/", "photo-modal");
      calls.length = 0;
      respond = () => envelopeResponse(zoneMorphBody("none", "<div></div>"));
    }

    it("a refresh op GETs the layer URL with its zone and the host as its origin", async () => {
      await openPhoto('<div data-next-zone="comments">c</div>');
      partial.apply(envelope([{ op: "refresh", zone: "comments" }]));
      await flush();
      expect(calls).toHaveLength(1);
      expect(calls[0]!.url).toBe(`${location.origin}/photo/7/`);
      expect(headerOf(calls[0]!, "X-Next-Zone")).toBe("comments");
      expect(headerOf(calls[0]!, "X-Next-Origin")).toBe("/feed/");
    });

    it("a poll tick of a zone in the layer GETs the layer URL with the host as its origin", async () => {
      const clock = manualPollClock();
      partial._configure({
        document,
        clock,
        dialog: mockDialog().adapter,
        navigate: () => undefined,
        fetch: async (url, init) => {
          const call = { url, init };
          calls.push(call);
          return respond(call);
        },
      });
      await openPhoto('<div data-next-zone="comments" data-next-poll="5000"></div>');
      clock.tick();
      await flush();
      expect(calls).toHaveLength(1);
      expect(calls[0]!.url).toBe(`${location.origin}/photo/7/`);
      expect(headerOf(calls[0]!, "X-Next-Zone")).toBe("comments");
      expect(headerOf(calls[0]!, "X-Next-Origin")).toBe("/feed/");
    });

    it("a pagination link in the layer GETs its own href with the zone and merge intent", async () => {
      await openPhoto(
        '<div data-next-zone="comments"><a href="/photo/7/?page=2" ' +
          'data-next-merge="append" data-next-target="comments">more</a></div>',
      );
      click(document.querySelector("dialog a")!);
      await flush();
      expect(calls).toHaveLength(1);
      expect(calls[0]!.url).toBe(`${location.origin}/photo/7/?page=2`);
      expect(headerOf(calls[0]!, "X-Next-Zone")).toBe("comments");
      expect(headerOf(calls[0]!, "X-Next-Merge")).toBe("append");
      expect(headerOf(calls[0]!, "X-Next-Origin")).toBe("/feed/");
    });

    it("an action submitted from the layer stamps its host origin and layer page", async () => {
      document.body.insertAdjacentHTML("afterbegin", '<p id="base">base</p>');
      await openPhoto('<button id="like">like</button>');
      const submit = (from: Element) =>
        partial.submit({ action: "/_next/form/like/", data: { n: 1 }, from });
      const fields = (call: Call) => Object.fromEntries(call.init.body as FormData);
      await expect(submit(document.querySelector("#like")!)).resolves.toMatchObject({
        status: "ok",
      });
      expect(headerOf(calls[0]!, "X-Next-Origin")).toBe("/feed/");
      expect(fields(calls[0]!)).toEqual({ n: "1", _next_form_origin: "/photo/7/" });
      await submit(document.querySelector("#base")!);
      expect(headerOf(calls[1]!, "X-Next-Origin")).toBeNull();
      expect(fields(calls[1]!)).toEqual({ n: "1", _next_form_origin: "/feed/" });
    });
  });

  describe("a page and a layer over it with the same form", () => {
    const FILTER =
      '<form action="/feed/" data-next-target="rows">' +
      '<input name="q" value="x" data-next-trigger="input"></form>' +
      '<div data-next-zone="rows"></div>';

    const form = (id: string, body: string, attrs = ""): string =>
      `<form id="${id}" data-next-action="u" action="/_next/form/u/" ${attrs}>` +
      `${body}</form>`;
    const field = (value: string): string => `<input name="t" value="${value}">`;
    const from = (address: string): string =>
      `<input type="hidden" name="_next_form_origin" value="${address}">`;
    const byId = (id: string): HTMLElement => document.getElementById(id)!;
    const origins = (): (string | null)[] =>
      [...document.querySelectorAll<HTMLInputElement>("[name=_next_form_origin]")].map(
        (el) => el.value,
      );
    const typed = (): string | undefined =>
      document.querySelector<HTMLInputElement>("body > :not(dialog) [name=t]")?.value;
    const submit = (id: string): boolean =>
      byId(id).dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));

    async function open(href: string, html: string): Promise<void> {
      respond = () =>
        envelopeResponse(
          JSON.stringify(envelope([{ op: "inner", target: { zone: "record" }, html }])),
        );
      await partial.layers.open(null, href, "record");
      calls.length = 0;
      respond = () => envelopeResponse(JSON.stringify(envelope([])));
    }

    // Hold the next answer, so the page changes between a request and its reply.
    function hold(): (ops: unknown[], meta?: unknown) => Promise<void> {
      let release!: (r: Response) => void;
      respond = () => new Promise<Response>((r) => (release = r));
      return (ops, meta = null) => {
        release(envelopeResponse(JSON.stringify({ ...envelope(ops), form: meta })));
        return flush();
      };
    }

    describe("gives each form the address of its own page", () => {
      beforeEach(() => {
        window.history.replaceState(null, "", "/feed/");
        document.body.innerHTML = form("page", from("/feed/"));
      });

      it.each(["/feed/?item=1", "/feed/", "/item/1/"])(
        "while a layer opens on %s and Back closes it",
        async (href) => {
          await open(href, form("layer", from(href)));
          expect(origins()).toEqual(["/feed/", href]);
          await traverse(-1);
          expect(partial.layers.size()).toBe(0);
          expect(origins()).toEqual(["/feed/"]);
        },
      );

      it.each(["/feed/?item=1", "/feed/"])(
        "while the filter of a layer on %s moves the address bar",
        async (href) => {
          await open(href, FILTER + form("layer", from(href)));
          document
            .querySelector("dialog [name=q]")!
            .dispatchEvent(new Event("input", { bubbles: true }));
          await flush();
          expect(location.pathname + location.search).toBe("/feed/?q=x");
          expect(origins()).toEqual(["/feed/", "/feed/?q=x"]);
          partial.layers.close({ dismiss: true });
          expect(origins()).toEqual(["/feed/"]);
        },
      );

      it("while the filter of the page moves it under a layer without one", async () => {
        document.body.insertAdjacentHTML("beforeend", FILTER);
        await partial.layers.open(null, undefined, "record");
        document
          .querySelector("[name=q]")!
          .dispatchEvent(new Event("input", { bubbles: true }));
        expect(location.pathname + location.search).toBe("/feed/?q=x");
        expect(origins()).toEqual(["/feed/?q=x"]);
      });

      it("so a form in the layer goes to the one a refresh of the layer GETs", async () => {
        await open(
          "/item/1/",
          `<p data-next-zone="p"></p>${form("layer", from("/item/1/"))}`,
        );
        partial.apply(envelope([{ op: "url", href: "/item/1/?step=2" }]));
        partial.apply(envelope([{ op: "refresh", zone: "p" }]));
        await flush();
        expect(location.search).toBe("?step=2");
        expect(calls.map(({ url }) => url)).toEqual([
          `${location.origin}/item/1/?step=2`,
        ]);
        expect(origins()).toEqual(["/feed/", "/item/1/?step=2"]);
      });
    });

    describe("closing under the focus of a field", () => {
      it.each([
        ["validation", form("layer", field("v"), 'data-next-validate="blur"')],
        [
          "filter",
          '<form action="/feed/" data-next-target="rows" data-next-trigger="change">' +
            `${field("v")}</form>`,
        ],
      ])("sends no %s and leaves the page as it was", async (_name, html) => {
        window.history.replaceState(null, "", "/feed/");
        document.body.innerHTML =
          form("page", field("typed"), 'data-next-validate="blur"') +
          '<div data-next-zone="rows">old</div>';
        await open("/item/1/", html);
        document.querySelector<HTMLInputElement>("dialog input")!.focus();
        dismissers.at(-1)!("escape");
        await flush();
        expect(partial.layers.size()).toBe(0);
        expect(calls).toEqual([]);
        expect(location.pathname + location.search).toBe("/feed/");
      });

      it("drops the answer to a validation sent before it", async () => {
        document.body.innerHTML = `<div>${form("page", field("typed"))}</div>`;
        await open("/item/1/", form("layer", field("v"), 'data-next-validate="blur"'));
        const answer = hold();
        document.querySelector("dialog input")!.dispatchEvent(new FocusEvent("blur"));
        await flush();
        expect(calls).toHaveLength(1);
        partial.layers.close({ dismiss: true });
        const html = form("page", field("answered"));
        await answer([{ op: "morph", target: { form: "u" }, html }]);
        expect(typed()).toBe("typed");
        expect(dispatched.at(-1)!.detail.status).toBe("dropped");
      });
    });

    describe("answers a submit of the layer dismissed meanwhile", () => {
      const saved = `<div data-next-zone="record">${form("page", field("answered"))}</div>`;
      const morphZone = { op: "morph", target: { zone: "record" }, html: saved };
      const morphForm = {
        op: "morph",
        target: { form: "u" },
        html: form("page", field("answered")),
      };
      const morphField = {
        op: "morph",
        target: { field: ["u", "t"] },
        html: field("answered"),
      };

      // A layer with a form over a page with a zone and a form of the same names.
      async function dismissed(attrs: string): Promise<ReturnType<typeof hold>> {
        document.body.innerHTML =
          `<div data-next-zone="record">${form("page", field("typed"))}</div>` +
          '<div data-next-zone="list">old</div>';
        await open("/item/1/", form("layer", field("v"), attrs));
        const answer = hold();
        submit("layer");
        await flush();
        expect(calls).toHaveLength(1);
        partial.layers.close({ dismiss: true });
        dispatched.length = 0;
        return answer;
      }

      const NAMED = 'data-next-target="record"';
      const INVALID = { uid: "u", valid: false, errors: { t: ["required"] } };

      it.each([
        ["the zone the form names, saved", NAMED, morphZone, null],
        ["the zone the form names, refused", NAMED, morphZone, INVALID],
        ["the form, saved", "", morphForm, null],
        ["the form, refused", "", morphForm, INVALID],
        ["a field of the form", "", morphField, null],
      ])("leaving its twin of %s on the page alone", async (_name, attrs, op, meta) => {
        const answer = await dismissed(attrs);
        await answer([op], meta);
        expect(typed()).toBe("typed");
        const applied = dispatched.filter((d) => d.event === "partial:applied");
        expect(applied.map(({ detail }) => detail.ok)).toEqual([true]);
      });

      it.each([
        ["the zone the form names", NAMED, morphZone],
        ["the form", "", morphForm],
        ["a field of the form", "", morphField],
      ])(
        "changing its twin of %s on the page when it closes the layer",
        async (_name, attrs, op) => {
          const answer = await dismissed(attrs);
          await answer([op, { op: "layer.close", result: 1 }]);
          expect(typed()).toBe("answered");
        },
      );

      it("filling a zone the form did not name, a toast shown with it", async () => {
        const answer = await dismissed('data-next-target="record"');
        await answer([
          { op: "inner", target: { zone: "list" }, html: "new" },
          { op: "toast", text: "Saved" },
        ]);
        expect(document.querySelector("[data-next-zone=list]")!.textContent).toBe(
          "new",
        );
        expect(document.querySelector("[data-next-toast]")!.textContent).toBe("Saved");
        expect(typed()).toBe("typed");
      });
    });

    it("leaves the twin alone when the form of the open layer changed meanwhile", async () => {
      document.body.innerHTML = `<div>${form("page", field("typed"))}</div>`;
      await open("/item/1/", form("layer", field("v")));
      const answer = hold();
      submit("layer");
      await flush();
      byId("layer").outerHTML = "<p>next step</p>";
      const html = form("layer", field("answered"));
      await answer([{ op: "morph", target: { form: "u" }, html }]);
      expect(typed()).toBe("typed");
      expect(partial.layers.size()).toBe(1);
      expect(document.querySelector("dialog")!.textContent).toBe("next step");
    });

    describe("opens a layer by an answer to a form", () => {
      const zones = (): string[] =>
        [...document.querySelectorAll("[data-next-zone=record]")].map(
          (el) => el.textContent,
        );
      const inner = (html: string) => ({
        op: "inner",
        target: { zone: "record" },
        html,
      });

      it.each([
        ["names no zone", ""],
        ["names the zone of the layer", 'data-next-target="record"'],
      ])("which %s and fills it, the page kept", async (_name, attrs) => {
        document.body.innerHTML =
          `<div data-next-zone="record">summary</div>` + form("page", "", attrs);
        const opened = hold();
        submit("page");
        await flush();
        await opened([{ op: "layer.open", zone: "record" }, inner("full")]);
        expect(zones()).toEqual(["summary", "full"]);
        const next = hold();
        submit("page");
        await flush();
        await next([inner("later")]);
        expect(zones()).toEqual(["later", "full"]);
      });

      it("of the layer under it and fills the new one", async () => {
        const html = `<div data-next-zone="cart">summary</div>${form("layer", "")}`;
        await open("/item/1/", html);
        const answer = hold();
        submit("layer");
        await flush();
        await answer([
          { op: "layer.open", zone: "cart" },
          { op: "inner", target: { zone: "cart" }, html: "full" },
        ]);
        const carts = [...document.querySelectorAll("[data-next-zone=cart]")];
        expect(carts.map((el) => el.textContent)).toEqual(["summary", "full"]);
      });

      it("and leaves the one that fetches its body to its own request", async () => {
        document.body.innerHTML =
          '<div data-next-zone="record">old</div>' + form("page", "");
        const answer = hold();
        submit("page");
        await flush();
        respond = () => new Promise(() => undefined);
        await answer([
          { op: "layer.open", href: "/item/1/", zone: "record" },
          inner("new"),
        ]);
        expect(zones()).toEqual(["new", ""]);
      });
    });

    it("fills a zone only the page has from a form of the layer that names it", async () => {
      document.body.innerHTML = '<div data-next-zone="list">old</div>';
      await open("/item/1/", form("layer", "", 'data-next-target="list"'));
      const answer = hold();
      submit("layer");
      await flush();
      await answer([{ op: "inner", target: { zone: "list" }, html: "new" }]);
      expect(document.querySelector("[data-next-zone=list]")!.textContent).toBe("new");
      expect(partial.layers.size()).toBe(1);
    });
  });

  describe("a meta op in the layer body titles the tab while the layer is open", () => {
    function metaBody(): string {
      return JSON.stringify(
        envelope([
          {
            op: "morph",
            target: { zone: "photo-modal" },
            html: '<div data-next-zone="photo-modal">photo</div>',
          },
          { op: "meta", title: "Photo 7", description: "A photo" },
        ]),
      );
    }

    function description(): string | null | undefined {
      return document.head
        .querySelector('meta[name="description"]')
        ?.getAttribute("content");
    }

    beforeEach(() => {
      window.history.replaceState(null, "", "/feed/");
      document.head.innerHTML =
        '<title>Feed</title><meta name="description" content="Feed list">';
      respond = () => envelopeResponse(metaBody());
    });

    afterEach(() => {
      document.head.innerHTML = "";
    });

    it("sets the title and description once the body lands", async () => {
      await partial.layers.open(null, "/photo/7/", "photo-modal");
      expect(document.title).toBe("Photo 7");
      expect(description()).toBe("A photo");
    });

    it("a later refresh response for the layer URL retitles the tab", async () => {
      await partial.layers.open(null, "/photo/7/", "photo-modal");
      respond = () =>
        envelopeResponse(
          JSON.stringify(
            envelope([
              { op: "morph", target: { zone: "photo-modal" }, html: "<div>x</div>" },
              { op: "meta", title: "Photo 7 (2)", description: null },
            ]),
          ),
        );
      await partial.fetch({
        url: "/photo/7/",
        zone: "photo-modal",
        headers: { "X-Next-Zone": "photo-modal" },
      });
      expect(document.title).toBe("Photo 7 (2)");
      expect(description()).toBeUndefined();
      partial.layers.close({ result: 1 });
      expect(document.title).toBe("Feed");
      expect(description()).toBe("Feed list");
    });

    it.each<[string, () => unknown]>([
      ["accept", () => partial.layers.close({ result: 1 })],
      ["dismiss gesture", () => dismissers[dismissers.length - 1]!("escape")],
      ["Back", () => traverse(-1)],
      ["reset", () => partial._reset()],
    ])("restores the host title and description on %s", async (_name, closeLayer) => {
      await partial.layers.open(null, "/photo/7/", "photo-modal");
      await closeLayer();
      expect(partial.layers.size()).toBe(0);
      expect(document.title).toBe("Feed");
      expect(description()).toBe("Feed list");
    });
  });
});

describe("a step of a layer on its way", () => {
  let page: LivePage;
  let pipes: PlayedPipe[];
  let ends: AbortController;
  let removed: EventTarget[];

  beforeEach(() => {
    window.history.pushState(null, "", "/feed/");
    document.title = "Feed";
    ends = new AbortController();
    removed = [];
    const { adapter, opened } = playedTransport();
    pipes = opened;
    page = livePage({ transports: [adapter] }, { context: () => ({ $version: "v1" }) });
    page.show('<i data-next-stream="/live/"></i>' + zoneHtml("feed", "feed"));
  });

  afterEach(() => {
    ends.abort();
    closePage(page);
    document.body.innerHTML = "";
  });

  const bar = (): string => location.pathname + location.search;
  const shown = (): string | null | undefined => page.text("w");
  const dialog = (): Element => document.querySelector("dialog")!;
  const pathOf = (el: Element): string => page.kernel.pages.pathFor(el);
  const closes = (): unknown[] =>
    ["partial:layer-accepted", "partial:layer-dismissed"].flatMap((name) =>
      page.details(name).map(({ result, reason }) => result ?? reason),
    );
  const push = (pipe: PlayedPipe, ...ops: unknown[]): void =>
    pipe.message(JSON.stringify({ version: "", ops }));

  // A layer over the feed at the last of its steps, whose first address is /w/1/.
  async function reach(
    steps: string[],
    attrs = "",
    opener: HTMLElement | null = null,
  ): Promise<void> {
    const [body, ...later] = steps.map((html) => zoneOp("w", html, attrs));
    void page.partial.layers.open(opener, "/w/1/", "w");
    await flush();
    await page.last().answer(body);
    for (const [index, op] of later.entries()) {
      const url = { op: "url", href: `/w/${index + 2}/`, action: "push" };
      page.partial.apply({ version: "", ops: [url, op] });
    }
    page.sent.length = 0;
    const note = ({ target }: Event): void => void removed.push(target!);
    document.addEventListener("next:removed", note, { signal: ends.signal });
  }

  describe("whose zone reloads to its loading content", () => {
    const LOADS = 'data-next-reload="loading" data-next-delay="0"';

    beforeEach(async () => {
      createReload(page.kernel, { signal: ends.signal });
      document.body.insertAdjacentHTML(
        "beforeend",
        '<template data-next-loading="w">wait</template>',
      );
      await reach(["<p>one</p>", "<p>two</p>", "<p>three</p>"], LOADS);
    });

    it("shows it until the step lands, over another Back as well", async () => {
      const left = dialog().querySelector("p");
      await traverse(-1);
      await flush();
      expect(shown()).toBe("wait");
      await traverse(-1);
      await flush();
      expect([shown(), page.aborted()]).toEqual(["wait", [true, false]]);
      await page.last().answer(zoneOp("w", "<p>one</p>", LOADS));
      await flush();
      expect([shown(), bar(), removed]).toEqual(["one", "/w/1/", [left]]);
      expect(dialog().children).toHaveLength(1);
    });

    it("puts the step on screen back as the visitor returns to it", async () => {
      const left = dialog().querySelector("p");
      await traverse(-1);
      await flush();
      expect(shown()).toBe("wait");
      await traverse(1);
      await flush();
      expect(dialog().querySelector("p")).toBe(left);
      expect([shown(), bar(), removed]).toEqual(["three", "/w/3/", []]);
    });
  });

  describe("with a stream in each step", () => {
    const step = (name: string): string =>
      `<i data-next-stream="/live/${name}/"></i>${zoneHtml("news", name)}`;
    const news = (html: string) => ({ op: "inner", target: { zone: "news" }, html });

    beforeEach(() => reach([step("one"), step("two")]));

    it("ends the one of the step it replaces and starts its own once", async () => {
      const streams = (): [string, boolean][] =>
        pipes.slice(1).map(({ url, closed }) => [new URL(url).pathname, closed]);
      await traverse(-1);
      expect(streams()).toEqual([
        ["/live/one/", true],
        ["/live/two/", false],
      ]);
      await page.last().answer(zoneOp("w", step("one")));
      expect(streams()).toEqual([
        ["/live/one/", true],
        ["/live/two/", true],
        ["/live/one/", false],
      ]);
      push(pipes[2]!, news("late"));
      expect(page.text("news")).toBe("one");
      push(pipes[3]!, news("new"));
      expect(page.text("news")).toBe("new");
    });

    it("leaves a frame that comes meanwhile to the step on screen", async () => {
      await traverse(-1);
      push(pipes[2]!, news("new"), { op: "url", href: "/w/2/?n=1", action: "push" });
      expect([page.text("news"), bar(), pathOf(dialog())]).toEqual([
        "new",
        "/w/1/",
        "/w/2/?n=1",
      ]);
      await page.last().answer(zoneOp("w", step("one")));
      expect([page.text("news"), bar(), pathOf(dialog())]).toEqual([
        "one",
        "/w/1/",
        "/w/1/",
      ]);
    });

    it("takes no answer the step before it asked for", async () => {
      await traverse(-1);
      const back = page.last();
      push(pipes[2]!, { op: "refresh", zone: "news" });
      await flush();
      const stale = page.last();
      expect(stale.get).toBe("GET /w/2/ news");
      await back.answer(zoneOp("w", step("one")));
      await stale.answer(zoneOp("news", "of the second"));
      expect(page.text("news")).toBe("one");
      await flush();
      expect(page.last().get).toBe("GET /w/1/ news");
    });

    it("leaves a frame for the host to it, the bar kept", async () => {
      await traverse(-1);
      push(
        pipes[0]!,
        zoneOp("feed", "fresh"),
        { op: "url", href: "/feed/?n=1", action: "replace" },
        { op: "meta", title: "Feed (1)" },
        { op: "refresh", zone: "feed" },
      );
      await flush();
      expect([page.text("feed"), bar(), document.title]).toEqual([
        "fresh",
        "/w/1/",
        "Feed (1)",
      ]);
      expect(pathOf(document.body)).toBe("/feed/?n=1");
      expect(page.last().get).toBe("GET /feed/?n=1 feed");
      await page.sent[0]!.answer(zoneOp("w", step("one")));
      expect([page.text("news"), bar()]).toEqual(["one", "/w/1/"]);
      page.partial.layers.close({ dismiss: true });
      expect([bar(), document.title]).toEqual(["/feed/?n=1", "Feed (1)"]);
    });
  });

  it("takes out what a navigation or a morph would keep, each part told once", async () => {
    const step = (name: string): string =>
      `<div data-next-persist="player"><b data-next-keep id="chart">${name}</b></div>` +
      `<section><x-island>${name}</x-island></section>`;
    await reach([step("one"), step("two")]);
    const [player, section] = dialog().firstElementChild!.children;
    const mounted: EventTarget[] = [];
    const note = ({ target }: Event): void => void mounted.push(target!);
    await traverse(-1);
    document.addEventListener("next:mounted", note, { signal: ends.signal });
    expect(removed).toEqual([]);
    await page.last().answer(zoneOp("w", step("one")));
    expect(removed).toEqual([player, section]);
    expect([player!.isConnected, section!.isConnected]).toEqual([false, false]);
    expect(shown()).toBe("oneone");
    expect(mounted).toEqual([dialog().firstElementChild]);
  });

  it("asks for no component the visitor opened at the same place of the other", async () => {
    createDefer(page.kernel, { signal: ends.signal });
    const hint = (state: string): string =>
      `<div id="b-${state}" data-next-boundary="b-${state}" data-next-asks="hint" ` +
      `data-next-token="t" data-next-defer="manual" data-next-state="${state}"></div>`;
    await reach(["one", hint("ready")]);
    await traverse(-1);
    await page.last().answer(zoneOp("w", hint("idle")));
    await flush();
    expect(page.gets()).toEqual(["GET /w/1/ w"]);
  });

  describe("and a close mark", () => {
    const done = '<p data-next-close="1">done</p>';
    const mark = { op: "inner", target: { zone: "w" }, html: done };

    it("of its own closes nothing, and neither does a tick that keeps it", async () => {
      await reach([done, "two"]);
      await traverse(-1);
      await page.last().answer(zoneOp("w", done));
      page.partial.apply({ version: "", ops: [zoneOp("w", done)] });
      expect([closes(), shown(), bar()]).toEqual([[], "done", "/w/1/"]);
    });

    it("that comes past it closes the layer", async () => {
      await reach(["one", "two"]);
      await traverse(-1);
      await page.last().answer(zoneOp("w", "one"));
      page.partial.apply({ version: "", ops: [mark] });
      expect([closes(), bar()]).toEqual([[1], "/feed/"]);
    });

    it("in the step on screen meanwhile closes the layer and ends the other", async () => {
      await reach(["one", "two"]);
      await traverse(-1);
      page.partial.apply({ version: "", ops: [mark] });
      expect([closes(), bar(), page.aborted()]).toEqual([[1], "/feed/", [true]]);
    });
  });

  describe("past an action of the one it replaces", () => {
    const form = (value: string, attrs = ""): string =>
      `<form data-next-action="u" action="/act/" data-next-target="w" ${attrs}>` +
      `<input name="t" value="${value}"></form>${zoneHtml("side", value)}`;
    const typed = (): string => dialog().querySelector("input")!.value;
    const twins = (name: string): (string | null)[] =>
      [...document.querySelectorAll(`[data-next-zone="${name}"]`)].map(
        (el) => el.textContent,
      );
    const saved = [
      { op: "url", href: "/w/3/", action: "push" },
      zoneOp("w", form("three")),
      { op: "meta", title: "Three" },
    ];

    // Submit the second step and answer the action once the visitor has gone elsewhere.
    async function sent(opener: HTMLElement | null = null): Promise<HeldRequest> {
      document.body.insertAdjacentHTML("afterbegin", zoneHtml("side", "host"));
      await reach([form("one"), form("two")], "", opener);
      submit(dialog().querySelector("form")!);
      await flush();
      return page.last();
    }
    async function to(steps: number, value: string): Promise<void> {
      await traverse(steps);
      await page.last().answer(zoneOp("w", form(value)));
    }

    it.each<[string, Record<string, unknown>]>([
      ["a saved form", { ops: saved }],
      [
        "a form with errors",
        {
          ops: [
            { op: "morph", target: { form: "u" }, html: form("required") },
            { op: "morph", target: { field: ["u", "t"] }, html: "<input name=t>" },
          ],
          form: { uid: "u", valid: false, errors: { t: ["required"] } },
        },
      ],
    ])("takes nothing of the answer to %s", async (_name, wire) => {
      const action = await sent();
      await to(-1, "one");
      await action.reply(200, wire);
      expect([typed(), bar(), pathOf(dialog())]).toEqual(["one", "/w/1/", "/w/1/"]);
      expect([document.title, page.partial.layers.size()]).toEqual(["Feed", 1]);
    });

    it("lets it change the other pages and show a toast", async () => {
      const action = await sent();
      await to(-1, "one");
      const toast = { op: "toast", text: "Saved" };
      await action.answer(zoneOp("feed", "fresh"), zoneOp("side", "fresh"), toast);
      expect([twins("feed"), twins("side")]).toEqual([["fresh"], ["fresh", "one"]]);
      expect(document.querySelector("[data-next-toast]")!.textContent).toBe("Saved");
    });

    it("lets it close the layer, the zones its opener names fetched again", async () => {
      const opener = document.createElement("a");
      opener.setAttribute("data-next-accepted", "feed");
      const action = await sent(opener);
      await to(-1, "one");
      await action.answer(zoneOp("side", "fresh"), { op: "layer.close", result: 1 });
      await flush();
      expect([closes(), bar(), twins("side")]).toEqual([[1], "/feed/", ["fresh"]]);
      expect(page.last().get).toBe("GET /feed/ feed");
    });

    it("takes it whole for the visitor who is back ahead of every answer", async () => {
      const action = await sent();
      await traverse(-1);
      await traverse(1);
      await action.answer(...saved);
      expect([typed(), bar(), document.title]).toEqual(["three", "/w/3/", "Three"]);
    });

    it("takes nothing of it for one who is back on that step fetched anew", async () => {
      const action = await sent();
      await to(-1, "one");
      await to(1, "two, anew");
      await action.answer(...saved);
      expect([typed(), bar(), document.title]).toEqual(["two, anew", "/w/2/", "Feed"]);
      expect(pathOf(dialog())).toBe("/w/2/");
    });

    it("drops the validation on its way", async () => {
      await reach([form("one"), form("two", 'data-next-validate="blur"')]);
      dialog().querySelector("input")!.dispatchEvent(new FocusEvent("blur"));
      await flush();
      const check = page.last();
      await to(-1, "one");
      const html = form("required");
      await check.answer({ op: "morph", target: { form: "u" }, html });
      const { status } = page.details("partial:settled").at(-1)!;
      expect([typed(), status]).toEqual(["one", "dropped"]);
    });
  });

  it.each<[string, () => Promise<void>]>([
    ["a lost connection", () => page.last().fail(new TypeError("offline"))],
    ["a timeout", () => page.clock.advance(30_000)],
    ["a 429", () => page.last().reply(429, "busy", { "retry-after": "1" })],
    ["a 503", () => page.last().reply(503, "busy", { "retry-after": "1" })],
  ])("closes the layer over the host after %s", async (_name, end) => {
    await reach(["one", "two", "three"]);
    await traverse(-1);
    await end();
    await flush();
    expect([closes(), bar(), page.loads]).toEqual([["refused"], "/feed/", []]);
    expect([pathOf(document.body), document.title]).toEqual(["/feed/", "Feed"]);
    await page.clock.advance(60_000);
    expect(page.sent).toHaveLength(1);
    // The entries behind it are those of pages, which load as documents without a router.
    await traverse(-1);
    expect([bar(), page.loads]).toEqual(["/w/1/", ["reload"]]);
  });

  // The bar names the step already, so a reload brings the document of it.
  it.each<[string, string, () => Promise<void>]>([
    ["a 409", "/w/1/", () => page.last().reply(409)],
    [
      "a 409 of a release",
      "/w/1/",
      () => page.last().reply(409, "", { "x-next-version": "v2" }),
    ],
    [
      "an envelope of another release",
      "reload",
      () => page.last().reply(200, { version: "v9", ops: [zoneOp("w", "one")] }),
    ],
  ])("loads the document at its address after %s", async (_name, load, end) => {
    await reach(["one", "two"]);
    await traverse(-1);
    await end();
    await flush();
    const loads = page.loads.map((url) => url.replace(location.origin, ""));
    expect([loads, closes(), bar()]).toEqual([[load], [], "/w/1/"]);
  });

  it("goes on past a request of the step on screen, whose answer shows nothing", async () => {
    await reach(["one", "two"]);
    await traverse(-1);
    const step = page.last();
    void page.partial.fetch({ url: "?sort=name", zone: "w", from: dialog() });
    await flush();
    const sorted = page.last();
    expect(page.gets()).toEqual(["GET /w/1/ w", "GET /w/2/?sort=name w"]);
    expect(page.aborted()).toEqual([false, false]);
    await step.answer(zoneOp("w", "one"));
    await sorted.answer(zoneOp("w", "two by name"));
    expect([shown(), bar(), pathOf(dialog())]).toEqual(["one", "/w/1/", "/w/1/"]);
  });

  it("is ahead of a request of the step on screen that answers first", async () => {
    await reach(["one", "two"]);
    await traverse(-1);
    const step = page.last();
    void page.partial.fetch({ url: "?sort=name", zone: "w", from: dialog() });
    await flush();
    await page.last().answer(zoneOp("w", "two by name"));
    expect([shown(), bar()]).toEqual(["two by name", "/w/1/"]);
    await step.answer(zoneOp("w", "one"));
    expect([shown(), pathOf(dialog())]).toEqual(["one", "/w/1/"]);
  });

  it.each<[string, string, () => Promise<void>]>([
    ["of a step", "/w/2/", () => reach(["one", "two"])],
    [
      "of a layer out of the history",
      "/feed/",
      () => {
        const opener = document.createElement("button");
        opener.setAttribute("data-next-history", "off");
        return reach(["one"], "", opener);
      },
    ],
  ])("keeps the layer through a place %s and Back from it", async (_name, at, show) => {
    await show();
    await jumpTo("#spot");
    expect([bar(), location.hash, closes()]).toEqual([at, "#spot", []]);
    await traverse(-1);
    expect([bar(), location.hash, closes()]).toEqual([at, "", []]);
    expect([page.sent, page.loads]).toEqual([[], []]);
  });

  it("is the last one of two Backs and a Forward ahead of every answer", async () => {
    await reach(["one", "two", "three"]);
    await traverse(-1);
    await traverse(-1);
    await traverse(1);
    expect(page.gets()).toEqual(["GET /w/2/ w", "GET /w/1/ w", "GET /w/2/ w"]);
    expect(page.aborted()).toEqual([true, true, false]);
    expect([shown(), bar(), pathOf(dialog())]).toEqual(["three", "/w/2/", "/w/3/"]);
    await page.sent[1]!.answer(zoneOp("w", "one"));
    await page.sent[0]!.answer(zoneOp("w", "an older two"));
    expect(shown()).toBe("three");
    await page.sent[2]!.answer(zoneOp("w", "two"));
    expect([shown(), bar(), pathOf(dialog())]).toEqual(["two", "/w/2/", "/w/2/"]);
    await traverse(1);
    await page.last().answer(zoneOp("w", "three"));
    await traverse(-3);
    expect([closes(), bar(), page.gets().length]).toEqual([["popstate"], "/feed/", 4]);
  });

  describe("and the relative address a script spells", () => {
    // The feed, a layer at /w/2/ and one out of the history over it at /pick/.
    async function picking(): Promise<[feed: Element, step: Element, pick: Element]> {
      await reach(["one", "two"]);
      const opener = document.createElement("button");
      opener.setAttribute("data-next-history", "off");
      void page.partial.layers.open(opener, "/pick/", "p");
      await flush();
      await page.last().answer(zoneOp("p", "pick"));
      page.sent.length = 0;
      const [step, pick] = document.querySelectorAll("dialog");
      return [document.body, step!, pick!];
    }

    it("is one of the page of the element that sends", async () => {
      for (const from of await picking()) {
        void page.partial.fetch({ url: "?page=2", zone: "x", from });
        void page.partial.submit({ action: "save/", key: "k", data: {}, from });
      }
      await flush();
      const own = (held: HeldRequest): unknown =>
        held.body instanceof FormData ? held.body.get("_next_form_origin") : null;
      expect(page.sent.map((held) => [held.get, own(held)])).toEqual([
        ["GET /feed/?page=2 x", null],
        ["POST /feed/save/", "/feed/"],
        ["GET /w/2/?page=2 x", null],
        ["POST /w/2/save/", "/w/2/"],
        ["GET /pick/?page=2 x", null],
        ["POST /pick/save/", "/pick/"],
      ]);
    });

    it("is one lock with its absolute spelling, and none with the page beneath", async () => {
      const [feed, , pick] = await picking();
      const save = (action: string, from: Element): void =>
        void page.partial.submit({ action, data: {}, from });
      save("save/", pick);
      save("save/", pick);
      save("/pick/save/", pick);
      save("save/", feed);
      await flush();
      const [first] = page.sent;
      expect(page.gets()).toEqual(["POST /pick/save/", "POST /feed/save/"]);
      await first!.answer();
      expect(page.gets().slice(2)).toEqual(["POST /pick/save/"]);
      await page.last().answer();
      expect(page.gets().slice(3)).toEqual(["POST /pick/save/"]);
    });

    it("is one of the top page without one, which its answer moves", async () => {
      const [, , pick] = await picking();
      void page.partial.submit({ action: "save/", data: {} });
      await flush();
      const { get, body } = page.last();
      expect([get, (body as FormData).get("_next_form_origin")]).toEqual([
        "POST /pick/save/",
        "/pick/",
      ]);
      await page.last().answer({ op: "url", href: "?saved=1", action: "replace" });
      expect([pathOf(pick), bar()]).toEqual(["/pick/?saved=1", "/w/2/"]);
    });

    it("is one of the page of the opener, or the top one, for a layer", async () => {
      const [feed] = await picking();
      const opener = document.createElement("button");
      feed.append(opener);
      for (const by of [opener, null]) void page.partial.layers.open(by, "next/", "n");
      await flush();
      expect(page.gets()).toEqual(["GET /feed/next/ n", "GET /feed/next/next/ n"]);
    });
  });

  it("is brought over a history in memory, the one of the browser left alone", async () => {
    const shell = memoryHistory();
    page.navigation.configure({ history: shell });
    await reach(["one", "two"]);
    const { length } = window.history;
    shell.go(-1);
    await flush();
    await page.last().answer(zoneOp("w", "one"));
    expect([shown(), shell.url()]).toEqual(["one", resolved("/w/1/")]);
    shell.go(1);
    await flush();
    await page.last().reply(503, "busy");
    expect([closes(), shell.url()]).toEqual([["refused"], resolved("/feed/")]);
    expect(shell.urls().map((url) => new URL(url).pathname)).toEqual([
      "/feed/",
      "/w/1/",
      "/feed/",
    ]);
    expect([bar(), window.history.length]).toEqual(["/feed/", length]);
  });
});
