import { afterEach, describe, expect, it, vi } from "vitest";
import { morph } from "./morph";
import type { MorphOptions } from "./morph";

function mount(html: string): Element {
  document.body.innerHTML = html;
  return document.body.firstElementChild!;
}

type Draw = (key: number, text: string) => string;

const form =
  (id: string, by = "key"): Draw =>
  (key, text) =>
    `<form data-next-action="edit" data-next-${by}="${key}">` +
    `<input type="hidden" name="pk" value="${key}">` +
    `<p><input name="text"${id && ` id="${id}"`} value="${text}"></p></form>`;

const shared = form("id_text");
const saved = form("id_text", "record");
const inRow =
  (draw: Draw): Draw =>
  (key, text) =>
    `<li>${draw(key, text)}</li>`;
const wrapped = inRow(shared);
const NAMED = "[data-next-key],[data-next-record]";
const keyOf = (el: Element | null | undefined): string | null | undefined =>
  el?.getAttribute("data-next-key") ?? el?.getAttribute("data-next-record");

const list = (draw: Draw, ...keys: number[]): string =>
  `<ul>${keys.map((key) => draw(key, `text ${key}`)).join("")}</ul>`;

const field = (key: number): HTMLInputElement =>
  document.querySelector(
    `:is([data-next-key="${key}"],[data-next-record="${key}"]) [name=text]`,
  )!;

const texts = (): Record<string, string> =>
  Object.fromEntries(
    [...document.querySelectorAll<HTMLInputElement>("[name=text]")].map((el) => [
      keyOf(el.closest(NAMED)),
      el.value,
    ]),
  );

const isDirty = (el: Element): boolean =>
  (el as HTMLInputElement).value.startsWith("typed");

afterEach(() => {
  document.body.innerHTML = "";
});

describe("the text typed for one record", () => {
  const changes: [name: string, before: number[], after: number[]][] = [
    ["another record in its place", [2], [1]],
    ["a removed row above", [1, 2, 3], [2, 3]],
    ["a new row on top", [2, 3], [9, 2, 3]],
    ["another order", [1, 2, 3], [3, 1, 2]],
    ["the removed record itself", [1, 2, 3], [1, 3]],
    ["another page of the list", [1, 2, 3], [4, 5, 6]],
  ];
  const rows: [name: string, draw: Draw][] = [
    ["forms with one field id", shared],
    ["forms without a field id", form("")],
    ["keyed forms in rows without a key", wrapped],
    ["forms of saved records", saved],
    ["forms of saved records without a field id", form("", "record")],
    ["forms of saved records in rows", inRow(saved)],
  ];
  const cases = rows.flatMap(([rowsOf, draw]) =>
    changes.map(([name, before, after]) => ({ rowsOf, name, draw, before, after })),
  );

  it.each(cases)("stays with it, $rowsOf, $name", ({ draw, before, after }) => {
    const root = mount(list(draw, ...before));
    const typed = field(2);
    typed.value = "typed for 2";
    morph(root, list(draw, ...after), { isDirty });
    const own = after.map((key) => [key, key === 2 ? "typed for 2" : `text ${key}`]);
    expect(texts()).toEqual(Object.fromEntries(own));
    expect(field(2) === typed).toBe(after.includes(2));
  });

  it.each(cases)(
    "is of no other record in focus, $rowsOf, $name",
    ({ draw, before, after }) => {
      const root = mount(list(draw, ...before));
      field(2).focus();
      field(2).value = "typed for 2";
      morph(root, list(draw, ...after));
      const others = after.filter((key) => key !== 2);
      const own = others.map((key) => [key, `text ${key}`]);
      expect(texts()).toMatchObject(Object.fromEntries(own));
    },
  );

  it("keeps the focus and the caret when the row above goes", () => {
    const root = mount(list(shared, 1, 2, 3));
    const typed = field(2);
    typed.focus();
    typed.value = "typed for 2";
    typed.setSelectionRange(2, 4);
    const move = vi.fn();
    morph(root, list(shared, 2, 3), { move });
    expect(document.activeElement).toBe(typed);
    expect([typed.value, typed.selectionStart, typed.selectionEnd]).toEqual([
      "typed for 2",
      2,
      4,
    ]);
    expect(move).not.toHaveBeenCalled();
  });

  it("leaves the focus nowhere once its record is gone", () => {
    const root = mount(list(shared, 2));
    field(2).focus();
    morph(root, list(shared, 1));
    expect(document.activeElement).toBe(document.body);
  });

  it("stays in its row when a row above holds a nested key of the same text", () => {
    const row = (key: number, inner = ""): string =>
      `<li data-next-key="${key}"><input name="text" value="text ${key}">${inner}</li>`;
    const root = mount(`<ul>${row(5, '<p data-next-key="7">reply</p>')}${row(7)}</ul>`);
    const [post, reply] = [field(5), field(7)];
    post.value = "typed for 5";
    reply.value = "typed for 7";
    morph(root, `<ul>${row(7)}</ul>`, { isDirty });
    expect(texts()).toEqual({ 7: "typed for 7" });
    expect(field(7)).toBe(reply);
  });
});

