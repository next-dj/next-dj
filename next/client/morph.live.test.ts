import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createDirtyTracker } from "./dirty";
import { morph } from "./morph";
import type { MorphOptions } from "./morph";

function mount(html: string): Element {
  document.body.innerHTML = html;
  return document.body.firstElementChild!;
}

type Pick = [value: string, on?: boolean];

function toggle(type: "radio" | "checkbox", name: string, ...picks: Pick[]): string {
  return picks
    .map(
      ([value, on], index) =>
        `<input type="${type}" id="${name}_${index}" name="${name}" value="${value}"` +
        `${on ? " checked" : ""}>`,
    )
    .join("");
}

const radios = (...picks: Pick[]): string => toggle("radio", "city", ...picks);
const boxes = (...picks: Pick[]): string => toggle("checkbox", "city", ...picks);

function select(attrs: string, ...picks: Pick[]): string {
  const options = picks.map(
    ([value, on]) =>
      `<option value="${value}"${on ? " selected" : ""}>${value}</option>`,
  );
  return `<select id="city" name="city"${attrs}>${options.join("")}</select>`;
}

function field(selector: string): HTMLInputElement {
  return document.querySelector<HTMLInputElement>(selector)!;
}

function tick(selector: string, on = true): void {
  const box = field(selector);
  box.checked = on;
  box.dispatchEvent(new Event("change", { bubbles: true }));
}

function pick(...values: string[]): void {
  const el = document.querySelector<HTMLSelectElement>("#city")!;
  for (const option of el.options) option.selected = values.includes(option.value);
  el.dispatchEvent(new Event("change", { bubbles: true }));
}

function posted(form = "#f"): FormDataEntryValue[] {
  return new FormData(document.querySelector<HTMLFormElement>(form)!).getAll("city");
}

// The visitor acts after the requests left, then every answer lands on the target.
function race(
  before: string,
  act: () => void,
  after: string | string[],
  options: MorphOptions & { target?: string } = {},
): void {
  const { target = "#f", ...rest } = options;
  const wrap = (html: string): string =>
    target === "#f" ? `<form id="f">${html}</form>` : html;
  document.body.innerHTML = wrap(before);
  const dirty = createDirtyTracker();
  dirty.install(document);
  const snapshot = dirty.snapshot();
  act();
  for (const answer of [after].flat())
    morph(field(target), wrap(answer), {
      ...dirty,
      isDirty: dirty.isDirtySince(snapshot),
      ...rest,
    });
  dirty._reset();
}

beforeEach(() => {
  document.body.innerHTML = "";
});

afterEach(() => {
  document.body.innerHTML = "";
});

describe("input value splits from its default twin", () => {
  it("syncs defaultValue always and the live value only when clean", () => {
    const target = mount('<form id="f"><input id="i" name="i" value="old"></form>');
    const input = target.querySelector<HTMLInputElement>("#i")!;
    morph(target, '<form id="f"><input id="i" name="i" value="srv"></form>');
    expect(input.value).toBe("srv");
    expect(input.defaultValue).toBe("srv");
  });

  it("syncs defaultValue but pins the live value when dirty", () => {
    const target = mount('<form id="f"><input id="i" name="i" value="old"></form>');
    const input = target.querySelector<HTMLInputElement>("#i")!;
    input.value = "typed";
    morph(target, '<form id="f"><input id="i" name="i" value="srv"></form>', {
      isDirty: (el) => el === input,
    });
    expect(input.value).toBe("typed");
    expect(input.defaultValue).toBe("srv");
  });

  it("pins the live value when the field is active", () => {
    const target = mount('<form id="f"><input id="i" name="i" value="old"></form>');
    const input = target.querySelector<HTMLInputElement>("#i")!;
    input.value = "typed";
    input.focus();
    morph(target, '<form id="f"><input id="i" name="i" value="srv"></form>');
    expect(input.value).toBe("typed");
    expect(input.defaultValue).toBe("srv");
  });
});

