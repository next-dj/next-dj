import { expect, it, vi } from "vitest";
import "./next";
// Evaluates the dev chunk's entry, as the runtime does once it fetched it.
import "./entries/dev";
import { createDiagnostics } from "./diagnostics";

const win = globalThis as unknown as {
  Next: {
    _init(context: Record<string, unknown>): void;
    _extend(name: "dev", install: () => unknown, build: string): void;
  };
};

it("hands the dev channel to the runtime as it evaluates", async () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  document.body.innerHTML = '<div data-next-zone="z" data-next-defer="soon"></div>';
  win.Next._init({ $dev: true });
  // The diagnostics are attached once the loaded chunk resolves, then check the page.
  await Promise.resolve();
  expect(warn).toHaveBeenCalledWith(expect.stringContaining('data-next-defer="soon"'));
});

it("keeps the first dev channel when a second copy of the chunk hands one over", async () => {
  vi.spyOn(console, "warn").mockImplementation(() => undefined);
  const second = { attrs: vi.fn() };
  win.Next._extend("dev", () => second, "test");
  document.body.innerHTML = '<div data-next-zone="z" data-next-defer="soon"></div>';
  win.Next._init({ $dev: true });
  await Promise.resolve();
  expect(second.attrs).not.toHaveBeenCalled();
});

it("warns about a malformed $csrf payload the runtime ignored, once", () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  document.body.innerHTML = "";
  createDiagnostics().attrs(document);
  createDiagnostics({ $csrf: { header: "X-CSRFToken", token: "ok" } }).attrs(document);
  expect(warn).not.toHaveBeenCalled();
  const diagnostics = createDiagnostics({ $csrf: { header: "X-CSRFToken" } });
  diagnostics.attrs(document);
  diagnostics.attrs(document);
  expect(warn).toHaveBeenCalledExactlyOnceWith(expect.stringContaining("$csrf"));
});

it.each([
  ['<a href="/x/" data-next-layer="x" data-next-history="off"></a>', []],
  [
    '<a href="/x/" data-next-layer="x" data-next-history="push"></a>',
    ['data-next-history="push" is not a recognised value'],
  ],
  // A script may hand any element to layers.open as the opener.
  ['<button data-next-history="off"></button>', []],
])("warns about the history mark %s the runtime ignores", (html, messages) => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  document.body.innerHTML = html;
  createDiagnostics().attrs(document);
  expect(warn.mock.calls).toEqual(
    messages.map((message) => [expect.stringContaining(message)]),
  );
});

// Last in the file, since it replaces the runtime the cases above used.
it("warns once when a stalled copy of the chunk evaluates after its retry", async () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  document.body.innerHTML = "";
  vi.resetModules();
  await import("./next");
  win.Next._init({
    $dev: true,
    $csrf: { header: "X-CSRFToken" },
    $chunks: { dev: "/static/next/next.dev.min.js" },
  });
  await import("./entries/dev");
  vi.resetModules();
  await import("./entries/dev");
  await Promise.resolve();
  const csrf = warn.mock.calls.filter(([text]) => String(text).includes("$csrf"));
  expect(csrf).toHaveLength(1);
});

it("shows why a server refused a token on the wrapper and in the console", () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  const el = document.createElement("div");
  el.id = "b-1";
  createDiagnostics().rejected(el, "refused\nthe token expired");
  expect(el.getAttribute("data-next-error-detail")).toBe("refused\nthe token expired");
  expect(warn).toHaveBeenCalledWith(
    expect.stringContaining("#b-1"),
    "refused\nthe token expired",
  );
});
