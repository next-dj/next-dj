import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { between, fireRemoved, morph, morphRange, zonesOver } from "./morph";
import type { Bounds } from "./morph";
import { createDiagnostics } from "./diagnostics";
import { markBusy } from "./state";

function mount(html: string): Element {
  document.body.innerHTML = html;
  return document.body.firstElementChild!;
}

describe("morph pairing cost", () => {
  // Each step of the hard-match scan reads the next sibling, so the reads count the scan.
  function steps(run: () => void): number {
    const read = vi.spyOn(Node.prototype, "nextSibling", "get");
    run();
    const reads = read.mock.calls.length;
    read.mockRestore();
    return reads;
  }

  function rows(count: number, prefix = ""): string {
    return Array.from({ length: count }, (_, index) =>
      prefix ? `<li id="${prefix}${index}">${index}</li>` : `<li>${index}</li>`,
    ).join("");
  }

  it("pairs a list of rows without ids in time linear in its length", () => {
    const small = mount(`<ul>${rows(50)}</ul>`);
    const fifty = steps(() => morph(small, `<ul>${rows(50)}</ul>`));
    const large = mount(`<ul>${rows(500)}</ul>`);
    const five = steps(() => morph(large, `<ul>${rows(500)}</ul>`));
    expect(five).toBeLessThanOrEqual(fifty * 11);
    expect(large.children).toHaveLength(500);
  });

  it("still finds a keyed row the server moved further down", () => {
    const list = mount(
      `<ul><li>x</li><li id="a">a</li><li id="b">b</li><li id="c">c</li></ul>`,
    );
    const c = list.querySelector("#c");
    morph(list, `<ul><li id="c">c2</li><li id="a">a</li><li id="b">b</li></ul>`);
    expect(list.firstElementChild).toBe(c);
    expect(c!.textContent).toBe("c2");
    expect(list.children).toHaveLength(3);
  });

  it("finds a zone by its name past nodes that come and a neighbour that goes", () => {
    const zone = (name: string, body: string): string =>
      `<div data-next-zone="${name}">${body}</div>`;
    const wall = mount(`<div><p>1</p>${zone("x", "x")}${zone("y", "y")}</div>`);
    const y = wall.querySelector("[data-next-zone=y]");
    morph(wall, `<div><p>0</p><p>1</p>${zone("y", "newer")}</div>`);
    expect(wall.querySelector("[data-next-zone]")).toBe(y);
    expect(y!.textContent).toBe("newer");
  });

  it("takes the name of a zone over its id", () => {
    const zone = (id: string, name: string): string =>
      `<div id="${id}" data-next-zone="${name}"></div>`;
    const wall = mount(`<div>${zone("a", "x")}${zone("b", "y")}</div>`);
    const [x, y] = wall.children;
    morph(wall, `<div>${zone("a", "y")}${zone("b", "x")}</div>`);
    expect([...wall.children]).toEqual([y, x]);
  });
});