describe("checkbox checked splits from its default twin", () => {
  it("syncs defaultChecked always and live checked only when clean", () => {
    const target = mount('<form id="f"><input id="c" type="checkbox"></form>');
    const box = target.querySelector<HTMLInputElement>("#c")!;
    morph(target, '<form id="f"><input id="c" type="checkbox" checked></form>');
    expect(box.checked).toBe(true);
    expect(box.defaultChecked).toBe(true);
  });

  it("pins live checked when dirty, still syncing defaultChecked", () => {
    const target = mount('<form id="f"><input id="c" type="checkbox" checked></form>');
    const box = target.querySelector<HTMLInputElement>("#c")!;
    box.checked = false;
    morph(target, '<form id="f"><input id="c" type="checkbox" checked></form>', {
      isDirty: (el) => el === box,
    });
    expect(box.checked).toBe(false);
    expect(box.defaultChecked).toBe(true);
  });

  it("pins live checked when the box is active", () => {
    const target = mount('<form id="f"><input id="c" type="checkbox" name="c"></form>');
    const box = target.querySelector<HTMLInputElement>("#c")!;
    box.checked = true;
    box.focus();
    morph(target, '<form id="f"><input id="c" type="checkbox" name="c"></form>');
    expect(box.checked).toBe(true);
  });
});

describe("textarea value and its text node sync together", () => {
  it("syncs value and defaultValue when clean", () => {
    const target = mount(
      '<form id="f"><textarea id="t" name="t">old</textarea></form>',
    );
    const area = target.querySelector<HTMLTextAreaElement>("#t")!;
    morph(target, '<form id="f"><textarea id="t" name="t">srv</textarea></form>');
    expect(area.value).toBe("srv");
    expect(area.defaultValue).toBe("srv");
    expect(area.textContent).toBe("srv");
  });

  it("pins the live value but tracks defaultValue when dirty", () => {
    const target = mount(
      '<form id="f"><textarea id="t" name="t">old</textarea></form>',
    );
    const area = target.querySelector<HTMLTextAreaElement>("#t")!;
    area.value = "typed";
    morph(target, '<form id="f"><textarea id="t" name="t">srv</textarea></form>', {
      isDirty: (el) => el === area,
    });
    expect(area.value).toBe("typed");
    expect(area.defaultValue).toBe("srv");
  });
});

describe("typed text belongs to the name it was typed under", () => {
  const text = (name: string, value = ""): string =>
    `<input name="${name}" value="${value}">`;
  const area = (name: string, value = ""): string =>
    `<textarea name="${name}">${value}</textarea>`;
  const typed = (on: string) => (el: HTMLInputElement | HTMLTextAreaElement) => {
    el.value = "typed";
    if (on === "focused") el.focus();
  };

  describe.each([
    ["focused", {}],
    ["dirty", { isDirty: () => true }],
  ])("in a %s field", (on, options) => {
    it.each([
      ["an input", text],
      ["a textarea", area],
    ])("gives the next step %s with the value of the server", (_name, control) => {
      const form = mount(`<form>${control("title")}</form>`);
      const el = form.firstElementChild as HTMLInputElement;
      typed(on)(el);
      morph(form, `<form>${control("email", "server")}</form>`, options);
      expect(form.firstElementChild).toBe(el);
      expect([el.name, el.value]).toEqual(["email", "server"]);
    });

    it.each([
      ["its name", "title", "title"],
      ["its row in a formset renumbered", "form-1-title", "form-0-title"],
      ["no name", "", ""],
    ])("keeps it under %s", (_name, before, after) => {
      const form = mount(`<form>${text(before)}</form>`);
      const el = form.firstElementChild as HTMLInputElement;
      typed(on)(el);
      morph(form, `<form>${text(after, "server")}</form>`, options);
      expect([el.name, el.value, el.defaultValue]).toEqual([after, "typed", "server"]);
    });
  });
});

