import { afterEach, describe, expect, it, vi } from "vitest";
import { createForms } from "./forms";
import type { FormsDeps } from "./forms";
import { resolved } from "./test-doubles";

afterEach(() => {
  vi.useRealTimers();
  document.body.innerHTML = "";
  history.replaceState(null, "", "/");
});

it("debounces on the platform clock and writes the bar through the history", () => {
  vi.useFakeTimers();
  history.replaceState(null, "", "/list/");
  document.body.innerHTML =
    '<form action="/list/" data-next-target="list">' +
    '<input name="q" data-next-trigger="input" data-next-debounce="50"></form>';
  const fetch = vi.fn();
  const detach = createForms({ fetch, abort: vi.fn() }).install(document);
  const input = document.querySelector("input")!;
  input.value = "a";
  input.dispatchEvent(new Event("input", { bubbles: true }));
  expect(fetch).not.toHaveBeenCalled();
  vi.advanceTimersByTime(50);
  expect(fetch).toHaveBeenCalledWith({
    url: resolved("/list/?q=a"),
    zone: "list",
    from: document.querySelector("form"),
    turn: "zone",
  });
  expect(location.pathname + location.search).toBe("/list/?q=a");
  detach();
});

it("leaves the bar and the wire alone for a filter whose action is malformed", () => {
  vi.useFakeTimers();
  document.body.innerHTML =
    '<form action="https://[::1" data-next-target="list">' +
    '<input name="q" data-next-trigger="input" data-next-debounce="50"></form>';
  const fetch = vi.fn();
  const detach = createForms({ fetch, abort: vi.fn() }).install(document);
  const input = document.querySelector("input")!;
  input.value = "a";
  input.dispatchEvent(new Event("input", { bubbles: true }));
  expect(() => vi.advanceTimersByTime(50)).not.toThrow();
  expect(fetch).not.toHaveBeenCalled();
  expect(location.pathname + location.search).toBe("/");
  detach();
});

it("sends no debounced filter of a form that left the page while it waited", () => {
  vi.useFakeTimers();
  history.replaceState(null, "", "/products/");
  document.body.innerHTML =
    '<form action="/products/" data-next-target="grid" data-next-debounce="300">' +
    '<input name="q" data-next-trigger="input"></form>';
  const replace = vi.fn();
  const fetch = vi.fn();
  const forms = createForms({
    fetch,
    abort: vi.fn(),
    history: { push: vi.fn(), replace },
  });
  const detach = forms.install(document);
  const input = document.querySelector("input")!;
  input.value = "abc";
  input.dispatchEvent(new Event("input", { bubbles: true }));
  document.body.innerHTML = "<h1>Another page</h1>";
  history.replaceState(null, "", "/about/");
  vi.advanceTimersByTime(300);
  detach();
  expect(replace).not.toHaveBeenCalled();
  expect(fetch).not.toHaveBeenCalled();
  expect(location.pathname).toBe("/about/");
});

it("sends no debounced validation of a form that left the page while it waited", () => {
  vi.useFakeTimers();
  document.body.innerHTML =
    '<form action="/_next/form/u/" data-next-action="u" data-next-validate ' +
    'data-next-debounce="300"><input name="title"></form>';
  const fetch = vi.fn();
  const detach = createForms({ fetch, abort: vi.fn() }).install(document);
  document
    .querySelector("input")!
    .dispatchEvent(new FocusEvent("blur", { bubbles: false }));
  document.body.innerHTML = "";
  vi.advanceTimersByTime(300);
  detach();
  expect(fetch).not.toHaveBeenCalled();
});

it("validates a group of boxes once the focus leaves all of them", () => {
  document.body.innerHTML =
    '<form action="/x/" data-next-validate><input type="checkbox" name="city" id="a">' +
    '<input type="checkbox" name="city" id="b"><input name="other" id="c"></form>';
  const fetch = vi.fn();
  const detach = createForms({ fetch, abort: vi.fn() }).install(document);
  const focus = (id: string): void => document.getElementById(id)!.focus();
  focus("a");
  focus("b");
  expect(fetch).not.toHaveBeenCalled();
  focus("c");
  expect(fetch).toHaveBeenCalledOnce();
  detach();
});