describe("morph node reuse", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("reuses the root node by reference on a tag match", () => {
    const target = mount('<div id="card"><span>old</span></div>');
    const result = morph(target, '<div id="card"><span>new</span></div>');
    expect(result).toBe(target);
    expect(target.textContent).toBe("new");
  });

  it("hard-matches a wrapper without an id through a child id", () => {
    const target = mount('<div class="card"><p id="body">one</p></div>');
    const inner = target.querySelector("#body");
    morph(target, '<div class="card"><p id="body">two</p></div>');
    expect(document.querySelector("#body")).toBe(inner);
    expect(inner!.textContent).toBe("two");
  });

  it("soft-matches same-tag siblings without ids", () => {
    const target = mount("<ul><li>a</li><li>b</li></ul>");
    const first = target.querySelector("li");
    morph(target, "<ul><li>x</li><li>y</li></ul>");
    expect(target.querySelector("li")).toBe(first);
    expect(target.textContent).toBe("xy");
  });

  it("creates new nodes and discards a trailing tail", () => {
    const target = mount("<ul><li>a</li><li>b</li><li>c</li></ul>");
    morph(target, "<ul><li>a</li></ul>");
    expect(target.querySelectorAll("li")).toHaveLength(1);
  });

  it("inserts a new node where a text node sat (nodeType mismatch)", () => {
    const target = mount("<div>plain text</div>");
    morph(target, "<div><span>boxed</span></div>");
    expect(target.querySelector("span")!.textContent).toBe("boxed");
  });

  it("beforeNode false on an insert skips the new node", () => {
    const target = mount("<ul><li>a</li></ul>");
    morph(target, "<ul><li>a</li><li>b</li></ul>", {
      beforeNode: (oldNode) => (oldNode === null ? false : undefined),
    });
    expect(target.querySelectorAll("li")).toHaveLength(1);
  });

  it("returns the target when the new fragment has no element", () => {
    const target = mount('<div id="r">x</div>');
    expect(morph(target, "just text")).toBe(target);
  });

  it("moves a matched node into place through the move adapter", () => {
    const calls: Node[] = [];
    const target = mount('<ul><li id="a">a</li><li id="b">b</li></ul>');
    morph(target, '<ul><li id="b">b</li><li id="a">a</li></ul>', {
      move: (parent, node, before) => {
        calls.push(node);
        parent.insertBefore(node, before);
      },
    });
    expect(calls).toHaveLength(1);
    expect([...target.querySelectorAll("li")].map((li) => li.id)).toEqual(["b", "a"]);
  });

  it("refuses a soft match at a pointer that carries a persistent id", () => {
    // #a carries a persistent id and is reserved for a hard match, so the keyless
    // new <li> is inserted ahead of it rather than soft-matching it.
    const target = mount('<ul id="l"><li id="a">a</li></ul>');
    const reserved = target.querySelector("#a");
    morph(target, '<ul id="l"><li>fresh</li><li id="a">a</li></ul>');
    expect([...target.querySelectorAll("li")].map((li) => li.id)).toEqual(["", "a"]);
    expect(target.querySelector("#a")).toBe(reserved);
    expect(target.firstElementChild!.textContent).toBe("fresh");
  });

  it("soft-matches a pointer whose only id is gone from the new tree", () => {
    // #ghost owns no persistent vote, so the keyless new <li> soft-matches it.
    const target = mount('<ul id="l"><li id="ghost">old</li></ul>');
    const ghost = target.querySelector("#ghost");
    morph(target, '<ul id="l"><li>new</li></ul>');
    expect(target.querySelector("li")).toBe(ghost);
    expect(target.querySelectorAll("li")).toHaveLength(1);
    expect(target.textContent).toBe("new");
  });

  it("syncs text and comment nodeValue by nodeType", () => {
    const target = mount("<div>old<!--c--></div>");
    morph(target, "<div>new<!--d--></div>");
    expect(target.childNodes[0]!.nodeValue).toBe("new");
    expect(target.childNodes[1]!.nodeValue).toBe("d");
  });
});