describe("file input is untouchable", () => {
  it("is never recreated when matched and never has files synced", () => {
    const target = mount('<form id="f"><input id="i" type="file" name="i"></form>');
    const input = target.querySelector("#i")!;
    morph(
      target,
      '<form id="f"><input id="i" type="file" name="i" accept=".png"></form>',
    );
    expect(target.querySelector("#i")).toBe(input);
    expect(input.getAttribute("accept")).toBe(".png");
  });
});

describe("option selected aligns the select value", () => {
  it("syncs each option and lifts the select value when clean", () => {
    const target = mount(
      '<form id="f"><select id="s"><option value="x">x</option>' +
        '<option value="y">y</option></select></form>',
    );
    const select = target.querySelector<HTMLSelectElement>("#s")!;
    const optY = select.querySelector<HTMLOptionElement>('[value="y"]')!;
    morph(
      target,
      '<form id="f"><select id="s"><option value="x">x</option>' +
        '<option value="y" selected>y</option></select></form>',
    );
    expect(select.value).toBe("y");
    expect(optY.defaultSelected).toBe(true);
  });

  it("does not overwrite a user choice on a dirty select", () => {
    const target = mount(
      '<form id="f"><select id="s"><option value="x">x</option>' +
        '<option value="y" selected>y</option></select></form>',
    );
    const select = target.querySelector<HTMLSelectElement>("#s")!;
    select.value = "x";
    morph(
      target,
      '<form id="f"><select id="s"><option value="x">x</option>' +
        '<option value="y" selected>y</option></select></form>',
      { isDirty: (el) => el === select },
    );
    expect(select.value).toBe("x");
  });
});

describe("checked and selected sync together on inactive controls", () => {
  it("lifts both a checkbox and a select in one clean morph", () => {
    const target = mount(
      '<form id="f"><input id="c" type="checkbox"><select id="s">' +
        '<option value="x">x</option><option value="y">y</option></select></form>',
    );
    morph(
      target,
      '<form id="f"><input id="c" type="checkbox" checked><select id="s">' +
        '<option value="x">x</option><option value="y" selected>y</option></select></form>',
    );
    expect(target.querySelector<HTMLInputElement>("#c")!.checked).toBe(true);
    expect(target.querySelector<HTMLSelectElement>("#s")!.value).toBe("y");
  });
});

describe("a reused box carries the value the server gave it", () => {
  it.each(["radio", "checkbox"] as const)("posts the new key of a %s", (type) => {
    const before = toggle(type, "city", ["paris"], ["lyon"]);
    race(before, () => undefined, toggle(type, "city", ["berlin"], ["bonn"]));
    field("#city_0").click();
    expect(posted()).toEqual(["berlin"]);
  });

  it("drops a value the server no longer names and adds none of its own", () => {
    race(
      '<input type="checkbox" id="c" name="city" value="old">',
      () => undefined,
      '<input type="checkbox" id="c" name="city">',
    );
    expect(field("#c").hasAttribute("value")).toBe(false);
  });

  it("a cancelled next:morph-attribute keeps the old value and the choice", () => {
    race(
      radios(["paris"], ["lyon"]),
      () => {
        tick("#city_1");
        field("#f").addEventListener("next:morph-attribute", (event) => {
          if ((event as CustomEvent).detail.name === "value") event.preventDefault();
        });
      },
      radios(["berlin", true], ["bonn"]),
      { events: true },
    );
    expect(posted()).toEqual(["lyon"]);
  });
});

