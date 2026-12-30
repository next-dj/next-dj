// @vitest-environment node
import { readFileSync } from "node:fs";
import { buildSync } from "esbuild";
import type { BuildOptions } from "esbuild";
import { expect, it } from "vitest";

const RUNTIME = "next/client/next.ts";
// The modules that keep state of the page, of which every bundle past the first one would
// hold a copy of its own.
const STATEFUL = ["next/client/state.ts", "next/client/order.ts"];

const entries = Array.from(
  readFileSync("next/client/build.mjs", "utf8").matchAll(
    /"(next\/client\/[\w/]+\.ts)"/g,
  ),
  ([, entry]) => entry!,
);

// The stateful modules each bundle holds code of, built as the shipped bundles are.
function stateful(options: BuildOptions): Record<string, string[]> {
  const { metafile } = buildSync({
    ...options,
    bundle: true,
    minify: true,
    target: "es2022",
    outdir: "dist",
    write: false,
    metafile: true,
    dropLabels: ["TEST"],
    logLevel: "silent",
  });
  const bundles = Object.values(metafile.outputs).map(({ entryPoint, inputs }) => [
    entryPoint,
    STATEFUL.filter((file) => inputs[file]?.bytesInOutput),
  ]);
  return Object.fromEntries(bundles) as Record<string, string[]>;
}

it("keeps the state of the page in the runtime bundle alone", () => {
  const { [RUNTIME]: runtime, ...chunks } = stateful({ entryPoints: entries });
  expect(runtime).toEqual(STATEFUL);
  expect(Object.keys(chunks)).toHaveLength(entries.length - 1);
  expect(Object.entries(chunks).filter(([, files]) => files.length)).toEqual([]);
});

it.each([
  ["by itself", 'export { step } from "./state";', STATEFUL.slice(0, 1)],
  ["through the wire", 'export { Wire } from "./wire";', STATEFUL],
])("finds the state a chunk imports %s", (_name, contents, files) => {
  const stdin = { contents, resolveDir: "next/client", sourcefile: "chunk.ts" };
  expect(stateful({ stdin })).toEqual({ "next/client/chunk.ts": files });
});