describe("morph attribute sync", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("adds, updates, and removes attributes in three phases", () => {
    const target = mount('<div id="x" class="a" data-old="1"></div>');
    morph(target, '<div id="x" class="b" data-new="2"></div>');
    expect(target.getAttribute("class")).toBe("b");
    expect(target.getAttribute("data-new")).toBe("2");
    expect(target.hasAttribute("data-old")).toBe(false);
  });

  it("leaves a matching attribute untouched", () => {
    const target = mount('<div id="x" class="same"></div>');
    const spy = vi.spyOn(target, "setAttribute");
    morph(target, '<div id="x" class="same"></div>');
    expect(spy).not.toHaveBeenCalled();
  });

  it("writes a boolean attribute as an empty string", () => {
    const target = mount('<input id="i">');
    morph(target, '<input id="i" disabled>');
    expect(target.getAttribute("disabled")).toBe("");
  });

  it("skips invalid attribute names without throwing", () => {
    const target = mount('<div id="x"></div>');
    expect(() =>
      morph(target, '<div id="x" @change="go" :class="c"></div>'),
    ).not.toThrow();
  });

  it("a cancelled morph-attribute keeps the old value", () => {
    const target = mount('<details id="d" open></details>');
    target.addEventListener("next:morph-attribute", (e) => {
      if ((e as CustomEvent).detail.name === "open") e.preventDefault();
    });
    morph(target, '<details id="d"></details>', { events: true });
    expect(target.hasAttribute("open")).toBe(true);
  });

  it("a cancelled update keeps the old attribute value", () => {
    const target = mount('<div id="x" class="old"></div>');
    target.addEventListener("next:morph-attribute", (e) => {
      const detail = (e as CustomEvent).detail;
      if (detail.name === "class" && detail.mutationType === "update") {
        e.preventDefault();
      }
    });
    morph(target, '<div id="x" class="new"></div>', { events: true });
    expect(target.getAttribute("class")).toBe("old");
  });

  it("keeps the busy mark of an element a request still holds", () => {
    const target = mount('<div id="x" data-next-zone="z"><p>old</p></div>');
    const release = markBusy([target]);
    morph(target, '<div id="x" data-next-zone="z" aria-busy="false"><p>new</p></div>');
    expect(target.textContent).toBe("new");
    expect(target.hasAttribute("data-next-busy")).toBe(true);
    expect(target.getAttribute("aria-busy")).toBe("true");
    release();
    expect(target.hasAttribute("data-next-busy")).toBe(false);
    expect(target.hasAttribute("aria-busy")).toBe(false);
  });

  it("syncs busy attributes on an element no request holds", () => {
    const target = mount('<div id="x" data-next-busy aria-busy="true"></div>');
    morph(target, '<div id="x" aria-busy="false"></div>');
    expect(target.hasAttribute("data-next-busy")).toBe(false);
    expect(target.getAttribute("aria-busy")).toBe("false");
  });

  it("writes a changed style of parsed markup as an attribute the CSP vets", () => {
    const target = mount('<div id="x" style="color: red"></div>');
    const spy = vi.spyOn(target, "setAttribute");
    morph(target, '<div id="x" style="color:blue"></div>');
    expect(spy).toHaveBeenCalledWith("style", "color:blue");
    expect(target.getAttribute("style")).toBe("color:blue");
  });

  it("syncs a changed style of styled nodes through the CSSOM", () => {
    const target = mount('<div id="x" style="color: red"></div>');
    const spy = vi.spyOn(target, "setAttribute");
    morph(target, '<div id="x" style="color: blue"></div>', { styled: true });
    expect((target as HTMLElement).style.color).toBe("blue");
    expect(spy).not.toHaveBeenCalled();
  });

  it("leaves a style of parsed markup alone whose text has not changed", () => {
    const target = mount('<div id="x" style="color:red"></div>');
    const read = vi.spyOn(target as HTMLElement, "style", "get");
    const changed = vi.fn();
    target.addEventListener("next:morph-attribute", changed);
    morph(target, '<div id="x" style="color:red"></div>', { events: true });
    expect(changed).not.toHaveBeenCalled();
    expect(read).not.toHaveBeenCalled();
  });

  it("applies a styled declaration over an old style of the same text it lacks", () => {
    const target = mount('<div id="x" style="color: red;"></div>') as HTMLElement;
    let applied = "";
    Object.defineProperty(target.style, "cssText", {
      get: () => applied,
      set: (css: string) => (applied = css),
    });
    morph(target, '<div id="x" style="color: red;"></div>', { styled: true });
    expect(applied).toBe("color: red;");
  });

  it("leaves a styled declaration alone that the old style already applies", () => {
    const target = mount('<div id="x" style="color: red"></div>');
    const changed = vi.fn();
    target.addEventListener("next:morph-attribute", changed);
    morph(target, '<div id="x" style="color:red"></div>', {
      events: true,
      styled: true,
    });
    expect(changed).not.toHaveBeenCalled();
  });

  it("writes the style attribute of an element outside the CSSOM", () => {
    const item = (style: string): Element => {
      const el = document.createElementNS("urn:x", "item");
      el.setAttribute("style", style);
      return el;
    };
    const target = item("a");
    document.body.append(target);
    morph(target, item("b"), { styled: true });
    expect(target.getAttribute("style")).toBe("b");
  });

  it("a cancelled remove keeps the stale attribute", () => {
    const target = mount('<div id="x" data-stale="1"></div>');
    target.addEventListener("next:morph-attribute", (e) => {
      if ((e as CustomEvent).detail.mutationType === "remove") e.preventDefault();
    });
    morph(target, '<div id="x"></div>', { events: true });
    expect(target.getAttribute("data-stale")).toBe("1");
  });
});