describe("a choice made after the request left belongs to its value", () => {
  const single = (...picks: Pick[]): string => select("", ...picks);
  const several = (...picks: Pick[]): string => select(" multiple", ...picks);

  it.each([
    ["the old choice", radios(["a", true], ["b"])],
    ["a new option first", radios(["new"], ["a", true], ["b"])],
    ["another order", radios(["b"], ["a", true])],
  ])("a radio group survives an answer with %s", (_name, after) => {
    const act = (): void => {
      tick("#city_0");
      tick("#city_1");
    };
    race(radios(["a"], ["b"]), act, after);
    expect(posted()).toEqual(["b"]);
  });

  it.each([
    ["the old choice", single(["a", true], ["b"], ["c"])],
    ["another choice", single(["a"], ["b", true], ["c"])],
    ["a new option first", single(["new"], ["a", true], ["b"], ["c"])],
    ["fewer options", single(["c"], ["a", true])],
  ])("a select survives an answer with %s", (_name, after) => {
    race(single(["a", true], ["b"], ["c"]), () => pick("c"), after);
    expect(posted()).toEqual(["c"]);
  });

  it.each([
    ["radio group", radios, () => tick("#city_1")],
    ["checkbox group", boxes, () => tick("#city_1")],
    ["select", single, () => pick("b")],
    ["multiple select", several, () => pick("b")],
  ])("a %s takes the answer once the chosen value is gone", (_name, draw, act) => {
    race(draw(["a"], ["b"]), act, draw(["a", true], ["c"]));
    expect(posted()).toEqual(["a"]);
  });

  it.each([
    ["the options it had", ["a", "c"], several(["a"], ["b", true], ["c"])],
    [
      "an option it never saw",
      ["new", "a"],
      several(["new", true], ["a"], ["b", true]),
    ],
    ["nothing chosen", [], several(["a", true], ["b", true])],
  ])("a multiple select survives an answer with %s", (_name, expected, after) => {
    const chosen = expected.filter((value) => value !== "new");
    race(several(["a"], ["b", true], ["c"]), () => pick(...chosen), after);
    expect(posted()).toEqual(expected);
  });

  it("keeps the whole group unticked against an answer in another order", () => {
    const act = (): void => {
      tick("#city_0", false);
      tick("#city_1", false);
    };
    race(
      boxes(["a", true], ["b", true]),
      act,
      boxes(["new"], ["b", true], ["a", true]),
    );
    expect(posted()).toEqual([]);
  });

  it("leaves the boxes the visitor never touched to the server", () => {
    const after = boxes(["a", true], ["b"], ["new", true]);
    race(boxes(["a"], ["b"]), () => tick("#city_1"), after);
    expect(posted()).toEqual(["a", "b", "new"]);
  });

  it("follows the value onto a new element", () => {
    const act = (): void => tick("#city_1");
    race(radios(["a"], ["b"]), act, `<div>${radios(["a", true], ["b"])}</div>`);
    expect(posted()).toEqual(["b"]);
  });
});

