import { afterEach, expect, it, vi } from "vitest";
import { createForms } from "./forms";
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
  forms.cancel(document.querySelector("form")!);
  vi.advanceTimersByTime(50);
  detach();
  expect(fetch).not.toHaveBeenCalled();
  expect(abort).not.toHaveBeenCalled();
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
    expect(fetch).toHaveBeenCalledWith({ url, zone: "list", turn: "zone" });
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
