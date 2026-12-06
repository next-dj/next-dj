import { describe, expect, it, vi } from "vitest";
import { focusQuietly, focusable, inPlace, isPlainActivation } from "./events";

describe("isPlainActivation", () => {
  function link(attrs = ""): Element {
    document.body.innerHTML = `<a href="/p/" ${attrs}>p</a>`;
    return document.querySelector("a")!;
  }

  it("takes a primary click with no modifier on a same-tab link", () => {
    expect(isPlainActivation(new MouseEvent("click"), link())).toBe(true);
  });

  it("takes an activation that carries no pointer state", () => {
    expect(isPlainActivation(new Event("click"), link())).toBe(true);
  });

  it("refuses an activation a handler already cancelled", () => {
    const event = new MouseEvent("click", { cancelable: true });
    event.preventDefault();
    expect(isPlainActivation(event, link())).toBe(false);
  });

  it("refuses a link that downloads or opens elsewhere", () => {
    expect(isPlainActivation(new Event("click"), link("download"))).toBe(false);
    expect(isPlainActivation(new Event("click"), link('target="_top"'))).toBe(false);
  });
});

describe("inPlace", () => {
  it("reads an absent, empty or _self name as the current page", () => {
    expect(inPlace(null)).toBe(true);
    expect(inPlace("")).toBe(true);
    expect(inPlace("_Self")).toBe(true);
    expect(inPlace("_blank")).toBe(false);
  });
});

describe("focusQuietly", () => {
  it.each([
    ['<h1 id="t">Title</h1>', true],
    ['<section id="t"></section>', false],
  ])("focuses %s without a ring", (html, scroll) => {
    document.body.innerHTML = html;
    const target = focusable(document.getElementById("t")!);
    const focus = vi.spyOn(target, "focus");
    focusQuietly(target, scroll);
    expect(document.activeElement).toBe(target);
    expect(focus).toHaveBeenCalledWith({ focusVisible: false, preventScroll: scroll });
  });

  it.each([
    '<input id="t">',
    '<button id="t">go</button>',
    '<a id="t" href="/p/">p</a>',
    '<div id="t" tabindex="0">box</div>',
  ])("leaves the ring of the Tab stop %s to the browser", (html) => {
    document.body.innerHTML = html;
    const target = document.getElementById("t")!;
    const focus = vi.spyOn(target, "focus");
    focusQuietly(target, true);
    expect(document.activeElement).toBe(target);
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
  });
});
