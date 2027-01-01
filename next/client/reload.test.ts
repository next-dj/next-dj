import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BeforeApply } from "./apply";
import { createPartial } from "./partial";
import type { Runtime } from "./partial";
import { isBusy, markBusy } from "./state";
import { createReload } from "./reload";
import { applierOf, chunkModules, patchesAt, restoreTimers } from "./test-doubles";

let controller: AbortController;
let fallbacks: WeakMap<Element, string>;

beforeEach(() => {
  controller = new AbortController();
  fallbacks = new WeakMap();
  vi.useFakeTimers();
  document.head.innerHTML = "";
  document.body.innerHTML = "";
});

afterEach(() => {
  controller.abort();
  restoreTimers();
});

function emit(type: string, detail: unknown): void {
  document.dispatchEvent(new CustomEvent(type, { detail }));
}

type Settle = (status?: string) => void;

// Send a request that holds the zones it names busy until the returned call settles it.
function requested(url: string, zone?: string, merge?: string): Settle {
  const zones = (zone ?? "").split(",").map((name) => name.trim());
  const targets = zones.flatMap(
    (name) => document.querySelector(`[data-next-zone="${name}"]`) ?? [],
  );
  const release = markBusy(targets);
  emit("partial:before-request", {
    url,
    method: "GET",
    intent: zone === undefined ? {} : { zone, merge },
    targets,
  });
  return (status = "ok") => {
    release();
    emit("partial:settled", { zones, boundaries: [], status });
  };
}

function stashed(name: string, html: string): string {
  return `<template data-next-loading="${name}">${html}</template>`;
}

function rect(height: number): DOMRect {
  return { height } as DOMRect;
}

function byId(id: string): HTMLElement {
  return document.getElementById(id)!;
}

function wrapper(id: string, body: string, state: string): string {
  return (
    `<div id="${id}" data-next-boundary="${id}" data-next-boundary-key="k-${id}" ` +
    `data-next-token="tok-${id}" data-next-state="${state}">${body}</div>`
  );
}

function ready(id: string, attrs = "", body = "<p>content</p> tail"): string {
  return (
    `<div id="${id}" data-next-boundary="${id}" data-next-boundary-key="k-${id}" ` +
    `data-next-state="ready" ${attrs}>${body}</div>`
  );
}

function row(id: string): string {
  return (
    `<tr id="${id}" data-next-boundary="${id}" data-next-boundary-key="k-${id}" ` +
    'data-next-state="ready" data-next-adopted><td>row</td></tr>'
  );
}

function harness() {
  const before: ((detail: BeforeApply) => void)[] = [];
  const ops: ((targets: readonly Element[]) => void)[] = [];
  createReload(
    {
      fallbacks,
      busy: isBusy,
      hook: (phase, _order, run) => {
        if (phase === "ops") ops.push(run as (targets: readonly Element[]) => void);
        else before.push(run as (detail: BeforeApply) => void);
      },
    },
    { signal: controller.signal },
  );
  const capture = (boundaries: Element[]): void => {
    for (const run of before) run({ boundaries } as unknown as BeforeApply);
  };
  // The answer of a request reaching its targets, as the applier does ahead of the ops.
  const answer = (targets: Element[], write: () => void): void => {
    for (const run of ops) run(targets);
    write();
  };
  return { ops, capture, answer };
}