describe("a choice outlives every answer still in flight", () => {
  const redrawn = (...picks: Pick[]): string => `<div>${boxes(...picks)}</div>`;
  const act = (): void => tick("#city_1");

  it.each([
    ["checkbox that moves", boxes, boxes(["new"], ["a"], ["b"])],
    ["checkbox on a new element", boxes, redrawn(["a"], ["b"])],
    ["radio that moves", radios, radios(["new", true], ["a"], ["b"])],
    ["radio on a new element", radios, `<div>${radios(["a", true], ["b"])}</div>`],
  ])("keeps a %s", (_name, draw, after) => {
    race(draw(["a"], ["b"]), act, [after, after, after]);
    expect(posted()).toEqual(["b"]);
  });

  it("leaves the box that took the element of the choice to the server", () => {
    const after = boxes(["new"], ["a"], ["b"]);
    race(boxes(["a"], ["b"]), act, [after, boxes(["new"], ["a", true], ["b"])]);
    expect(posted()).toEqual(["a", "b"]);
  });

  it("keeps two touched boxes that trade places", () => {
    const both = (): void => {
      tick("#city_0");
      tick("#city_1", false);
    };
    const after = boxes(["b", true], ["a"]);
    race(boxes(["a"], ["b", true]), both, [after, after]);
    expect(posted()).toEqual(["a"]);
  });

  const single = (...picks: Pick[]): string => select("", ...picks);

  it.each([
    ["checkbox", boxes, act],
    ["radio", radios, act],
    ["select", single, () => pick("b")],
  ])("forgets the touch of a %s once its value is gone", (_name, draw, choose) => {
    race(draw(["a"], ["b"]), choose, [
      draw(["a", true], ["c"]),
      draw(["a"], ["c", true]),
    ]);
    expect(posted()).toEqual(["c"]);
  });

  it("forgets every touch of a radio group whose choice is gone", () => {
    const both = (): void => {
      tick("#city_0");
      tick("#city_1");
    };
    race(radios(["a"], ["b"]), both, [
      radios(["a"], ["c", true]),
      radios(["a", true], ["c"]),
    ]);
    expect(posted()).toEqual(["a"]);
  });

  it("reads the page once before and once after, however many boxes were touched", () => {
    const values = Array.from({ length: 20 }, (_, at): Pick => [`v${at}`]);
    const all = (): void => values.forEach((_, at) => tick(`#city_${at}`));
    const read = vi.spyOn(HTMLInputElement.prototype, "form", "get");
    race(boxes(...values), all, boxes(["new"], ...values));
    expect(read.mock.calls.length).toBeLessThan(5 * values.length);
    expect(posted()).toHaveLength(values.length);
  });

  it("forgets the touch of a select reused under another name", () => {
    const other = (...picks: Pick[]): string =>
      select("", ...picks).replace('name="city"', 'name="other"');
    race(select("", ["a", true], ["b"]), () => pick("b"), [
      other(["a"], ["b", true]),
      other(["a", true], ["b"]),
    ]);
    expect(field("#city").value).toBe("a");
  });

  it("moves the touch along with an answer that already holds the choice", () => {
    const draw = (...picks: Pick[]): string => `<form id="f">${boxes(...picks)}</form>`;
    document.body.innerHTML = draw(["a"], ["b"]);
    const dirty = createDirtyTracker();
    dirty.install(document);
    const early = dirty.isDirtySince(dirty.snapshot());
    act();
    const late = dirty.isDirtySince(dirty.snapshot());
    const known = draw(["new"], ["a"], ["b", true]);
    morph(field("#f"), known, { ...dirty, isDirty: late });
    morph(field("#f"), draw(["new"], ["a"], ["b"]), { ...dirty, isDirty: early });
    dirty._reset();
    expect(posted()).toEqual(["b"]);
  });
});

describe("focus on a group of choices", () => {
  it.each([
    ["moves", boxes(["new"], ["a"], ["b"])],
    ["gets a new element", `<div>${boxes(["a"], ["b"])}</div>`],
  ])("follows the value of a box that %s", (_name, after) => {
    const act = (): void => {
      field("#city_1").focus();
      tick("#city_1");
    };
    const isDirty = (): boolean => false;
    race(boxes(["a"], ["b"]), act, [after, after], { isDirty });
    expect((document.activeElement as HTMLInputElement).value).toBe("b");
    expect(posted()).toEqual(["b"]);
  });

  it("lets the server fill a radio group without a choice", () => {
    const act = (): void => field("#city_0").focus();
    race(radios(["a"], ["b"]), act, radios(["a"], ["b", true]));
    expect(posted()).toEqual(["b"]);
  });

  it("pins the choice the focused group already holds", () => {
    const act = (): void => field("#city_0").focus();
    race(radios(["a", true], ["b"]), act, radios(["a"], ["b", true]));
    expect(posted()).toEqual(["a"]);
  });
});