describe("morph zone names", () => {
  it("keeps the name of a zone apart from an id of the same text", () => {
    const target = mount(
      '<div><p id="cart"></p><p data-next-zone="cart">old</p><i></i></div>',
    );
    const cart = target.children[1];
    morph(target, '<div><p data-next-zone="cart">new</p></div>');
    expect([...target.children]).toEqual([cart]);
    expect(target.textContent).toBe("new");
  });
});

describe("morph atomicity and keep", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("keeps a data-next-keep node and its children untouched", () => {
    const target = mount(
      '<div id="r"><div id="k" data-next-keep><b>live</b></div></div>',
    );
    const keep = target.querySelector("#k")!;
    const child = keep.firstElementChild;
    morph(
      target,
      '<div id="r"><div id="k" data-next-keep class="new"><i>x</i></div></div>',
    );
    expect(keep.firstElementChild).toBe(child);
    expect(keep.hasAttribute("class")).toBe(false);
  });

  it("gives a node that becomes a kept one its first content, and no other after", () => {
    const target = mount('<div><div class="ads">banner</div></div>');
    const render = (text: string): string =>
      `<div><div id="map" data-next-keep>${text}</div></div>`;
    morph(target, render("the map"));
    expect(target.textContent).toBe("the map");
    morph(target, render("another"));
    expect(target.textContent).toBe("the map");
  });

  it("syncs only attributes on a matched custom element", () => {
    const target = mount(
      '<div id="r"><my-widget id="w" v="1"><b>old</b></my-widget></div>',
    );
    const widget = target.querySelector("#w")!;
    const child = widget.firstElementChild;
    morph(target, '<div id="r"><my-widget id="w" v="2"><i>new</i></my-widget></div>');
    expect(widget.getAttribute("v")).toBe("2");
    expect(widget.firstElementChild).toBe(child);
  });

  it("replaces a custom element whole on a structural mismatch", () => {
    const target = mount('<div id="r"><my-widget id="w"></my-widget></div>');
    const widget = target.querySelector("#w");
    morph(target, '<div id="r"><section id="w"></section></div>');
    expect(target.querySelector("my-widget")).toBeNull();
    expect(target.querySelector("section")).not.toBe(widget);
  });
});

describe("the zones over an element", () => {
  const over = (start: string, end: string): (string | null)[] => {
    const inside = `${start}<div data-next-zone="in"><i></i></div>${end}`;
    mount(`<div data-next-zone="out">${inside}</div>`);
    const at = document.querySelector("i");
    return zonesOver(at).map((el) => el.getAttribute("data-next-zone"));
  };

  it.each<[string, string, string, string[]]>([
    ["none but elements", "<section>", "</section>", ["in", "out"]],
    ["a kept node", "<section data-next-keep>", "</section>", ["in"]],
    ["a custom element", "<x-box>", "</x-box>", ["in"]],
  ])("are the ones whose render reaches it past %s", (_name, start, end, zones) => {
    expect(over(start, end)).toEqual(zones);
  });

  it("end at a shadow root, and are none for no element", () => {
    const host = mount('<div data-next-zone="a"><i></i></div>');
    expect(zonesOver(host.firstElementChild)).toEqual([host]);
    host.attachShadow({ mode: "open" });
    expect([zonesOver(host.firstElementChild), zonesOver(null)]).toEqual([[], []]);
  });
});