describe("a zone reload showing loading content", () => {
  function reloading(inner: string, attrs = ""): HTMLElement {
    document.body.innerHTML =
      `<section data-next-zone="z" data-next-reload="loading" ${attrs}>` +
      `${inner}</section>`;
    return document.querySelector("section")!;
  }

  function live(id: string, html = "<i>wait</i>"): void {
    fallbacks.set(byId(id), html);
  }

  it("swaps each ready boundary to its loading content once the delay passes", () => {
    reloading(ready("b-1"));
    live("b-1");
    vi.spyOn(byId("b-1"), "getBoundingClientRect").mockReturnValue(rect(40));
    harness();
    requested("/list/", "z");
    vi.advanceTimersByTime(149);
    expect(byId("b-1").innerHTML).toBe("<p>content</p> tail");
    vi.advanceTimersByTime(1);
    expect(byId("b-1").innerHTML).toBe("<i>wait</i>");
    expect(byId("b-1").style.minHeight).toBe("40px");
  });

  it("reads every height before it swaps the first boundary", () => {
    reloading(ready("b-1") + ready("b-2") + ready("b-3"));
    const order: string[] = [];
    for (const id of ["b-1", "b-2", "b-3"]) {
      live(id);
      const el = byId(id);
      vi.spyOn(el, "getBoundingClientRect").mockImplementation(() => {
        order.push(`read ${id}`);
        return rect(10);
      });
      const style = el.style;
      vi.spyOn(style, "minHeight", "set").mockImplementation(() => {
        order.push(`write ${id}`);
      });
    }
    harness();
    requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(order).toEqual([
      "read b-1",
      "read b-2",
      "read b-3",
      "write b-1",
      "write b-2",
      "write b-3",
    ]);
  });

  it("puts the content back when the reload fails", () => {
    reloading(ready("b-1"));
    live("b-1");
    const content = byId("b-1").firstChild;
    harness();
    const settle = requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(byId("b-1").innerHTML).toBe("<i>wait</i>");
    settle("error");
    expect(byId("b-1").firstChild).toBe(content);
    expect(byId("b-1").innerHTML).toBe("<p>content</p> tail");
    expect(byId("b-1").style.minHeight).toBe("");
  });

  it("lets the replaced content go once the reply swapped the boundary", () => {
    reloading(ready("b-1"));
    live("b-1");
    const removed = vi.fn();
    byId("b-1").firstElementChild!.addEventListener("next:removed", removed);
    harness();
    const settle = requested("/list/", "z");
    vi.advanceTimersByTime(150);
    byId("b-1").innerHTML = "<p>fresh</p>";
    settle();
    expect(byId("b-1").innerHTML).toBe("<p>fresh</p>");
    expect(removed).toHaveBeenCalledTimes(1);
  });

  it("keeps the nodes a loading UI stands in for in the document", () => {
    reloading(ready("b-1"));
    live("b-1");
    const content = byId("b-1").firstElementChild!;
    harness();
    requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(byId("b-1").innerHTML).toBe("<i>wait</i>");
    expect(content.isConnected).toBe(true);
    expect(content.parentElement!.hidden).toBe(true);
  });

  it("puts back what an answer made of the waiting nodes, not what it replaced", () => {
    reloading(ready("b-1"));
    live("b-1");
    const content = byId("b-1").firstElementChild!;
    harness();
    const settle = requested("/list/", "z");
    vi.advanceTimersByTime(150);
    content.outerHTML = "<p>answered</p>";
    settle("error");
    expect(byId("b-1").querySelector("p")!.textContent).toBe("answered");
  });

  it("parks a second loading UI without moving the first, each box leaving with its own", () => {
    customElements.define(
      "x-parked",
      class extends HTMLElement {
        connectedCallback(): void {
          this.dataset.connects = String(Number(this.dataset.connects ?? 0) + 1);
        }
      },
    );
    document.body.innerHTML =
      '<section data-next-zone="z1" data-next-reload="loading" data-next-delay="100ms">' +
      `${ready("b-1", "", "<x-parked></x-parked>")}</section>` +
      '<section data-next-zone="z2" data-next-reload="loading" data-next-delay="200ms">' +
      `${ready("b-2")}</section>`;
    live("b-1");
    live("b-2");
    const parked = document.querySelector<HTMLElement>("x-parked")!;
    const later = byId("b-2").firstElementChild!;
    harness();
    const first = requested("/list/", "z1");
    const second = requested("/list/", "z2");
    vi.advanceTimersByTime(100);
    const box = parked.parentElement!;
    const connects = parked.dataset.connects;
    vi.advanceTimersByTime(100);
    expect(byId("b-2").innerHTML).toBe("<i>wait</i>");
    expect(parked.dataset.connects).toBe(connects);
    const boxes = [box, later.parentElement!];
    first("error");
    expect(boxes.map((el) => el.isConnected)).toEqual([false, true]);
    second("error");
    expect(boxes.map((el) => el.isConnected)).toEqual([false, false]);
  });

  it("puts the live nodes back ahead of the ops of an answer that reaches them", () => {
    reloading(ready("b-1"));
    live("b-1");
    const zone = document.querySelector("section")!;
    const content = byId("b-1").firstElementChild!;
    const h = harness();
    const settle = requested("/list/", "z");
    vi.advanceTimersByTime(150);
    let seen: (Element | null)[] = [];
    h.answer([zone], () => {
      seen = [byId("b-1").firstElementChild, byId("b-1").querySelector("i")];
      content.textContent = "fresh";
    });
    expect(seen).toEqual([content, null]);
    settle();
    expect(byId("b-1").innerHTML).toBe("<p>fresh</p> tail");
    expect(byId("b-1").style.minHeight).toBe("");
  });

  it("keeps the loading UI through an answer that reaches other elements", () => {
    reloading(ready("b-1"));
    document.body.insertAdjacentHTML("beforeend", '<aside id="other">x</aside>');
    live("b-1");
    const h = harness();
    const settle = requested("/list/", "z");
    vi.advanceTimersByTime(150);
    h.answer([byId("other")], () => undefined);
    expect(byId("b-1").innerHTML).toBe("<i>wait</i>");
    settle("error");
    expect(byId("b-1").innerHTML).toBe("<p>content</p> tail");
  });

  it("morphs the answer over the live nodes, none of which leaves unannounced", () => {
    document.body.innerHTML =
      stashed("grid", "<p>skeleton</p>") +
      '<div data-next-zone="grid" data-next-reload="loading">' +
      '<section id="island">live</section><p id="gone">old</p></div>';
    const zone = document.querySelector<HTMLElement>("[data-next-zone]")!;
    vi.spyOn(zone, "getBoundingClientRect").mockReturnValue(rect(10));
    const { ops } = harness();
    const island = byId("island");
    const heard: string[] = [];
    document.addEventListener(
      "next:removed",
      (event) => heard.push((event.target as Element).id),
      { signal: controller.signal },
    );
    const settle = requested("/", "grid");
    vi.advanceTimersByTime(150);
    expect(zone.innerHTML).toBe("<p>skeleton</p>");
    applierOf({
      dispatch: () => undefined,
      mergeContext: () => undefined,
      hooks: { before: [], ops, applied: [] },
    }).apply({
      version: "",
      ops: [
        {
          op: "morph",
          target: { zone: "grid" },
          html:
            '<div data-next-zone="grid" data-next-reload="loading">' +
            '<section id="island">fresh</section></div>',
        },
      ],
    });
    settle();
    expect(zone.innerHTML).toBe('<section id="island">fresh</section>');
    expect(byId("island")).toBe(island);
    expect(heard).toEqual(["gone"]);
  });

  it("announces the nodes that leave with a zone gone from the page meanwhile", () => {
    reloading('<section id="island">live</section>');
    document.head.innerHTML = stashed("z", "<p>skeleton</p>");
    const zone = document.querySelector<HTMLElement>("[data-next-zone]")!;
    harness();
    const heard: string[] = [];
    document.addEventListener(
      "next:removed",
      (event) => heard.push((event.target as Element).id),
      { signal: controller.signal },
    );
    const settle = requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(zone.innerHTML).toBe("<p>skeleton</p>");
    zone.remove();
    settle();
    expect(heard).toEqual(["island"]);
    expect(document.getElementById("island")).toBeNull();
  });

  it("shows nothing when the reply lands before the delay", () => {
    reloading(ready("b-1"));
    live("b-1");
    harness();
    const settle = requested("/list/", "z");
    expect(vi.getTimerCount()).toBe(1);
    settle();
    vi.advanceTimersByTime(1000);
    expect(byId("b-1").innerHTML).toBe("<p>content</p> tail");
  });

  it("reads the delay from the zone", () => {
    reloading(ready("b-1"), 'data-next-delay="1s"');
    live("b-1");
    harness();
    requested("/list/", "z");
    vi.advanceTimersByTime(999);
    expect(byId("b-1").innerHTML).toBe("<p>content</p> tail");
    vi.advanceTimersByTime(1);
    expect(byId("b-1").innerHTML).toBe("<i>wait</i>");
  });

  it("keeps the loading content while a successor request holds the zone", () => {
    reloading(ready("b-1"));
    live("b-1");
    harness();
    const first = requested("/list/", "z");
    const successor = requested("/list/", "z");
    vi.advanceTimersByTime(150);
    first("dropped");
    expect(byId("b-1").innerHTML).toBe("<i>wait</i>");
    successor("error");
    expect(byId("b-1").innerHTML).toBe("<p>content</p> tail");
  });

  it("shows the zone skeleton from its stash and restores the zone on failure", () => {
    const zone = reloading(ready("b-1"));
    document.head.innerHTML = stashed("z", "<b>zone skeleton</b>");
    vi.spyOn(zone, "getBoundingClientRect").mockReturnValue(rect(90));
    harness();
    const settle = requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(zone.innerHTML).toBe("<b>zone skeleton</b>");
    expect(zone.style.minHeight).toBe("90px");
    settle("error");
    expect(zone.firstElementChild).toBe(byId("b-1"));
  });

  it("falls back to the boundaries when the zone holds the focus", () => {
    const zone = reloading(ready("b-1") + '<input id="search">');
    document.head.innerHTML = stashed("z", "<b>skeleton</b>");
    live("b-1");
    byId("search").focus();
    harness();
    requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(zone.querySelector("b")).toBeNull();
    expect(byId("b-1").innerHTML).toBe("<i>wait</i>");
  });

  it("never replaces a boundary holding the focus or a field the user changed", () => {
    reloading(
      ready("b-focus", "", "<button>go</button>") +
        ready("b-text", "", '<input value="a">') +
        ready("b-check", "", '<input type="checkbox">') +
        ready("b-select", "", "<select><option>a</option><option>b</option></select>") +
        ready(
          "b-clean",
          "",
          '<input value="a"><input type="radio"><select><option>a</option></select>',
        ),
    );
    for (const id of ["b-focus", "b-text", "b-check", "b-select", "b-clean"]) live(id);
    document.querySelector("button")!.focus();
    byId("b-text").querySelector("input")!.value = "typed";
    byId("b-check").querySelector("input")!.checked = true;
    byId("b-select").querySelector("select")!.value = "b";
    harness();
    requested("/list/", "z");
    vi.advanceTimersByTime(150);
    const swapped = ["b-focus", "b-text", "b-check", "b-select", "b-clean"].filter(
      (id) => byId(id).innerHTML === "<i>wait</i>",
    );
    expect(swapped).toEqual(["b-clean"]);
  });

  it("holds no height when the zone opts out", () => {
    reloading(ready("b-1"), 'data-next-reserve="off"');
    live("b-1");
    vi.spyOn(byId("b-1"), "getBoundingClientRect").mockReturnValue(rect(40));
    harness();
    requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(byId("b-1").innerHTML).toBe("<i>wait</i>");
    expect(byId("b-1").style.minHeight).toBe("");
  });

  it("skips boundaries without loading content and nested ones", () => {
    reloading(ready("b-bare") + ready("b-outer", "", ready("b-inner")));
    live("b-outer", "<i>outer</i>");
    live("b-inner");
    harness();
    const settle = requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(byId("b-bare").innerHTML).toBe("<p>content</p> tail");
    expect(byId("b-outer").innerHTML).toBe("<i>outer</i>");
    expect(byId("b-inner").innerHTML).toBe("<p>content</p> tail");
    expect(byId("b-outer").contains(byId("b-inner"))).toBe(false);
    settle("error");
    expect(byId("b-outer").contains(byId("b-inner"))).toBe(true);
  });

  it("shows the loading content of an adopted root inside the root it keeps", () => {
    const rows = ["b-live", "b-stash", "b-text", "b-none"];
    reloading(`<table><tbody>${rows.map(row).join("")}</tbody></table>`);
    live("b-live", "<td>live</td>");
    document.head.innerHTML =
      stashed("k-b-stash", "<tr><td>skeleton</td></tr>") + stashed("k-b-text", "wait");
    harness();
    requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(rows.map((id) => byId(id).innerHTML)).toEqual([
      "<td>live</td>",
      "<td>skeleton</td>",
      "<td>row</td>",
      "<td>row</td>",
    ]);
  });

  it("reads loading content captured before the first swap or kept in a stash", () => {
    reloading(
      wrapper("b-trip", "<i>trip</i>", "idle") +
        ready("b-stash") +
        '<div id="b-keyless" data-next-boundary="b-keyless" data-next-state="loading">' +
        "<i>stream</i></div>",
    );
    document.head.innerHTML = stashed("k-b-stash", "<i>stash</i>");
    harness().capture([byId("b-trip"), byId("b-keyless")]);
    for (const id of ["b-trip", "b-keyless"]) {
      byId(id).setAttribute("data-next-state", "ready");
      byId(id).innerHTML = "<p>done</p>";
    }
    requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(["b-trip", "b-stash", "b-keyless"].map((id) => byId(id).innerHTML)).toEqual([
      "<i>trip</i>",
      "<i>stash</i>",
      "<i>stream</i>",
    ]);
  });

  it("captures the first loading content a reply is about to replace, never the rest", () => {
    reloading(
      wrapper("b-1", "<i>first</i>", "loading") +
        ready("b-2", "", "<p>ready</p>") +
        ready("b-3", "data-next-adopted") +
        ready("b-4"),
    );
    live("b-4", "<i>streamed</i>");
    const { capture } = harness();
    const boundaries = ["b-1", "b-2", "b-3", "b-4"].map(byId);
    capture(boundaries);
    byId("b-1").innerHTML = "<i>second</i>";
    capture(boundaries);
    byId("b-1").setAttribute("data-next-state", "ready");
    byId("b-1").innerHTML = "<p>done</p>";
    fallbacks.delete(byId("b-4"));
    requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(["b-1", "b-2", "b-3", "b-4"].map((id) => byId(id).innerHTML)).toEqual([
      "<i>first</i>",
      "<p>ready</p>",
      "<p>content</p> tail",
      "<i>streamed</i>",
    ]);
  });

  it("keeps the loading copies of the latest hundred boundaries", () => {
    const ids = Array.from({ length: 101 }, (_, index) => `b-${index}`);
    reloading(ids.map((id) => wrapper(id, `<i>${id}</i>`, "loading")).join(""));
    harness().capture(ids.map(byId));
    for (const id of ids) {
      byId(id).setAttribute("data-next-state", "ready");
      byId(id).innerHTML = "<p>done</p>";
    }
    requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(byId("b-0").innerHTML).toBe("<p>done</p>");
    expect(byId("b-1").innerHTML).toBe("<i>b-1</i>");
    expect(byId("b-100").innerHTML).toBe("<i>b-100</i>");
  });

  it("shows the loading content again on the next reload", () => {
    reloading(ready("b-1"));
    live("b-1");
    harness();
    for (const url of ["/list/", "/list/?q=a"]) {
      const settle = requested(url, "z");
      vi.advanceTimersByTime(150);
      expect(byId("b-1").innerHTML).toBe("<i>wait</i>");
      settle("error");
      expect(byId("b-1").innerHTML).toBe("<p>content</p> tail");
    }
  });

  it("starts a delay only for the zones that mark their reloads as loading", () => {
    reloading(ready("b-1"));
    document.body.insertAdjacentHTML(
      "beforeend",
      '<section data-next-zone="plain"></section>',
    );
    harness();
    requested("/list/", "plain,list-more");
    expect(vi.getTimerCount()).toBe(0);
    requested("/list/", "plain,z,list-more");
    expect(vi.getTimerCount()).toBe(1);
  });

  it.each(["append", "prepend"])("keeps the rows a slow %s adds to", (merge) => {
    const zone = reloading("<p>row</p>" + ready("b-1"));
    live("b-1");
    document.body.insertAdjacentHTML("beforeend", stashed("z", "<i>skeleton</i>"));
    const before = zone.innerHTML;
    harness();
    const settle = requested("/list/?page=2", "z,z-more", merge);
    vi.advanceTimersByTime(1000);
    expect(zone.innerHTML).toBe(before);
    settle();
    expect(zone.innerHTML).toBe(before);
    requested("/list/?q=a", "z");
    vi.advanceTimersByTime(150);
    expect(zone.innerHTML).toBe("<i>skeleton</i>");
  });

  it("shows loading content for a filter sent while a batch loads", () => {
    const zone = reloading("<p>row</p>");
    document.body.insertAdjacentHTML("beforeend", stashed("z", "<i>skeleton</i>"));
    harness();
    requested("/list/?page=2", "z,z-more", "append");
    requested("/list/?q=a", "z");
    vi.advanceTimersByTime(150);
    expect(zone.innerHTML).toBe("<i>skeleton</i>");
  });

  it("shows nothing over what another answer filled while the delay ran", () => {
    const zone = reloading("<p>old</p>");
    document.body.insertAdjacentHTML("beforeend", stashed("z", "<i>skeleton</i>"));
    harness();
    const release = markBusy([zone]);
    const intent = { zone: "z,slow" };
    emit("partial:before-request", { url: "/list/", intent, targets: [zone] });
    zone.innerHTML = "<p>new</p>";
    release();
    vi.advanceTimersByTime(150);
    expect(zone.innerHTML).toBe("<p>new</p>");
  });

  it("stops the pending delays when the runtime resets", () => {
    reloading(ready("b-1"));
    live("b-1");
    harness();
    requested("/list/", "z");
    controller.abort();
    vi.advanceTimersByTime(1000);
    expect(byId("b-1").innerHTML).toBe("<p>content</p> tail");
  });

  it.each(["", "multiple"])("swaps one whose %s select names no option", (kind) => {
    const options = "<option>a</option><option>b</option>";
    reloading(ready("b-1", "", `<select ${kind}>${options}</select>`));
    live("b-1");
    harness();
    requested("/list/", "z");
    vi.advanceTimersByTime(150);
    expect(byId("b-1").innerHTML).toBe("<i>wait</i>");
  });

  it("ignores requests for no zone, an unknown zone, or a zone that keeps content", () => {
    const keep = '<section data-next-zone="keep" data-next-reload="keep">';
    document.body.innerHTML = keep + ready("b-1") + "</section>";
    live("b-1");
    harness();
    requested("/list/");
    requested("/list/", "missing");
    const settle = requested("/list/", "keep");
    vi.advanceTimersByTime(1000);
    expect(byId("b-1").innerHTML).toBe("<p>content</p> tail");
    settle();
    expect(byId("b-1").innerHTML).toBe("<p>content</p> tail");
  });
});