describe("two elements with other names", () => {
  const key = (value: string): string => ` data-next-key="${value}"`;
  const record = (value: string): string => ` data-next-record="${value}"`;
  const itself = (html: string): string => html;
  const wraps = [itself, (html: string): string => `<div>${html}</div>`];

  it.each([
    ["other keys", key("1"), key("2")],
    ["other records", record("a"), record("b")],
    ["other records of one key", key("1") + record("a"), key("1") + record("b")],
    ["other keys of one record", key("1") + record("a"), key("2") + record("a")],
    ["a record on the old one alone", record("a"), ""],
    ["a record on the new one alone", "", record("a")],
    ["a key against a record of its text", key("a"), record("a")],
    ["a key on the old one alone", key("1"), ""],
    ["a key on the new one alone", "", key("1")],
    ["a key and an id of one text", key("a"), ' id="a"'],
    [
      "one zone name and other keys",
      `${key("1")} data-next-zone="z"`,
      `${key("2")} data-next-zone="z"`,
    ],
    ["a zone name against a key of its text", ' data-next-zone="z"', key("z")],
    ["other zones", ' data-next-zone="y"', ' data-next-zone="z"'],
    [
      "other zones of one id",
      ' id="a" data-next-zone="y"',
      ' id="a" data-next-zone="z"',
    ],
    ["a zone on the old one alone", ' data-next-zone="z"', ""],
    ["a zone on the new one alone", "", ' data-next-zone="z"'],
  ])("are never paired, %s", (_name, was, now) => {
    const draw = (attrs: string): string =>
      `<form${attrs}><input name="text" id="id_text" value="server"></form>`;
    for (const wrap of wraps) {
      const root = mount(wrap(draw(was)));
      const old = document.querySelector("form");
      document.querySelector("input")!.value = "typed";
      morph(root, wrap(draw(now)), { isDirty });
      expect(document.querySelectorAll("form")).toHaveLength(1);
      expect(document.querySelector("form")).not.toBe(old);
      expect(document.querySelector("input")!.value).toBe("server");
    }
  });

  it.each(["key", "record"])("share no chosen file, by %s", (by) => {
    const draw: Draw = (id) =>
      `<form data-next-${by}="${id}"><input type="file" id="id_file"></form>`;
    const root = mount(list(draw, 2));
    const chosen = document.querySelector("input");
    morph(root, list(draw, 4));
    expect(document.querySelector("input")).not.toBe(chosen);
  });

  it("share no content of a custom element", () => {
    const draw: Draw = (id, text) =>
      `<x-editor data-next-key="${id}"><b>${text}</b></x-editor>`;
    const root = mount(list(draw, 1));
    morph(root, list(draw, 2));
    expect(root.textContent).toBe("text 2");
  });

  it("share no open state of a details", () => {
    const draw: Draw = (id) => `<details data-next-key="${id}"><p>${id}</p></details>`;
    const root = mount(list(draw, 1));
    document.querySelector("details")!.open = true;
    morph(root, list(draw, 2), { isTouched: () => true });
    expect(document.querySelector("details")!.open).toBe(false);
  });

  it.each([
    [
      "select",
      '<select name="s"><option selected>a</option><option>b</option></select>',
      "option:last-child",
    ],
    [
      "radio group",
      '<input type="radio" name="s" value="a" checked>' +
        '<input type="radio" name="s" value="b">',
      "[value=b]",
    ],
    [
      "checkbox",
      '<input type="checkbox" name="s" value="a">' +
        '<input type="checkbox" name="s" value="b">',
      "[value=b]",
    ],
  ])("share no choice of a %s in one form", (_name, controls, picked) => {
    const draw = (id: number): string =>
      `<form><p data-next-key="${id}">${controls}</p></form>`;
    const root = mount(draw(1));
    const choice = document.querySelector<HTMLInputElement>(picked)!;
    if (choice instanceof HTMLOptionElement) choice.selected = true;
    else choice.checked = true;
    morph(root, draw(2), { isDirty: (el) => el.contains(choice) });
    expect(document.querySelector(picked)!.matches(":checked")).toBe(false);
  });
});