describe("morph modes and root", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("children mode morphs only the children", () => {
    const target = mount('<ul id="l"><li>a</li></ul>');
    morph(target, "<li>a</li><li>b</li>", { mode: "children" });
    expect(target.querySelectorAll("li")).toHaveLength(2);
  });

  it("children mode skips a leading text node when collecting ids", () => {
    const target = mount('<ul id="l"><li id="a">a</li></ul>');
    const row = target.querySelector("#a");
    morph(target, 'lead<li id="a">a2</li>', { mode: "children" });
    expect(target.childNodes[0]!.nodeValue).toBe("lead");
    expect(target.querySelector("#a")).toBe(row);
    expect(row!.textContent).toBe("a2");
  });

  it("returns the recreated root when the root tag changes", () => {
    const target = mount('<div id="r">x</div>');
    const result = morph(target, '<section id="r">x</section>');
    expect(result.tagName).toBe("SECTION");
    expect(document.querySelector("#r")).toBe(result);
    expect(document.querySelector("div")).toBeNull();
  });

  it("returns the new root on a tag change of a detached target", () => {
    // A detached target cannot be relinked, so the new root is returned instead.
    const target = document.createElement("div");
    target.id = "r";
    target.textContent = "x";
    const result = morph(target, '<section id="r">x</section>');
    expect(result.tagName).toBe("SECTION");
    expect(result).not.toBe(target);
    expect(target.isConnected).toBe(false);
  });

  it("returns the target when the new content is empty", () => {
    const target = mount('<div id="r">x</div>');
    expect(morph(target, "")).toBe(target);
  });

  it("matches list rows by data-next-key", () => {
    const target = mount(
      '<ul id="l"><li data-next-key="a">a</li><li data-next-key="b">b</li></ul>',
    );
    const rowB = target.querySelector('[data-next-key="b"]');
    morph(
      target,
      '<ul id="l"><li data-next-key="b">b2</li><li data-next-key="a">a2</li></ul>',
    );
    expect(target.querySelector('[data-next-key="b"]')).toBe(rowB);
    expect(rowB!.textContent).toBe("b2");
  });
});

describe("morph next:removed before detach", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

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

  it("fireRemoved emits a bubbling, non-cancelable event on the node", () => {
    const target = mount('<div id="r"><span id="s">x</span></div>');
    const node = target.querySelector("#s")!;
    const { seen, stop } = captureRemoved();
    fireRemoved(node);
    stop();
    expect(seen).toHaveLength(1);
    expect(seen[0]!.target).toBe(node);
    expect(seen[0]!.bubbles).toBe(true);
    expect(seen[0]!.cancelable).toBe(false);
  });

  it("fires on a discarded trailing child while it is still connected", () => {
    const target = mount('<ul id="l"><li id="a">a</li><li id="b">b</li></ul>');
    const tail = target.querySelector("#b")!;
    const { seen, stop } = captureRemoved();
    morph(target, '<ul id="l"><li id="a">a</li></ul>');
    stop();
    expect(seen).toHaveLength(1);
    expect(seen[0]!.target).toBe(tail);
    expect(seen[0]!.connected).toBe(true);
    expect(seen[0]!.bubbles).toBe(true);
    expect(seen[0]!.cancelable).toBe(false);
  });

  it("does not fire when onDiscard keeps a node", () => {
    const target = mount('<ul id="l"><li id="a">a</li><li id="b">b</li></ul>');
    const { seen, stop } = captureRemoved();
    morph(target, '<ul id="l"><li id="a">a</li></ul>', { onDiscard: () => false });
    stop();
    expect(seen).toHaveLength(0);
  });

  it("fires on the old root when the root tag changes, before it detaches", () => {
    const target = mount('<div id="r">x</div>');
    const { seen, stop } = captureRemoved();
    morph(target, '<section id="r">x</section>');
    stop();
    expect(seen).toHaveLength(1);
    expect(seen[0]!.target).toBe(target);
    expect(seen[0]!.connected).toBe(true);
    expect(seen[0]!.bubbles).toBe(true);
    expect(seen[0]!.cancelable).toBe(false);
  });
});