describe("a layer waiting for its answer", () => {
  const SKELETON = '<p class="bone">loading</p>';

  function page(markup = `<template data-next-layer="sheet">${SKELETON}</template>`): {
    opener: HTMLElement;
    root: HTMLElement;
    h: ReturnType<typeof harness>;
  } {
    document.body.innerHTML =
      `${markup}<a id="o" href="/m/" data-next-layer="sheet">M</a>` +
      '<dialog data-next-dialog="layer:1"><div id="r" data-next-zone="sheet"></div>' +
      "</dialog>";
    const h = harness();
    return { opener: byId("o"), root: byId("r"), h };
  }

  // Open a layer, its root busy until the returned call frees it.
  function opened(opener: Element | null, root: Element): () => void {
    const release = markBusy([root]);
    emit("partial:layer-opened", { opener, root });
    return release;
  }

  // Settle the request of a layer, which frees its root only after that.
  function answered(release: () => void, status = "ok"): void {
    emit("partial:settled", { zones: ["sheet"], boundaries: [], status });
    release();
    vi.advanceTimersByTime(0);
  }

  it("shows the loading UI of its zone once the delay passes", () => {
    const { opener, root } = page();
    opened(opener, root);
    vi.advanceTimersByTime(149);
    expect(root.innerHTML).toBe("");
    vi.advanceTimersByTime(1);
    expect(root.innerHTML).toBe(SKELETON);
    expect(root.getAttribute("aria-busy")).toBe("true");
  });

  it.each(["400ms", "0.4s"])("waits the delay of %s the opener names", (delay) => {
    const { opener, root } = page();
    opener.setAttribute("data-next-delay", delay);
    opened(opener, root);
    vi.advanceTimersByTime(399);
    expect(root.innerHTML).toBe("");
    vi.advanceTimersByTime(1);
    expect(root.innerHTML).toBe(SKELETON);
  });

  it("shows it for a layer the server opens, after the default delay", () => {
    const { root } = page();
    opened(null, root);
    vi.advanceTimersByTime(150);
    expect(root.innerHTML).toBe(SKELETON);
  });

  it("never flashes it once a fast answer filled or released the root", () => {
    const { opener, root } = page();
    const release = opened(opener, root);
    root.innerHTML = "<form>body</form>";
    vi.advanceTimersByTime(150);
    expect(root.innerHTML).toBe("<form>body</form>");
    root.innerHTML = "";
    release();
    opened(opener, root)();
    vi.advanceTimersByTime(150);
    expect(root.innerHTML).toBe("");
  });

  it("leaves the answer that replaced it in place", () => {
    const { opener, root } = page();
    const release = opened(opener, root);
    vi.advanceTimersByTime(150);
    root.innerHTML = "<form>body</form>";
    answered(release);
    expect(root.innerHTML).toBe("<form>body</form>");
  });

  it("takes the loading UI out ahead of the ops of the answer that fills the root", () => {
    const { opener, root, h } = page();
    const release = opened(opener, root);
    vi.advanceTimersByTime(150);
    expect(root.innerHTML).toBe(SKELETON);
    let seen = "?";
    h.answer([root], () => {
      seen = root.innerHTML;
      root.innerHTML = "<p>body</p>";
    });
    answered(release);
    expect(seen).toBe("");
    expect(root.innerHTML).toBe("<p>body</p>");
  });

  it("empties the root again when the answer fails", () => {
    const { opener, root } = page();
    const release = opened(opener, root);
    vi.advanceTimersByTime(150);
    expect(root.innerHTML).toBe(SKELETON);
    answered(release, "error");
    expect(root.innerHTML).toBe("");
  });

  it("shows nothing once the answer settles before the delay", () => {
    const { opener, root } = page();
    answered(opened(opener, root), "error");
    expect(vi.getTimerCount()).toBe(0);
    vi.advanceTimersByTime(150);
    expect(root.innerHTML).toBe("");
  });

  it("keeps the empty busy root of a zone without a loading UI", () => {
    const { opener, root } = page("");
    const release = opened(opener, root);
    vi.advanceTimersByTime(150);
    expect(root.innerHTML).toBe("");
    answered(release);
    expect(root.innerHTML).toBe("");
  });

  it("reads no reload stash of the same name", () => {
    const { opener, root } = page(stashed("sheet", "<p>reload</p>"));
    opened(opener, root);
    vi.advanceTimersByTime(150);
    expect(root.innerHTML).toBe("");
  });

  it("clears its timers when the runtime is torn down", () => {
    const { opener, root } = page();
    opened(opener, root);
    controller.abort();
    vi.advanceTimersByTime(150);
    expect(root.innerHTML).toBe("");
  });
});