describe("forms of other actions", () => {
  type Names = [key: string, fieldId: string];

  const post = (action: string, [key, id]: Names, text = action): string =>
    `<form data-next-action="${action}"${key && ` data-next-key="${key}"`}>` +
    `<input name="text"${id && ` id="${id}"`} value="${text}">` +
    `<input type="file"></form>`;
  const both = (names: Names): string =>
    `<div>${post("rename", names)}${post("delete", names)}<p>note</p></div>`;
  const of = (action: string): HTMLFormElement =>
    document.querySelector(`[data-next-action=${action}]`)!;
  const textOf = (action: string): string =>
    of(action).querySelector<HTMLInputElement>("[name=text]")!.value;

  const cases: [name: string, names: Names][] = [
    ["one key, one field id", ["1", "id_text"]],
    ["one key, no field id", ["1", ""]],
    ["no key, one field id", ["", "id_text"]],
    ["no key, no field id", ["", ""]],
  ];

  function mountTyped(names: Names): Element {
    const root = mount(both(names));
    for (const el of root.querySelectorAll<HTMLInputElement>("[name=text]"))
      el.value = `typed ${el.value}`;
    return root;
  }

  it.each(cases)("the first one leaves alone, %s", (_name, names) => {
    const root = mountTyped(names);
    const [, second, note] = root.children;
    const [text, file] = second!.children;
    const move = vi.fn();
    morph(root, `<div>${post("delete", names)}<p>note</p></div>`, { isDirty, move });
    expect([...root.children]).toEqual([second, note]);
    expect([...second!.children]).toEqual([text, file]);
    expect(textOf("delete")).toBe("typed delete");
    expect(move).not.toHaveBeenCalled();
  });

  it.each(cases)("each keeps its text in another order, %s", (_name, names) => {
    const root = mountTyped(names);
    const [first, second, note] = root.children;
    const swapped = post("delete", names) + post("rename", names);
    morph(root, `<div>${swapped}<p>note</p></div>`, { isDirty });
    expect([...root.children]).toEqual([second, first, note]);
    expect([textOf("rename"), textOf("delete")]).toEqual([
      "typed rename",
      "typed delete",
    ]);
  });

  it.each(cases)("one never becomes the other, %s", (_name, names) => {
    const root = mount(`<div>${post("rename", names)}<p>note</p></div>`);
    const [old, note] = root.children;
    const input = old!.querySelector("input")!;
    input.focus();
    input.value = "typed";
    morph(root, `<div>${post("delete", names)}<p>note</p></div>`);
    expect(root.children.item(1)).toBe(note);
    expect(old!.isConnected).toBe(false);
    expect(textOf("delete")).toBe("delete");
  });

  it.each(cases)("a new answer of one action keeps its form, %s", (_name, names) => {
    const root = mount(`<div>${post("rename", names)}</div>`);
    const old = of("rename");
    const input = old.querySelector("input")!;
    input.focus();
    input.value = "typed";
    const errors = "><ul><li>Required</li></ul>";
    const answer = post("rename", names, "").replace(">", errors);
    morph(root, `<div>${answer}</div>`);
    expect(of("rename")).toBe(old);
    expect(old.querySelector("ul")!.textContent).toBe("Required");
    expect(document.activeElement).toBe(input);
    expect(input.value).toBe("typed");
  });

  it.each([
    ["a record", ' data-next-record="r"'],
    ["a key and a record", ' data-next-key="1" data-next-record="r"'],
  ])("an answer for %s keeps its form, its focus and its text", (_name, attrs) => {
    const draw = (errors: string, text: string): string =>
      `<li><form data-next-action="edit"${attrs}>${errors}` +
      `<input name="text" id="id_text" value="${text}"></form></li>`;
    const root = mount(draw("", "saved"));
    const [old] = root.children;
    const input = root.querySelector("input")!;
    input.focus();
    input.value = "typed";
    for (const errors of ["<ul><li>Required</li></ul>", "", "<p>Saved</p>"]) {
      morph(root, draw(errors, "server"), { isDirty });
      expect(root.firstElementChild).toBe(old);
      expect(document.activeElement).toBe(input);
      expect([input.value, input.defaultValue]).toEqual(["typed", "server"]);
    }
  });

  it("a row is found by its id and not by the action every row posts to", () => {
    const row = (id: string): string =>
      `<li id="${id}"><form data-next-action="delete"><button>x</button></form></li>`;
    const rows = [row("a"), row("b"), row("c")];
    const root = mount(`<ul>${rows.join("")}</ul>`);
    const [, b, c] = root.children;
    morph(root, `<ul>${row("b")}${row("c")}</ul>`);
    expect([...root.children]).toEqual([b, c]);
  });

  it("a form is found by its id and not by the action it shares", () => {
    const own = (id: string): string =>
      `<form id="${id}" data-next-action="rename"><input name="text"></form>`;
    const root = mount(`<div>${own("a")}${own("b")}</div>`);
    const second = root.children.item(1);
    morph(root, `<div>${own("b")}</div>`);
    expect([...root.children]).toEqual([second]);
  });

  it("two lists with the same keys share no form", () => {
    const listOf = (action: string, ...keys: string[]): string =>
      `<ul>${keys
        .map((key) => `<li>${post(action, [key, "id_text"])}</li>`)
        .join("")}</ul>`;
    const kept = listOf("product", "1", "2");
    const root = mount(`<div>${listOf("order", "1", "2")}${kept}</div>`);
    for (const el of root.querySelectorAll<HTMLInputElement>("[name=text]"))
      el.value = `typed ${el.value}`;
    const products = root.children.item(1);
    morph(root, `<div>${listOf("order")}${kept}</div>`, { isDirty });
    expect(root.children.item(1)).toBe(products);
    expect(products!.querySelectorAll("li")).toHaveLength(2);
    expect(textOf("product")).toBe("typed product");
  });
});

