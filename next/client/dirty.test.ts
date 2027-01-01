import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { changed, createDirtyTracker } from "./dirty";

// The runtime never stamps by hand, a delegated listener does it off a real event.
function touch(el: Element, type = "input"): void {
  el.dispatchEvent(new Event(type, { bubbles: true }));
}

describe("createDirtyTracker", () => {
  beforeEach(() => {
    document.body.innerHTML = "";
  });

  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("stamps a field dirty only after the request snapshot", () => {
    const tracker = createDirtyTracker();
    tracker.install(document);
    const a = document.createElement("input");
    const b = document.createElement("input");
    document.body.append(a, b);
    touch(a);
    const snapshot = tracker.snapshot();
    touch(b);
    const isDirty = tracker.isDirtySince(snapshot);
    expect(isDirty(b)).toBe(true);
    expect(isDirty(a)).toBe(false);
  });

  it("treats an untouched field as clean", () => {
    const tracker = createDirtyTracker();
    const fresh = document.createElement("input");
    expect(tracker.isDirtySince(0)(fresh)).toBe(false);
  });

  it("reports a touched element regardless of the snapshot", () => {
    const tracker = createDirtyTracker();
    tracker.install(document);
    const el = document.createElement("details");
    document.body.append(el);
    expect(tracker.isTouched(el)).toBe(false);
    touch(el, "toggle");
    expect(tracker.isTouched(el)).toBe(true);
  });

  it("stamps through delegated input, change, and toggle listeners", () => {
    const tracker = createDirtyTracker();
    tracker.install(document);
    const snapshot = tracker.snapshot();
    const input = document.createElement("input");
    const select = document.createElement("select");
    const details = document.createElement("details");
    document.body.append(input, select, details);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    select.dispatchEvent(new Event("change", { bubbles: true }));
    details.dispatchEvent(new Event("toggle"));
    const isDirty = tracker.isDirtySince(snapshot);
    expect(isDirty(input)).toBe(true);
    expect(isDirty(select)).toBe(true);
    expect(isDirty(details)).toBe(true);
  });

  it("re-installing detaches the previous listener", () => {
    const tracker = createDirtyTracker();
    tracker.install(document);
    tracker.install(document);
    const snapshot = tracker.snapshot();
    const input = document.createElement("input");
    document.body.append(input);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    expect(tracker.isDirtySince(snapshot)(input)).toBe(true);
  });

  it("ignores a non-element event target", () => {
    const tracker = createDirtyTracker();
    tracker.install(document);
    expect(() => document.dispatchEvent(new Event("input"))).not.toThrow();
  });

  it("counts every touch, one before the snapshot of a request being clean to it", () => {
    const tracker = createDirtyTracker();
    tracker.install(document);
    const el = document.createElement("input");
    document.body.append(el);
    touch(el);
    touch(el);
    expect(tracker.snapshot()).toBe(2);
    expect(tracker.isDirtySince(1)(el)).toBe(true);
    expect(tracker.isDirtySince(2)(el)).toBe(false);
  });

  it("carries each stamp to the new element of its field, two of them trading places", () => {
    const tracker = createDirtyTracker();
    tracker.install(document);
    const field = (): Element =>
      document.body.appendChild(document.createElement("input"));
    const fields = [field(), field(), field(), field()] as const;
    const [a, b, c, clean] = fields;
    touch(a);
    touch(b);
    touch(c);
    tracker.carry([
      [a, b],
      [b, a],
      [c, undefined],
      [clean, c],
    ]);
    const isDirty = tracker.isDirtySince(1);
    const isTouched = (el: Element): boolean => tracker.isTouched(el);
    expect(fields.map(isDirty)).toEqual([true, false, false, false]);
    expect(fields.map(isTouched)).toEqual([true, true, false, false]);
  });

  describe("what a load would lose", () => {
    const SELECT = "<select><option>a</option><option>b</option></select>";
    const post = (fields: string): string => `<form method="post">${fields}</form>`;
    const fieldOf = (name = "input"): HTMLInputElement => document.querySelector(name)!;
    const type = (el = fieldOf(), value = "typed"): void => {
      el.value = value;
      touch(el);
    };
    const pick = (): void => {
      fieldOf("select").value = "b";
      touch(fieldOf("select"), "change");
    };
    const check = (): void => {
      fieldOf().checked = true;
      touch(fieldOf(), "change");
    };

    function shown(html: string) {
      const tracker = createDirtyTracker();
      tracker.install(document);
      document.body.innerHTML = html;
      return tracker;
    }

    it.each<[string, string, () => void]>([
      ["a typed text", post("<input>"), type],
      ["a text of a field outside a form", "<input>", type],
      ["a typed draft", post("<textarea></textarea>"), () => type(fieldOf("textarea"))],
      ["a checked box", post('<input type="checkbox">'), check],
      ["a picked radio", post('<input type="radio" value="1">'), check],
      ["a picked option", post(SELECT), pick],
    ])("is %s", (_name, html, edit) => {
      const tracker = shown(html);
      expect(tracker.unsaved()).toBe(false);
      edit();
      expect(tracker.unsaved()).toBe(true);
    });

    it.each<[string, string, () => void]>([
      [
        "a text typed and taken back",
        post('<input value="a">'),
        () => type(fieldOf(), "a"),
      ],
      [
        "an option picked and put back",
        post(SELECT),
        () => {
          pick();
          fieldOf("select").value = "a";
          touch(fieldOf("select"), "change");
        },
      ],
      ["a filter", '<form data-next-target="rows"><input></form>', type],
      ["a search", '<form method="get"><input></form>', type],
      ["a text no visitor touched", post("<input>"), () => (fieldOf().value = "set")],
      [
        "a box no visitor touched",
        '<input type="checkbox">',
        () => (fieldOf().checked = true),
      ],
      ["a choice no visitor touched", SELECT, () => (fieldOf("select").value = "b")],
      [
        "a range no visitor touched",
        '<input type="range">',
        () => (fieldOf().value = "7"),
      ],
      ["a range touched as it stands", '<input type="range">', () => touch(fieldOf())],
    ])("is not %s", (_name, html, edit) => {
      const tracker = shown(html);
      edit();
      expect(tracker.unsaved()).toBe(false);
    });

    it("is no hidden field, not even of a form the server refused", () => {
      const tracker = shown(post('<input type="hidden" value="1">'));
      tracker.sent(fieldOf("form"), -1);
      expect(tracker.unsaved()).toBe(false);
    });

    it("is no field the visitor stands in with nothing changed", () => {
      const tracker = shown(post("<input>"));
      fieldOf().focus();
      expect(tracker.unsaved()).toBe(false);
    });

    it("is no field of an answered form, until it is touched again", () => {
      const tracker = shown(post("<input>"));
      type();
      const snapshot = tracker.snapshot();
      tracker.sent(fieldOf("form"), snapshot);
      expect(tracker.unsaved()).toBe(false);
      type();
      expect(tracker.unsaved()).toBe(true);
    });

    it("is no field of a refused form the visitor never touched", () => {
      const tracker = shown(post(`<input value="shown">${SELECT}`));
      tracker.sent(fieldOf("form"), -1);
      expect(tracker.unsaved()).toBe(false);
    });

    it("is what they typed in a refused form that shows it by now, until it is taken", () => {
      const tracker = shown(post("<input>"));
      type();
      fieldOf().defaultValue = "typed";
      expect(tracker.unsaved()).toBe(false);
      tracker.sent(fieldOf("form"), -1);
      expect(tracker.unsaved()).toBe(true);
      tracker.sent(fieldOf("form"), tracker.snapshot());
      expect(tracker.unsaved()).toBe(false);
    });
  });

  describe("a select against its markup", () => {
    const options = (...attrs: string[]): string =>
      attrs.map((attr, at) => `<option value="${at}" ${attr}></option>`).join("");

    function read(attrs: string, body: string, chosen?: string[]): boolean {
      document.body.innerHTML = `<select ${attrs}>${body}</select>`;
      const select = document.querySelector("select")!;
      if (chosen)
        for (const option of select.options)
          option.selected = chosen.includes(option.value);
      return changed(select);
    }

    it.each([
      ["names no choice", "", options("", "")],
      ["opens on its first open option", "", options("disabled", "")],
      ["names a choice", "", options("", "selected")],
      ["takes several and names none", "multiple", options("", "")],
      ["takes several and names one", "multiple", options("", "selected")],
      ["shows several lines", 'size="3"', options("", "")],
    ])("is as it was where it %s", (_name, attrs, body) => {
      expect(read(attrs, body)).toBe(false);
    });

    it.each<[string, string, string, string[]]>([
      ["another option", "", options("", ""), ["1"]],
      ["the first option of several lines", 'size="3"', options("", ""), ["0"]],
      ["the first option of several", "multiple", options("", ""), ["0"]],
      ["one more option", "multiple", options("selected", ""), ["0", "1"]],
      ["no option any more", "multiple", options("selected", ""), []],
    ])("changed with %s", (_name, attrs, body, chosen) => {
      expect(read(attrs, body, chosen)).toBe(true);
    });
  });

  it("_reset clears stamps and the counter", () => {
    const tracker = createDirtyTracker();
    tracker.install(document);
    const el = document.createElement("input");
    document.body.append(el);
    touch(el);
    tracker._reset();
    expect(tracker.snapshot()).toBe(0);
    expect(tracker.isDirtySince(0)(el)).toBe(false);
  });

  it("_reset detaches the capture-phase listeners", () => {
    const tracker = createDirtyTracker();
    tracker.install(document);
    tracker._reset();
    const input = document.createElement("input");
    document.body.append(input);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    // The listener came off in _reset, so the event stamps nothing.
    expect(tracker.isDirtySince(0)(input)).toBe(false);
  });
});