it("drops the debounced filter of a form its cancel reaches first", () => {
  vi.useFakeTimers();
  document.body.innerHTML =
    '<form action="/list/" data-next-target="list">' +
    '<input name="q" data-next-trigger="input" data-next-debounce="50"></form>';
  const fetch = vi.fn();
  const abort = vi.fn();
  const forms = createForms({ fetch, abort });
  const detach = forms.install(document);
  const input = document.querySelector("input")!;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  const form = document.querySelector("form")!;
  forms.cancel(form);
  forms.cancel(form);
  vi.advanceTimersByTime(50);
  detach();
  expect(fetch).not.toHaveBeenCalled();
  expect(abort).toHaveBeenCalledOnce();
  expect(abort.mock.calls[0]![0]).toBe(form);
});

it("leaves the address of another page alone for a form that outlived its own", () => {
  history.replaceState(null, "", "/about/");
  document.body.innerHTML =
    '<div data-next-persist="search"><form action="/products/" data-next-target="grid">' +
    '<input name="q" data-next-trigger="input"></form></div>';
  const fetch = vi.fn();
  const detach = createForms({ fetch, abort: vi.fn() }).install(document);
  const input = document.querySelector("input")!;
  input.value = "abc";
  input.dispatchEvent(new Event("input", { bubbles: true }));
  detach();
  expect(location.pathname + location.search).toBe("/about/");
  expect(fetch).toHaveBeenCalledWith({
    url: resolved("/products/?q=abc"),
    zone: "grid",
    from: document.querySelector("form"),
    turn: "zone",
  });
});

it("writes the address of the page that owns the form, a layer over another page", () => {
  history.replaceState(null, "", "/list/");
  document.body.innerHTML =
    '<form action="/sheet/" data-next-target="rows">' +
    '<input name="q" data-next-trigger="input"></form>';
  const replace = vi.fn();
  const forms = createForms({
    fetch: vi.fn(),
    abort: vi.fn(),
    history: { push: vi.fn(), replace },
    pageUrl: () => "/sheet/?old=1",
  });
  const detach = forms.install(document);
  document.querySelector("input")!.dispatchEvent(new Event("input", { bubbles: true }));
  detach();
  expect(replace).toHaveBeenCalledWith(resolved("/sheet/?q="));
});

it.each([
  ["//host.example/list/", `${location.protocol}//host.example/list/?q=a`],
  ["https://host.example/list/", "https://host.example/list/?q=a"],
])(
  "filters to the action %j as the browser resolves it, the bar left alone",
  (action, url) => {
    history.replaceState(null, "", "/list/");
    document.body.innerHTML =
      `<form action="${action}" data-next-target="list">` +
      '<input name="q" value="a" data-next-trigger="input"></form>';
    const fetch = vi.fn();
    const replace = vi.fn();
    const forms = createForms({
      fetch,
      abort: vi.fn(),
      history: { push: vi.fn(), replace },
    });
    const detach = forms.install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));
    detach();
    expect(fetch).toHaveBeenCalledWith({
      url,
      zone: "list",
      from: document.querySelector("form"),
      turn: "zone",
    });
    expect(replace).not.toHaveBeenCalled();
    expect(location.pathname + location.search).toBe("/list/");
  },
);

it.each(["https://[::1", "http://exa mple.com/"])(
  "sends no validation for a form whose action %j parses as no URL",
  (action) => {
    document.body.innerHTML =
      `<form action="${action}" data-next-action="u" data-next-validate>` +
      '<input name="title"></form>';
    const fetch = vi.fn();
    const detach = createForms({ fetch, abort: vi.fn() }).install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new FocusEvent("blur", { bubbles: false }));
    detach();
    expect(fetch).not.toHaveBeenCalled();
  },
);