describe("two lists with the same row keys", () => {
  const row = (key: number, text: string): string =>
    `<li data-next-key="${key}"><input name="text" value="${text}"></li>`;
  const listOf = (attr: string, name: string, ...keys: number[]): string =>
    `<ul ${attr}="${name}">${keys.map((key) => row(key, name)).join("")}</ul>`;
  const itself = (html: string): string => html;
  const inside = (html: string): string => html && `<section>${html}</section>`;

  it.each([
    ["a key", "data-next-key", itself],
    ["a zone", "data-next-zone", itself],
    ["a zone in an element", "data-next-zone", inside],
  ])("share no row once each has %s of its own", (_name, attr, wrap) => {
    const products = wrap(listOf(attr, "product", 1, 2));
    for (const orders of [listOf(attr, "order"), ""]) {
      const root = mount(`<div>${wrap(listOf(attr, "order", 1, 2))}${products}</div>`);
      const kept = [...root.querySelectorAll("ul")].at(-1);
      root.querySelector("input")!.value = "typed for order";
      morph(root, `<div>${wrap(orders)}${products}</div>`, { isDirty });
      expect([...root.querySelectorAll("ul")].at(-1)).toBe(kept);
      expect(texts()).toEqual({ 1: "product", 2: "product" });
    }
  });
});