describe("an empty layer", () => {
  it("shows no loading UI for a root that names no zone", () => {
    document.body.innerHTML =
      '<template data-next-layer="">x</template><div id="r"></div>';
    harness();
    markBusy([byId("r")]);
    emit("partial:layer-opened", { opener: null, root: byId("r") });
    vi.advanceTimersByTime(150);
    expect(byId("r").innerHTML).toBe("");
  });
});

describe("a zone that a pagination link adds rows to", () => {
  let runtime: Runtime;
  // Lets the answer of the batch land. A filter waits until it is aborted.
  let land: () => void;
  let aborted: boolean;

  beforeEach(() => {
    aborted = false;
    runtime = createPartial(
      {
        ...chunkModules,
        dispatch: () => undefined,
        mergeContext: () => undefined,
      },
      {
        document,
        navigate: () => undefined,
        fetch: (url, init) =>
          new Promise((resolve, reject) => {
            if (new URL(url).searchParams.has("q")) {
              init.signal!.addEventListener("abort", () => {
                aborted = true;
                reject(new DOMException("superseded", "AbortError"));
              });
              return;
            }
            const html = '<li data-next-key="2">2</li>';
            const response = patchesAt(url, [
              { op: "append", target: { zone: "feed" }, html },
            ]);
            land = () => resolve(response);
          }),
      },
    );
    createReload(runtime.kernel, { signal: controller.signal });
    document.body.innerHTML =
      stashed("feed", "<li>Loading</li>") +
      '<ul data-next-zone="feed" data-next-reload="loading">' +
      '<li data-next-key="1">1</li></ul>' +
      '<div data-next-zone="feed-more"><a href="/feed/?page=2" ' +
      'data-next-target="feed,feed-more" data-next-merge="append">More</a></div>';
    runtime.partial.ready();
  });

  afterEach(() => {
    runtime.partial._reset();
  });

  const rows = () =>
    [...document.querySelectorAll("ul > li")].map((li) => li.textContent);

  function filter(background = false): void {
    void runtime.partial.fetch({ url: "/feed/?q=a", zone: "feed", background });
  }

  async function batch(): Promise<void> {
    document.querySelector("a")!.click();
    await vi.advanceTimersByTimeAsync(0);
  }

  async function lands(): Promise<void> {
    land();
    await vi.advanceTimersByTimeAsync(0);
    expect(rows()).toEqual(["1", "2"]);
  }

  it("keeps its rows on the page until the slow batch lands under them", async () => {
    await batch();
    await vi.advanceTimersByTimeAsync(1000);
    expect(rows()).toEqual(["1"]);
    await lands();
  });

  it("keeps its rows as a batch takes over before the delay of a poll", async () => {
    filter(true);
    await vi.advanceTimersByTimeAsync(100);
    await batch();
    expect(aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(1000);
    expect(rows()).toEqual(["1"]);
    await lands();
  });

  it("puts its rows back as a batch takes over from a poll that shows", async () => {
    const [first] = document.querySelectorAll("ul > li");
    filter(true);
    await vi.advanceTimersByTimeAsync(150);
    expect(rows()).toEqual(["Loading"]);
    await batch();
    expect(aborted).toBe(true);
    expect(rows()).toEqual(["1"]);
    expect(document.querySelector("ul > li")).toBe(first);
    await vi.advanceTimersByTimeAsync(1000);
    expect(rows()).toEqual(["1"]);
    await lands();
  });

  it("keeps its rows as a poll it shares with another zone passes it by", async () => {
    document.body.insertAdjacentHTML("beforeend", '<p data-next-zone="stats"></p>');
    await batch();
    const lands = land;
    void runtime.partial.fetch({ url: "/feed/", zone: "stats,feed", background: true });
    await vi.advanceTimersByTimeAsync(1000);
    expect(rows()).toEqual(["1"]);
    lands();
    await vi.advanceTimersByTimeAsync(0);
    expect(rows()).toEqual(["1", "2"]);
  });

  it("keeps the loading content of a filter as the batch it took over lands", async () => {
    await batch();
    filter();
    await vi.advanceTimersByTimeAsync(150);
    expect(rows()).toEqual(["Loading"]);
    land();
    await vi.advanceTimersByTimeAsync(0);
    expect(aborted).toBe(false);
    expect(rows()).toEqual(["Loading"]);
  });
});

describe("a zone of the page under a layer of the same name", () => {
  let runtime: Runtime;
  // The answers held back until the test lets each one land, by the path they are for.
  let land: Map<string, () => void>;

  const RELOADING = 'data-next-reload="loading"';

  beforeEach(() => {
    land = new Map();
    runtime = createPartial(
      {
        ...chunkModules,
        dispatch: () => undefined,
        mergeContext: () => undefined,
      },
      {
        document,
        navigate: () => undefined,
        dialog: { open: () => () => undefined },
        fetch: (url) => {
          const { pathname } = new URL(url);
          const html = `<div data-next-zone="a" ${RELOADING}>${pathname}</div>`;
          const response = patchesAt(url, [
            { op: "morph", target: { zone: "a" }, html },
          ]);
          return new Promise((resolve) => land.set(pathname, () => resolve(response)));
        },
      },
    );
    createReload(runtime.kernel, { signal: controller.signal });
    document.body.innerHTML =
      stashed("a", "reloading") +
      '<template data-next-layer="a">opening</template>' +
      `<div data-next-zone="a" ${RELOADING}>old</div>`;
    runtime.partial.ready();
  });

  afterEach(() => {
    runtime.partial._reset();
    history.replaceState(null, "", "/");
  });

  const texts = () =>
    [...document.querySelectorAll('[data-next-zone="a"]')].map((el) => el.textContent);

  const answer = async (path: string): Promise<void> => {
    land.get(path)!();
    await vi.advanceTimersByTimeAsync(0);
  };

  function reload(): void {
    const from = document.querySelector("body > [data-next-zone]")!;
    void runtime.partial.fetch({ url: "/", zone: "a", from });
  }

  it("shows its skeleton alone as it reloads", async () => {
    const opening = runtime.partial.layers.open(null, "/item/", "a");
    await answer("/item/");
    await opening;
    reload();
    await vi.advanceTimersByTimeAsync(150);
    expect(texts()).toEqual(["reloading", "/item/"]);
    await answer("/");
    expect(texts()).toEqual(["/", "/item/"]);
  });

  it("keeps its skeleton as a batch loads in the layer", async () => {
    const opening = runtime.partial.layers.open(null, "/item/", "a");
    await answer("/item/");
    await opening;
    reload();
    await vi.advanceTimersByTimeAsync(150);
    const from = document.querySelector("dialog [data-next-zone]")!;
    const headers = { "X-Next-Merge": "append" };
    void runtime.partial.fetch({ url: "/item/?page=2", zone: "a", from, headers });
    await vi.advanceTimersByTimeAsync(150);
    expect(texts()).toEqual(["reloading", "/item/"]);
  });

  it("leaves the loading template of the layer up as its own reload lands", async () => {
    const opening = runtime.partial.layers.open(null, "/item/", "a");
    reload();
    await vi.advanceTimersByTimeAsync(150);
    expect(texts()).toEqual(["reloading", "opening"]);
    await answer("/");
    expect(texts()).toEqual(["/", "opening"]);
    await answer("/item/");
    await opening;
    expect(texts()).toEqual(["/", "/item/"]);
  });

  describe("and the skeleton of that layer over a form", () => {
    async function waiting(): Promise<Element> {
      const opening = runtime.partial.layers.open(null, "/item/", "a");
      await answer("/item/");
      await opening;
      const dialog = document.querySelector("dialog")!;
      const from = dialog.querySelector("[data-next-zone]")!;
      from.innerHTML = '<form data-next-action="u">typed</form>';
      void runtime.partial.fetch({ url: "/item/", zone: "a", from });
      await vi.advanceTimersByTimeAsync(150);
      return dialog;
    }

    it("lets an answer find the form that waits", async () => {
      const page = await waiting();
      expect(texts()).toEqual(["old", "reloading"]);
      const html = '<form data-next-action="u">required</form>';
      runtime.partial.apply(
        {
          version: "",
          ops: [{ op: "morph", target: { form: "u" }, html }],
          assets: [],
          form: null,
        },
        { page },
      );
      expect(document.querySelector("form")!.textContent).toBe("required");
    });

    it("announces the form once as the layer closes", async () => {
      const page = await waiting();
      const removed: Event["target"][] = [];
      const { signal } = controller;
      const record = ({ target }: Event) => removed.push(target);
      for (const el of [document, document.querySelector("form")!])
        el.addEventListener("next:removed", record, { signal });
      runtime.partial.layers.close({ dismiss: true });
      await vi.advanceTimersByTimeAsync(0);
      expect(removed).toEqual([page]);
      expect(document.querySelector("form")).toBeNull();
    });
  });
});