describe("a choice never leaks into a foreign field", () => {
  const row = (id: string, on = false): string =>
    `<li id="${id}"><input type="checkbox" name="city"${on ? " checked" : ""}></li>`;

  it("ticks one of the boxes that share a value", () => {
    const list = row("x") + row("y");
    race(list, () => tick("#x input"), row("new") + list);
    expect(field("#x input").checked).toBe(true);
    expect(posted()).toEqual(["on"]);
  });

  it("drops the tick of a removed row", () => {
    race(row("x") + row("y"), () => tick("#x input"), row("y"));
    expect(posted()).toEqual([]);
  });

  it.each([
    ["radio", radios, () => tick("#city_1"), "input:checked"],
    [
      "select",
      (...picks: Pick[]) => select("", ...picks),
      () => pick("b"),
      "option:checked",
    ],
  ])("a %s reused under another name takes the answer", (_name, draw, act, chosen) => {
    const after = draw(["a", true], ["b"]).replaceAll('name="city"', 'name="other"');
    race(draw(["a"], ["b"]), act, after);
    expect(field(chosen).value).toBe("a");
  });

  describe("in the rows of a formset the answer renumbers", () => {
    const radio = (at: number, value: string): string =>
      `<input type="radio" name="x-${at}-f" value="${value}" class="f${value}">`;
    const controls: Record<string, (at: number) => string> = {
      checkbox: (at) => `<input type="checkbox" name="x-${at}-f" class="f">`,
      radio: (at) => radio(at, "a") + radio(at, "b"),
      select: (at) =>
        `<select name="x-${at}-f"><option selected>a</option><option>b</option></select>`,
    };
    const rows = (type: string, ...keys: string[]): string =>
      keys
        .map((key, at) => `<li data-next-key="${key}">${controls[type]!(at)}</li>`)
        .join("");
    const act = (type: string) => (): void => {
      const row = field('[data-next-key="two"]');
      const select = row.querySelector("select");
      if (select) {
        select.value = "b";
        select.dispatchEvent(new Event("change", { bubbles: true }));
      } else tick(`[data-next-key="two"] ${type === "radio" ? ".fb" : ".f"}`);
    };
    const chosen = (): string[] =>
      [...document.querySelectorAll("li")]
        .filter((row) => row.querySelector("input:checked,option:last-child:checked"))
        .map((row) => row.getAttribute("data-next-key")!);

    it.each(Object.keys(controls))("the choice of a %s stays in its row", (type) => {
      const after = rows(type, "two", "three");
      race(rows(type, "one", "two", "three"), act(type), [after, after]);
      expect(chosen()).toEqual(["two"]);
    });

    it.each(Object.keys(controls))("the choice of a %s leaves with its row", (type) => {
      const after = rows(type, "one", "three");
      race(rows(type, "one", "two", "three"), act(type), [after, after]);
      expect(chosen()).toEqual([]);
    });
  });

  it("holds a select that starts to take several options", () => {
    const after = select(" multiple", ["a", true], ["b"]);
    race(select("", ["a", true], ["b"]), () => pick("b"), [after, after]);
    expect(posted()).toEqual(["b"]);
  });

  it("an unnamed radio stands alone", () => {
    const unnamed = (...picks: Pick[]): string =>
      radios(...picks).replaceAll(' name="city"', "");
    const act = (): void => tick("#city_0");
    race(unnamed(["a"], ["b"]), act, unnamed(["a"], ["b", true]));
    expect(field("#city_0").checked).toBe(true);
    expect(field("#city_1").checked).toBe(true);
  });

  it("groups by the form an input names, wherever it stands", () => {
    const draw = (...picks: Pick[]): string =>
      '<div id="zone"><form id="f"></form>' +
      radios(...picks).replaceAll("<input", '<input form="f"') +
      `<form id="g">${radios(...picks).replaceAll("city_", "town_")}</form></div>`;
    race(draw(["a"], ["b"]), () => tick("#city_1"), draw(["a", true], ["b"]), {
      target: "#zone",
    });
    expect(posted()).toEqual(["b"]);
    expect(posted("#g")).toEqual(["a"]);
  });
});