describe("zones", () => {
  const zone = (name: string, text = name): string =>
    `<div data-next-zone="${name}"><input name="q" id="id_q" value="${text}"></div>`;
  const zoneOf = (name: string): Element =>
    document.querySelector(`[data-next-zone=${name}]`)!;
  const note = "<p>note</p>";

  function mountTyped(...names: string[]): [root: Element, zones: Element[]] {
    const root = mount(`<div>${names.map((name) => zone(name)).join("")}${note}</div>`);
    for (const el of root.querySelectorAll("input")) el.value = `typed ${el.value}`;
    return [root, [...root.children]];
  }
  const shown = (): string[] =>
    [...document.querySelectorAll("input")].map((el) => el.value);

  it("trade places with their text", () => {
    const [root, [a, b, last]] = mountTyped("a", "b");
    morph(root, `<div>${zone("b")}${zone("a")}${note}</div>`, { isDirty });
    expect([...root.children]).toEqual([b, a, last]);
    expect(shown()).toEqual(["typed b", "typed a"]);
  });

  it("stay in place without a move once one ahead of them goes", () => {
    const [root, [, b, last]] = mountTyped("a", "b");
    const move = vi.fn();
    morph(root, `<div>${zone("b")}${note}</div>`, { isDirty, move });
    expect([...root.children]).toEqual([b, last]);
    expect(shown()).toEqual(["typed b"]);
    expect(move).not.toHaveBeenCalled();
  });

  it("leave the elements after them alone once another one takes their place", () => {
    const [root, [a, last]] = mountTyped("a");
    morph(root, `<div>${zone("b")}${note}</div>`, { isDirty });
    expect(root.lastElementChild).toBe(last);
    expect(a!.isConnected).toBe(false);
    expect(shown()).toEqual(["b"]);
  });

  it("keep the focus, the caret and the scroll while others come and go", () => {
    const [root] = mountTyped("a", "b");
    const kept = zoneOf("b");
    const input = kept.querySelector("input")!;
    input.focus();
    input.setSelectionRange(1, 3);
    kept.scrollTop = 40;
    morph(root, `<div>${zone("b", "server")}${zone("c")}${note}</div>`);
    expect(zoneOf("b")).toBe(kept);
    expect(document.activeElement).toBe(input);
    expect([input.value, input.selectionStart, input.selectionEnd]).toEqual([
      "typed b",
      1,
      3,
    ]);
    expect(kept.scrollTop).toBe(40);
  });

  it("come and go in an outer one that keeps the rest", () => {
    const outer = (inner: string): string =>
      `<section data-next-zone="wall">${inner}<div><input name="s"></div></section>`;
    const root = mount(outer(""));
    const search = root.querySelector("input")!;
    search.value = "typed";
    for (const inner of [zone("a"), zone("a", "newer"), ""]) {
      morph(root, outer(inner), { isDirty });
      expect(root.querySelector("[name=s]")).toBe(search);
      expect(root.querySelectorAll("[data-next-zone=a]")).toHaveLength(inner ? 1 : 0);
    }
    expect(search.value).toBe("typed");
  });
});

describe("a kept element", () => {
  const kept = (attrs: string, text: string): string =>
    `<div${attrs} data-next-keep>${text}</div>`;
  const plain = (attrs: string, text: string): string => `<div${attrs}>${text}</div>`;

  it.each([
    ["leaves for a plain one, by id", kept(' id="a"', "old"), plain("", "new")],
    [
      "leaves for a plain one of its id",
      kept(' id="a"', "old"),
      plain(' id="a"', "new"),
    ],
    [
      "leaves for a plain one, by key",
      kept(' data-next-key="a"', "old"),
      plain("", "new"),
    ],
    ["leaves for a plain one, without a name", kept("", "old"), plain("", "new")],
    ["leaves for one of another id", kept(' id="a"', "old"), kept(' id="b"', "new")],
    [
      "leaves for one of another key",
      kept(' data-next-key="a"', "old"),
      kept(' data-next-key="b"', "new"),
    ],
    ["takes no plain one of its id", plain(' id="a"', "old"), kept(' id="a"', "new")],
    ["leaves for another tag", kept(' id="a"', "old"), "<p>new</p>"],
  ])("%s", (_name, was, now) => {
    const root = mount(`<section>${was}</section>`);
    const old = root.firstElementChild;
    const removed = vi.fn();
    old!.addEventListener("next:removed", removed);
    morph(root, `<section>${now}</section>`);
    expect([root.textContent, root.children.length]).toEqual(["new", 1]);
    expect(root.firstElementChild).not.toBe(old);
    expect(removed).toHaveBeenCalledOnce();
  });

  it.each([
    ["by id", ' id="a"'],
    ["by key", ' data-next-key="a"'],
    ["without a name", ""],
  ])("stays while the server renders it, %s, past a new neighbour", (_name, attrs) => {
    const root = mount(`<section>${kept(attrs, "live")}</section>`);
    const chart = root.firstElementChild;
    morph(root, `<section><div>report </div>${kept(attrs, "server")}</section>`);
    expect(root.textContent).toBe("report live");
    expect(root.lastElementChild).toBe(chart);
    morph(root, `<section>${kept(attrs, "server")}</section>`);
    expect([...root.children]).toEqual([chart]);
    expect(root.textContent).toBe("live");
  });

  it("without a name leaves the elements after it alone as it goes", () => {
    const root = mount(`<section>${kept("", "old")}<p>note</p></section>`);
    const note = root.lastElementChild;
    morph(root, "<section><div>new</div><p>note</p></section>");
    expect(root.lastElementChild).toBe(note);
  });
});