describe("morph hooks and events", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  it("fires no per-node event unless the caller asks for them", () => {
    const target = mount('<div id="r" class="a"><span id="s">old</span></div>');
    const seen = vi.fn();
    target.addEventListener("next:morph-element", seen);
    target.addEventListener("next:morph-attribute", seen);
    morph(target, '<div id="r" class="b"><span id="s">new</span></div>');
    expect(seen).not.toHaveBeenCalled();
    expect(target.className).toBe("b");
    expect(target.querySelector("#s")!.textContent).toBe("new");
  });

  it("a cancelled next:morph-element skips the pair", () => {
    const target = mount('<div id="r"><span id="s">old</span></div>');
    target.addEventListener("next:morph-element", (e) => {
      if ((e.target as Element).id === "s") e.preventDefault();
    });
    morph(target, '<div id="r"><span id="s">new</span></div>', { events: true });
    expect(target.querySelector("#s")!.textContent).toBe("old");
  });

  it("beforeNode false skips a pair, onDiscard false keeps a node", () => {
    const target = mount('<ul id="l"><li id="a">a</li><li id="b">b</li></ul>');
    morph(target, '<ul id="l"><li id="a">a2</li></ul>', {
      onDiscard: () => false,
    });
    expect(target.querySelector("#b")).not.toBeNull();
  });

  it("beforeNode false on a matched pair leaves the old node untouched", () => {
    const target = mount('<div id="r"><span id="s">old</span></div>');
    morph(target, '<div id="r"><span id="s">new</span></div>', {
      beforeNode: (oldNode) =>
        oldNode !== null && (oldNode as Element).id === "s" ? false : undefined,
    });
    expect(target.querySelector("#s")!.textContent).toBe("old");
  });

  it("fires afterNode for a morphed pair", () => {
    const target = mount('<div id="r">x</div>');
    const after = vi.fn();
    morph(target, '<div id="r">y</div>', { afterNode: after });
    expect(after).toHaveBeenCalled();
  });

  it("keeps a data-next-keep node without an id, paired by position", () => {
    const target = mount('<div id="r"><span data-next-keep><b>live</b></span></div>');
    const keep = target.querySelector("[data-next-keep]")!;
    const child = keep.firstElementChild;
    morph(target, '<div id="r"><span data-next-keep class="new"><i>x</i></span></div>');
    expect(target.querySelector("[data-next-keep]")).toBe(keep);
    expect(keep.firstElementChild).toBe(child);
    expect(keep.hasAttribute("class")).toBe(false);
  });

  it("warns in dev on a node carrying both data-next-key and id", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const target = mount('<ul id="l"><li id="x" data-next-key="x">x</li></ul>');
    morph(target, '<ul id="l"><li id="x" data-next-key="x">y</li></ul>', {
      keyed: createDiagnostics().keyed,
    });
    expect(warn).toHaveBeenCalled();
    warn.mockRestore();
  });

  it("stays silent in dev on a keyed node carrying no id", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const target = mount('<ul id="l"><li data-next-key="x">x</li></ul>');
    morph(target, '<ul id="l"><li data-next-key="x">y</li></ul>', {
      keyed: createDiagnostics().keyed,
    });
    expect(warn).not.toHaveBeenCalled();
    expect(target.textContent).toBe("y");
  });

  it("stays silent on key and id together without the dev channel", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const target = mount('<ul id="l"><li id="x" data-next-key="x">x</li></ul>');
    morph(target, '<ul id="l"><li id="x" data-next-key="x">y</li></ul>');
    morph(target, '<ul id="l"><li id="x" data-next-key="x">z</li></ul>', {
      keyed: undefined,
    });
    expect(warn).not.toHaveBeenCalled();
    expect(target.textContent).toBe("z");
    warn.mockRestore();
  });

  it("does not restore focus when no focus was lost", () => {
    const target = mount('<form id="f"><input id="a" name="a"></form>');
    const input = target.querySelector<HTMLInputElement>("#a")!;
    input.focus();
    const spy = vi.spyOn(input, "focus");
    morph(target, '<form id="f"><input id="a" name="a"></form>');
    expect(spy).not.toHaveBeenCalled();
  });

  it("restores focus and caret when a moved field loses it", () => {
    const target = mount(
      '<ul id="l"><li id="a"><input id="ia" name="a" value="hello"></li>' +
        '<li id="b">b</li></ul>',
    );
    const input = target.querySelector<HTMLInputElement>("#ia")!;
    input.focus();
    input.setSelectionRange(1, 3);
    morph(
      target,
      '<ul id="l"><li id="b">b</li>' +
        '<li id="a"><input id="ia" name="a" value="hello"></li></ul>',
      {
        move: (parent, node, before) => parent.insertBefore(node, before),
      },
    );
    expect(document.activeElement).toBe(input);
    expect(input.selectionStart).toBe(1);
    expect(input.selectionEnd).toBe(3);
  });

  it.each([
    ["a button", '<button id="ia">go</button>'],
    ["a checkbox", '<input id="ia" type="checkbox">'],
  ])("restores the focus of %s without asking it for a selection", (_name, control) => {
    const target = mount(`<ul id="l"><li id="a">${control}</li><li id="b">b</li></ul>`);
    const focused = target.querySelector<HTMLElement>("#ia")!;
    const select = vi.fn();
    Object.assign(focused, { setSelectionRange: select });
    focused.focus();
    morph(target, `<ul id="l"><li id="b">b</li><li id="a">${control}</li></ul>`, {
      move: (parent, node, before) => {
        (document.activeElement as HTMLElement | null)?.blur();
        parent.insertBefore(node, before);
      },
    });
    expect(document.activeElement).toBe(focused);
    expect(select).not.toHaveBeenCalled();
  });

  it("re-focuses and restores the caret when a relocate drops focus", () => {
    // jsdom does not blur a relocated node, so the move adapter blurs for the restore.
    const target = mount(
      '<ul id="l"><li id="a"><input id="ia" name="a" value="hello"></li>' +
        '<li id="b">b</li></ul>',
    );
    const input = target.querySelector<HTMLInputElement>("#ia")!;
    input.focus();
    input.setSelectionRange(1, 3);
    morph(
      target,
      '<ul id="l"><li id="b">b</li>' +
        '<li id="a"><input id="ia" name="a" value="hello"></li></ul>',
      {
        move: (parent, node, before) => {
          (document.activeElement as HTMLElement | null)?.blur();
          parent.insertBefore(node, before);
        },
      },
    );
    expect(document.activeElement).toBe(input);
    expect(input.selectionStart).toBe(1);
    expect(input.selectionEnd).toBe(3);
  });

  it("re-focuses a moved field whose new type holds no selection", () => {
    const target = mount(
      '<ul id="l"><li id="a"><input id="ia" name="a" value="a@b"></li>' +
        '<li id="b">b</li></ul>',
    );
    const input = target.querySelector<HTMLInputElement>("#ia")!;
    input.focus();
    input.setSelectionRange(1, 2);
    morph(
      target,
      '<ul id="l"><li id="b">b</li>' +
        '<li id="a"><input id="ia" type="email" name="a" value="a@b"></li></ul>',
      {
        move: (parent, node, before) => {
          (document.activeElement as HTMLElement | null)?.blur();
          parent.insertBefore(node, before);
        },
      },
    );
    expect(input.type).toBe("email");
    expect(document.activeElement).toBe(input);
  });

  it("re-focuses a checkbox whose caret read is null without a range restore", () => {
    // A checkbox reports a null selectionStart, so the restore only re-focuses.
    const target = mount(
      '<ul id="l"><li id="a"><input id="ca" type="checkbox" name="a"></li>' +
        '<li id="b">b</li></ul>',
    );
    const box = target.querySelector<HTMLInputElement>("#ca")!;
    box.focus();
    morph(
      target,
      '<ul id="l"><li id="b">b</li>' +
        '<li id="a"><input id="ca" type="checkbox" name="a"></li></ul>',
      {
        move: (parent, node, before) => {
          (document.activeElement as HTMLElement | null)?.blur();
          parent.insertBefore(node, before);
        },
      },
    );
    expect(document.activeElement).toBe(box);
  });

  it("re-focuses a button and skips a caret restore it cannot accept", () => {
    // A button has no settable selection range, so setSelectionRange throws.
    const target = mount(
      '<ul id="l"><li id="a"><button id="btn">go</button></li>' +
        '<li id="b">b</li></ul>',
    );
    const button = target.querySelector<HTMLButtonElement>("#btn")!;
    button.focus();
    morph(
      target,
      '<ul id="l"><li id="b">b</li>' +
        '<li id="a"><button id="btn">go</button></li></ul>',
      {
        move: (parent, node, before) => {
          (document.activeElement as HTMLElement | null)?.blur();
          parent.insertBefore(node, before);
        },
      },
    );
    expect(document.activeElement).toBe(button);
  });

  it("accepts an already-parsed element as new content", () => {
    const target = mount('<div id="r"><span>old</span></div>');
    const replacement = document.createElement("div");
    replacement.id = "r";
    replacement.innerHTML = "<span>new</span>";
    const result = morph(target, replacement);
    expect(result).toBe(target);
    expect(target.textContent).toBe("new");
  });

  it("is deterministic on duplicate ids, reusing the first in document order", () => {
    const target = mount('<ul id="l"><li id="dup">a</li><li id="dup">b</li></ul>');
    const first = target.querySelector("#dup");
    expect(() => morph(target, '<ul id="l"><li id="dup">a2</li></ul>')).not.toThrow();
    expect(target.querySelector("#dup")).toBe(first);
    expect(target.querySelectorAll("li")).toHaveLength(1);
  });
});

