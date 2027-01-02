// Fail when a built bundle outgrows its gzip budget, or has none.
//
// The zlib of Node gives one size on every platform, where the gzip of macOS and of
// Linux differ by tens of bytes on the same file.

import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

const BUNDLES = "next/static/next";

const BUDGETS = {
  "next.min.js": 25600,
  "next.scripts.min.js": 3584,
  "next.stream.min.js": 4880,
  "next.ws.min.js": 4096,
  "next.csrf.min.js": 768,
  "next.zones.min.js": 1856,
  "next.dev.min.js": 2048,
  "next.forms.min.js": 1536,
  "next.layers.min.js": 2176,
  "next.boundaries.min.js": 4480,
  "next.reload.min.js": 2048,
  "next.more.min.js": 2048,
  "next.router.min.js": 10784,
  "next.intent.min.js": 5248,
};

const built = readdirSync(BUNDLES).filter((name) => name.endsWith(".min.js"));
for (const name of new Set([...Object.keys(BUDGETS), ...built])) {
  const budget = BUDGETS[name] ?? 0;
  const bytes = gzipSync(readFileSync(join(BUNDLES, name)), { level: 9 }).length;
  const over = bytes > budget;
  console.log(`${over ? "OVER " : ""}${name}: ${bytes} of ${budget} bytes gzip`);
  if (over) process.exitCode = 1;
}