describe("the root of a morph", () => {
  it.each([
    ["of another key", shared(1, "A"), shared(2, "B")],
    [
      "of another kept id",
      '<div id="a" data-next-keep>A</div>',
      '<div id="b" data-next-keep>B</div>',
    ],
  ])("%s is replaced and says it is removed", (_name, was, now) => {
    const root = mount(was);
    const removed = vi.fn();
    root.addEventListener("next:removed", removed);
    const result = morph(root, now);
    expect(result).not.toBe(root);
    expect([...document.body.children]).toEqual([result]);
    expect(result.isEqualNode(mount(now))).toBe(true);
    expect(removed).toHaveBeenCalledOnce();
  });

  it("of one key is the same element", () => {
    const root = mount(shared(1, "A"));
    expect(morph(root, shared(1, "B"))).toBe(root);
    expect(texts()).toEqual({ 1: "B" });
  });
});

describe("the neighbours of a replaced record", () => {
  it.each([
    ["a key", ' data-next-key="1"', ' data-next-key="2"'],
    ["a kept id", ' id="a" data-next-keep', ' id="b" data-next-keep'],
  ])("keep their elements, %s", (_name, was, now) => {
    const draw = (attrs: string): string =>
      `<main><div${attrs}>record</div> <p>note</p><input name="q" value=""></main>`;
    const root = mount(draw(was));
    const [old, note, search] = root.children;
    (search as HTMLInputElement).value = "typed";
    const removed: EventTarget[] = [];
    root.addEventListener("next:removed", (event) => removed.push(event.target!));
    morph(root, draw(now), { isDirty });
    expect([...root.children].slice(1)).toEqual([note, search]);
    expect((search as HTMLInputElement).value).toBe("typed");
    expect(removed).toEqual([old]);
  });
});

describe("the rows around the forms of records", () => {
  type Layout = readonly [gap: string, row: Draw];

  const header = "<li><b>header</b></li>";
  const draw = ([gap, row]: Layout, rows: (number | string)[]): string =>
    `<ul>${gap}${rows
      .map((one) => (typeof one === "string" ? one : row(one, `text ${one}`)))
      .join(gap)}${gap}</ul>`;
  const layouts = ["", "\n  "].flatMap((gap): Layout[] => [
    [gap, wrapped],
    [gap, inRow(saved)],
  ]);

  // Runs the morph with the field of a row in focus, and tells what it moved and removed.
  function run(
    layout: Layout,
    before: (number | string)[],
    after: (number | string)[],
    focused: number,
  ): [root: Element, moved: Node[], removed: EventTarget[]] {
    const root = mount(draw(layout, before));
    field(focused).focus();
    field(focused).value = "typed";
    field(focused).setSelectionRange(1, 3);
    const moved: Node[] = [];
    const removed: EventTarget[] = [];
    root.addEventListener("next:removed", (event) => removed.push(event.target!));
    morph(root, draw(layout, after), {
      isDirty,
      move(parent, node, ahead) {
        moved.push(node);
        parent.insertBefore(node, ahead);
      },
    });
    return [root, moved, removed];
  }

  it.each<[string, (number | string)[], (number | string)[]]>([
    ["the first one", [1, 2, 3, 4], [2, 3, 4]],
    ["one in the middle", [1, 2, 3, 4], [1, 3, 4]],
    ["the last one", [2, 3, 4, 5], [2, 3, 4]],
    ["several at once", [1, 2, 5, 6, 3, 4], [3, 4]],
    ["one ahead of a header", [1, 2, header, 3, 4], [2, header, 3, 4]],
    ["one behind a header", [header, 1, 2, 3, 4], [header, 2, 3, 4]],
  ])("stay where they are as %s goes", (_name, before, after) => {
    for (const layout of layouts) {
      const [root, moved, removed] = run(layout, before, after, 4);
      expect(moved).toEqual([]);
      expect(removed).toHaveLength(before.length - after.length);
      expect(new Set(removed).size).toBe(removed.length);
      const shown = [...root.children].map((row) => row.querySelector("form"));
      expect(shown.map(keyOf)).toEqual(
        after.map((row) => (row === header ? undefined : String(row))),
      );
      const input = field(4);
      expect(document.activeElement).toBe(input);
      expect([input.value, input.selectionStart, input.selectionEnd]).toEqual([
        "typed",
        1,
        3,
      ]);
    }
  });

  it("move by one as two trade places", () => {
    for (const layout of layouts) {
      const [root, moved, removed] = run(layout, [1, 2, 3, 4, 5], [2, 1, 3, 4, 5], 4);
      expect(moved).toEqual([root.children.item(0)]);
      expect(removed).toEqual([]);
      expect(Object.keys(texts())).toHaveLength(5);
    }
  });

  it.each<[string, number[]]>([
    ["at the end", [2, 3, 4, 9]],
    ["on top", [9, 2, 3, 4]],
    ["between", [2, 9, 3, 4]],
  ])("keep their records as one goes and one comes %s", (_name, after) => {
    for (const layout of layouts) {
      const [, moved] = run(layout, [1, 2, 3, 4], after, 4);
      expect(moved).toEqual([]);
      const own = after.map((key) => [key, key === 4 ? "typed" : `text ${key}`]);
      expect(texts()).toEqual(Object.fromEntries(own));
    }
  });

  it("keep an element whose record another one replaces in its place", () => {
    const section = (key: number): string =>
      `<main><section>${shared(key, "a")}<input name="s"></section><p>end</p></main>`;
    const root = mount(section(1));
    const [old, end] = root.children;
    const search = root.querySelector<HTMLInputElement>("[name=s]")!;
    search.value = "typed";
    old!.scrollTop = 30;
    morph(root, section(2), { isDirty });
    expect([...root.children]).toEqual([old, end]);
    expect(root.querySelector("[name=s]")).toBe(search);
    expect([search.value, old!.scrollTop]).toEqual(["typed", 30]);
  });

  it("step over an element that holds ids the server draws anew alone", () => {
    const block = (id: string): string =>
      `<li><div id="${id}" data-next-boundary="${id}"></div></li>`;
    const root = mount(draw(["", wrapped], [block("b-1a-1"), 2, 3]));
    const [old] = root.children;
    morph(root, draw(["", wrapped], [2, block("b-2b-1"), 3]));
    expect(root.children.item(1)).toBe(old);
  });
});