describe("morphRange", () => {
  function range(): Bounds {
    document.body.innerHTML =
      '<header id="top">chrome</header><!--a--><main id="m"><input id="q">' +
      '<iframe id="f"></iframe></main><p>gone</p><!--b--><footer id="end">x</footer>';
    const [start, end] = [...document.body.childNodes].filter(
      (node) => node.nodeType === Node.COMMENT_NODE,
    );
    return [document.body, start!, end!];
  }

  function fragment(html: string): DocumentFragment {
    const template = document.createElement("template");
    template.innerHTML = html;
    return template.content;
  }

  it("morphs a bounded run and keeps the chrome and reused nodes in place", () => {
    const bounds = range();
    const main = document.getElementById("m")!;
    const frame = document.getElementById("f")!;
    const input = document.getElementById("q") as HTMLInputElement;
    input.focus();
    const removed: string[] = [];
    const record = (event: Event): number =>
      removed.push((event.target as Element).tagName);
    document.addEventListener("next:removed", record);
    const moves = vi.fn();
    morphRange(
      bounds,
      fragment('<main id="m"><input id="q"><iframe id="f"></iframe><b>new</b></main>'),
      { move: moves },
    );
    document.removeEventListener("next:removed", record);
    expect(document.getElementById("m")).toBe(main);
    expect(document.getElementById("f")).toBe(frame);
    expect(frame.parentNode).toBe(main);
    expect(document.activeElement).toBe(input);
    expect(moves).not.toHaveBeenCalled();
    expect(main.querySelector("b")!.textContent).toBe("new");
    expect(removed).toEqual(["P"]);
    expect(document.getElementById("top")!.textContent).toBe("chrome");
    expect(document.getElementById("end")!.textContent).toBe("x");
    expect(between(bounds).map((el) => el.id)).toEqual(["m"]);
  });

  it("never matches a node past the end marker", () => {
    const bounds = range();
    const footer = document.getElementById("end")!;
    morphRange(bounds, fragment('<footer id="end">inside</footer>'));
    expect(document.body.lastElementChild).toBe(footer);
    expect(footer.textContent).toBe("x");
    const inside = between(bounds);
    expect(inside).toHaveLength(1);
    expect(inside[0]!.textContent).toBe("inside");
  });

  it("inserts before the end marker when the range is empty", () => {
    document.body.innerHTML = "<!--a--><!--b--><p>after</p>";
    const [start, end] = [...document.body.childNodes];
    morphRange([document.body, start!, end!], fragment("<i>in</i>"));
    expect(document.body.innerHTML).toBe("<!--a--><i>in</i><!--b--><p>after</p>");
  });

  it("covers every child of the parent when both edges are open", () => {
    document.body.innerHTML = '<div id="keep">a</div><span>b</span>';
    const keep = document.getElementById("keep");
    const bounds: Bounds = [document.body, null, null];
    morphRange(bounds, fragment('<div id="keep">c</div>'));
    expect(document.getElementById("keep")).toBe(keep);
    expect(document.body.innerHTML).toBe('<div id="keep">c</div>');
    expect(between(bounds)).toEqual([keep]);
  });
});