describe("a group the patch covers only in part", () => {
  const outside = '<input type="radio" id="out" name="city" value="out">';

  it.each([
    ["outside a form", "div"],
    ["in a form", "form"],
  ])("keeps the choice next to the patched zone %s", (_name, tag) => {
    document.body.innerHTML = `<${tag}>${outside}<div id="zone"></div></${tag}>`;
    field("#out").checked = true;
    const isDirty = (el: Element): boolean => el.id === "out";
    morph(field("#zone"), `<div id="zone">${radios(["a", true])}</div>`, { isDirty });
    expect(field("input:checked").id).toBe("out");
  });

  it("restores a kept box its patched peer has unchecked", () => {
    const draw = (peer: Pick): string =>
      `<div id="k" data-next-keep>${outside}</div>${radios(peer)}`;
    race(draw(["a"]), () => tick("#out"), draw(["a", true]));
    expect(posted()).toEqual(["out"]);
  });

  it("holds the choice of a pair next:morph-element cancelled", () => {
    const act = (): void => {
      tick("#city_1");
      field("#city_1").addEventListener("next:morph-element", (event) =>
        event.preventDefault(),
      );
    };
    race(radios(["a"], ["b"]), act, radios(["a", true], ["c"]), { events: true });
    expect(posted()).toEqual(["b"]);
  });

  it("holds a select whose options alone are the patched zone", () => {
    race(
      select("", ["a", true], ["b"]),
      () => pick("b"),
      '<option value="new">new</option><option value="a" selected>a</option>' +
        '<option value="b">b</option>',
      { target: "#city", mode: "children" },
    );
    expect(field("#city").value).toBe("b");
  });

  it("does not read the page for a patch without a choice in it", () => {
    document.body.innerHTML = `<div id="zone"><b>1</b></div>${radios(["a"])}`;
    const read = vi.spyOn(document, "querySelectorAll");
    morph(field("#zone"), '<div id="zone"><b>2</b></div>');
    expect(read).not.toHaveBeenCalled();
  });
});

describe("details open obeys the touched rule", () => {
  it("server markup wins when the user has not toggled", () => {
    const target = mount('<details id="d"></details>');
    morph(target, '<details id="d" open></details>');
    expect(target.hasAttribute("open")).toBe(true);
  });

  it("an untouched details syncs shut from the server too", () => {
    // Server-owned until the user touches it, so the server may open and close it.
    const target = mount('<details id="d" open></details>');
    morph(target, '<details id="d"></details>');
    expect(target.hasAttribute("open")).toBe(false);
  });

  it("a touched details keeps the user open state against an unrequested patch", () => {
    // The touch predates the snapshot, so a poll or SSE patch must not resync it
    // shut. Touched, not dirty-since, is the signal, a toggle has no live focus.
    const target = mount('<details id="d" open></details>');
    morph(target, '<details id="d"></details>', { isTouched: () => true });
    expect(target.hasAttribute("open")).toBe(true);
  });

  it("a preventDefault on next:morph-attribute opts the open sync out", () => {
    const target = mount('<details id="d" open></details>');
    target.addEventListener("next:morph-attribute", (e) => {
      if ((e as CustomEvent).detail.name === "open") e.preventDefault();
    });
    morph(target, '<details id="d"></details>', { events: true });
    expect(target.hasAttribute("open")).toBe(true);
  });
});

describe("dialog open is the layer surface, not the morph", () => {
  it("leaves a dialog open attribute alone in both directions", () => {
    const open = mount('<dialog id="d" open></dialog>');
    morph(open, '<dialog id="d"></dialog>');
    expect(open.hasAttribute("open")).toBe(true);
    document.body.innerHTML = "";
    const closed = mount('<dialog id="d"></dialog>');
    morph(closed, '<dialog id="d" open></dialog>');
    expect(closed.hasAttribute("open")).toBe(false);
  });
});

describe("id is read through getAttribute, not the id property", () => {
  it("matches a form clobbered by an input named id", () => {
    const target = mount('<form id="real"><input name="id" value="42"></form>');
    const input = target.querySelector<HTMLInputElement>('[name="id"]')!;
    input.value = "typed";
    morph(target, '<form id="real"><input name="id" value="42"><b>x</b></form>', {
      isDirty: (el) => el === input,
    });
    expect(target.querySelector('[name="id"]')).toBe(input);
    expect(input.value).toBe("typed");
    expect(target.querySelector("b")!.textContent).toBe("x");
  });
});