describe("an id the server draws anew", () => {
  it("rebuilds nothing", () => {
    const draw = (...ids: string[]): string =>
      `<div>${ids
        .map(
          (id) =>
            `<div id="${id}" data-next-boundary="${id}"><textarea></textarea></div>`,
        )
        .join("")}</div>`;
    const root = mount(draw("b-1a-1", "b-1a-2"));
    const old = [...root.querySelectorAll("*")];
    morph(root, draw("b-2b-1", "b-2b-2"));
    expect([...root.querySelectorAll("*")]).toEqual(old);
    expect([...root.children].map((el) => el.id)).toEqual(["b-2b-1", "b-2b-2"]);
  });

  it("keeps the text of a field", () => {
    const draw = (id: string): string =>
      `<form data-next-key="1"><input name="text" id="${id}" value=""></form>`;
    const root = mount(draw("id_text"));
    field(1).value = "typed";
    morph(root, draw("id_1-text"), { isDirty });
    expect([field(1).value, field(1).id]).toEqual(["typed", "id_1-text"]);
  });
});

describe("the cost of a list", () => {
  // Every step along the old nodes reads the next sibling.
  function steps(draw: Draw, before: number[], after: number[]): number {
    const root = mount(list(draw, ...before));
    const options: MorphOptions = {};
    const html = list(draw, ...after);
    const read = vi.spyOn(Node.prototype, "nextSibling", "get");
    morph(root, html, options);
    const reads = read.mock.calls.length;
    read.mockRestore();
    expect(document.querySelectorAll("form")).toHaveLength(after.length);
    return reads;
  }

  const range = (from: number, count: number): number[] =>
    Array.from({ length: count }, (_, index) => from + index);

  it.each([
    ["the next page of forms", shared, 1000],
    ["the next page of rows around forms", wrapped, 1000],
    ["the same forms", shared, 0],
    ["the first form gone", shared, 1],
    ["the first row around a form gone", wrapped, 1],
    ["the first form of a saved record gone", inRow(saved), 1],
  ])("grows with its length alone, %s", (_name, draw, from) => {
    const few = steps(draw, range(0, 10), range(from, 10));
    const many = steps(draw, range(0, 100), range(from, 100));
    expect(many).toBeLessThanOrEqual(few * 11);
  });
});