describe("the rows of one repeated form", () => {
  function rows() {
    document.body.innerHTML = ["1", "2"]
      .map(
        (key) =>
          `<form id="r${key}" action="/_next/form/u/" data-next-action="u" ` +
          `data-next-key="${key}" data-next-validate="blur"><input name="t"></form>`,
      )
      .join("");
    const fetch = vi.fn<FormsDeps["fetch"]>();
    const abort = vi.fn<FormsDeps["abort"]>();
    const detach = createForms({ fetch, abort }).install(document);
    const blur = (id: string): void =>
      void document
        .querySelector(`#${id} input`)!
        .dispatchEvent(new FocusEvent("blur", { bubbles: false }));
    return { fetch, abort, detach, blur };
  }

  it("each validate under their own key and in a queue of their own", () => {
    const { fetch, abort, detach, blur } = rows();
    blur("r1");
    blur("r2");
    detach();
    const sent = fetch.mock.calls.map(([{ from, queue, key }]) => ({
      from: from.id,
      queue: (queue as Element).id,
      key,
    }));
    expect(sent).toEqual([
      { from: "r1", queue: "r1", key: "1" },
      { from: "r2", queue: "r2", key: "2" },
    ]);
    expect(abort).not.toHaveBeenCalled();
  });

  it("supersede only their own validation when one of them blurs again", () => {
    const { fetch, abort, detach, blur } = rows();
    for (const id of ["r1", "r2", "r2"]) blur(id);
    detach();
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(abort.mock.calls.map(([queue]) => (queue as Element).id)).toEqual(["r2"]);
  });
});

describe("a form in a dialog", () => {
  const FILTER =
    '<form action="/list/" data-next-target="list" data-next-trigger="input" ';
  const VALIDATED = '<form action="/_next/form/u/" data-next-validate="blur" ';
  const DEBOUNCED = 'data-next-debounce="50"';
  const LAYER = 'data-next-dialog="layer:1"';

  // Runs the steps over the one field of a dialog, then waits out any debounce.
  function sent(dialog: string, form: string, steps: ("event" | "close")[]) {
    vi.useFakeTimers();
    document.body.innerHTML = `<dialog ${dialog}>${form}><input name="q"></form></dialog>`;
    const fetch = vi.fn<FormsDeps["fetch"]>();
    const detach = createForms({ fetch, abort: vi.fn() }).install(document);
    const filters = form.startsWith(FILTER);
    for (const step of steps)
      if (step === "close") document.querySelector("dialog")!.removeAttribute("open");
      else
        document
          .querySelector("input")!
          .dispatchEvent(new Event(filters ? "input" : "blur", { bubbles: filters }));
    vi.advanceTimersByTime(50);
    detach();
    return fetch.mock.calls.length;
  }

  it.each<[string, string, ("event" | "close")[]]>([
    ["validation of the field the close blurs", VALIDATED, ["close", "event"]],
    ["validation still debounced", VALIDATED + DEBOUNCED, ["event", "close"]],
    ["filter of the field the close commits", FILTER, ["close", "event"]],
    ["filter still debounced", FILTER + DEBOUNCED, ["event", "close"]],
  ])("sends no %s once its layer closes", (_name, form, steps) => {
    expect(sent(`${LAYER} open`, form, steps)).toBe(0);
  });

  it.each<[string, string, string, ("event" | "close")[]]>([
    ["a validation of an open layer", `${LAYER} open`, VALIDATED, ["event"]],
    ["a filter of an open layer", `${LAYER} open`, FILTER + DEBOUNCED, ["event"]],
    ["a validation of the page's own dialog", "open", VALIDATED, ["close", "event"]],
    [
      "a filter of the page's own dialog",
      "open",
      FILTER + DEBOUNCED,
      ["event", "close"],
    ],
    [
      "a filter of an own dialog styled as a layer",
      "data-next-dialog open",
      FILTER + DEBOUNCED,
      ["event", "close"],
    ],
    ["a filter of a dialog opened as a popover", "popover", FILTER, ["event"]],
  ])("sends %s", (_name, dialog, form, steps) => {
    expect(sent(dialog, form, steps)).toBe(1);
  });
});
