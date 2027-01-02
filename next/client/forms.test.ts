import { afterEach, describe, expect, it, vi } from "vitest";
import type { FormsDeps } from "./forms";
import {
  SUBMITS,
  SUBMIT_PAGE,
  formsOf,
  pagesOf,
  resolved,
  submit,
} from "./test-doubles";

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
  const detach = formsOf({ fetch, abort: vi.fn() }).install(document);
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
  const detach = formsOf({ fetch, abort: vi.fn() }).install(document);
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
  const pages = pagesOf();
  const move = vi.spyOn(pages, "move");
  const fetch = vi.fn();
  const detach = formsOf({ fetch, abort: vi.fn(), pages }).install(document);
  const input = document.querySelector("input")!;
  input.value = "abc";
  input.dispatchEvent(new Event("input", { bubbles: true }));
  document.body.innerHTML = "<h1>Another page</h1>";
  history.replaceState(null, "", "/about/");
  vi.advanceTimersByTime(300);
  detach();
  expect(move).not.toHaveBeenCalled();
  expect(fetch).not.toHaveBeenCalled();
  expect(location.pathname).toBe("/about/");
});

it("sends no debounced validation of a form that left the page while it waited", () => {
  vi.useFakeTimers();
  document.body.innerHTML =
    '<form action="/_next/form/u/" data-next-action="u" data-next-validate ' +
    'data-next-debounce="300"><input name="title"></form>';
  const fetch = vi.fn();
  const detach = formsOf({ fetch, abort: vi.fn() }).install(document);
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
  const detach = formsOf({ fetch, abort: vi.fn() }).install(document);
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
  const forms = formsOf({ fetch, abort });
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
  const detach = formsOf({ fetch, abort: vi.fn() }).install(document);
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

it.each([
  ["moves the page of the form", "/sheet/", "/sheet/?old=1", "/sheet/?q=", "/list/"],
  ["moves none where it has no address", "/list/", undefined, "/list/", "/list/"],
])("%s, a layer over another page", (_name, action, url, layer, host) => {
  history.replaceState(null, "", "/list/");
  document.body.innerHTML =
    `<dialog open data-next-dialog="layer:1"><form action="${action}" ` +
    'data-next-target="rows"><input name="q" data-next-trigger="input"></form></dialog>';
  const pages = pagesOf();
  const dialog = document.querySelector("dialog")!;
  pages.open(dialog, url === undefined ? url : resolved(url));
  const fetch = vi.fn();
  const detach = formsOf({ fetch, abort: vi.fn(), pages }).install(document);
  document.querySelector("input")!.dispatchEvent(new Event("input", { bubbles: true }));
  detach();
  expect(fetch).toHaveBeenCalledWith(
    expect.objectContaining({ url: resolved(`${action}?q=`) }),
  );
  expect([pages.pathFor(dialog), pages.pathFor(document.body)]).toEqual([layer, host]);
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
    const detach = formsOf({ fetch, abort: vi.fn() }).install(document);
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
    const detach = formsOf({ fetch, abort: vi.fn() }).install(document);
    document
      .querySelector("input")!
      .dispatchEvent(new FocusEvent("blur", { bubbles: false }));
    detach();
    expect(fetch).not.toHaveBeenCalled();
  },
);

describe("the submit of a filter form", () => {
  const LIST = '<form action="/list/" data-next-target="list,count" ';
  const TRIGGERED = `${LIST} data-next-trigger="input" data-next-debounce="300">`;
  const FIELD = '<input name="q" value="a"></form>';

  // Puts a form on /list/ and logs what the runtime does for it, in order.
  function page(markup: string) {
    history.replaceState(null, "", SUBMIT_PAGE);
    document.body.innerHTML = markup;
    const log: string[] = [];
    const fetch = vi.fn<FormsDeps["fetch"]>(() => log.push("fetch"));
    const pages = pagesOf();
    const move = vi.spyOn(pages, "move");
    const forms = formsOf({ fetch, abort: () => log.push("abort"), pages });
    return { fetch, log, move, detach: forms.install(document) };
  }

  // Submits the form on the page by its button, or by Enter where it has none.
  const press = (): boolean =>
    submit(document.querySelector("form")!, document.querySelector("button"));

  const type = (): void =>
    void document
      .querySelector("input")!
      .dispatchEvent(new Event("input", { bubbles: true }));

  it.each(SUBMITS)(
    "takes only its own of the submits, %s is of the %s",
    (_name, owner, markup, url) => {
      const { fetch, move, detach } = page(markup);
      const taken = press();
      detach();
      const sent = owner === "forms" ? [resolved(url!)] : [];
      expect(taken).toBe(owner === "forms");
      expect(fetch.mock.calls.map(([request]) => request.url)).toEqual(sent);
      expect(move.mock.calls.map(([, href]) => href)).toEqual(sent);
      for (const [, , action] of move.mock.calls) expect(action).toBe("replace");
    },
  );

  it("fetches the zones the form names, for the form", () => {
    const { fetch, detach } = page(LIST + ">" + FIELD);
    press();
    detach();
    expect(fetch).toHaveBeenCalledExactlyOnceWith({
      url: resolved("/list/?q=a"),
      zone: "list,count",
      from: document.querySelector("form"),
      turn: "zone",
    });
  });

  it.each([
    ["every zone its fields name, the form naming none", "", "list,count"],
    ["the zone of the form over those of its fields", 'data-next-target="all"', "all"],
  ])("fetches %s", (_name, attrs, zone) => {
    const { fetch, detach } = page(
      `<form ${attrs}><input name="q" data-next-target="list" data-next-trigger="input">` +
        '<input name="page"><select name="sort" data-next-target="count"></select></form>',
    );
    press();
    detach();
    expect(fetch).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ zone }));
  });

  it.each([
    ["drops the send its trigger still waits with", 0, ["abort", "fetch"]],
    ["follows the request its trigger already sent", 300, ["fetch", "abort", "fetch"]],
  ])("%s and sends its own", (_name, waited, expected) => {
    vi.useFakeTimers();
    const { log, detach } = page(TRIGGERED + FIELD);
    type();
    vi.advanceTimersByTime(waited);
    press();
    vi.advanceTimersByTime(300);
    detach();
    expect(log).toEqual(expected);
  });

  it.each([
    ["the form itself", "form", 0],
    ["a link", "a", 1],
    ["no element", "template", 1],
  ])("drops the waiting send once a visit starts by %s", (_name, by, sent) => {
    vi.useFakeTimers();
    const { fetch, detach } = page(TRIGGERED + FIELD);
    document.body.insertAdjacentHTML("beforeend", "<a href='/about/'></a>");
    type();
    const trigger = document.querySelector(by);
    document.dispatchEvent(new CustomEvent("router:start", { detail: { trigger } }));
    vi.advanceTimersByTime(300);
    detach();
    expect(fetch).toHaveBeenCalledTimes(sent);
  });

  it("is not taken once the page of the form is off the screen", () => {
    const { fetch, detach } = page(TRIGGERED + FIELD);
    history.replaceState(null, "", "/about/");
    expect(press()).toBe(false);
    detach();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("is left alone once a handler of the form took it", () => {
    const { fetch, detach } = page(TRIGGERED + FIELD);
    document
      .querySelector("form")!
      .addEventListener("submit", (event) => event.preventDefault());
    press();
    detach();
    expect(fetch).not.toHaveBeenCalled();
  });
});

it("sends a select its change trigger names", () => {
  history.replaceState(null, "", "/list/");
  document.body.innerHTML =
    '<form data-next-target="list"><select name="sort" data-next-trigger="change">' +
    '<option value="new" selected>New</option></select></form>';
  const fetch = vi.fn();
  const detach = formsOf({ fetch, abort: vi.fn() }).install(document);
  document
    .querySelector("select")!
    .dispatchEvent(new Event("change", { bubbles: true }));
  detach();
  expect(fetch).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({ url: resolved("/list/?sort=new"), zone: "list" }),
  );
});

it.each([
  ["a form that posts", 'method="post"'],
  ["the form of an action", 'data-next-action="u"'],
])("sends no trigger of %s", (_name, attrs) => {
  document.body.innerHTML =
    `<form action="/_next/form/u/" ${attrs} ` +
    'data-next-target="list"><input name="csrfmiddlewaretoken" value="s">' +
    '<input name="q" id="q" data-next-trigger="input"></form>';
  const fetch = vi.fn();
  const detach = formsOf({ fetch, abort: vi.fn() }).install(document);
  document.querySelector("#q")!.dispatchEvent(new Event("input", { bubbles: true }));
  detach();
  expect(fetch).not.toHaveBeenCalled();
});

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
    const detach = formsOf({ fetch, abort }).install(document);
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
    const detach = formsOf({ fetch, abort: vi.fn() }).install(document);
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
