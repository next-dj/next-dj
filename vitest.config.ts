import { defineConfig } from "vitest/config";

export default defineConfig({
  // The build id every shipped bundle carries, fixed for the unit build.
  define: { __BUILD__: JSON.stringify("test") },
  test: {
    environment: "jsdom",
    include: ["next/client/**/*.test.ts"],
    setupFiles: ["next/client/testing/css.ts"],
    // Spies come off the shared globals (console, performance, Element.prototype)
    // after every case, so one genuine failure cannot leak a live spy into the
    // rest of the file and turn a single red into a cascade.
    restoreMocks: true,
    coverage: {
      provider: "v8",
      include: ["next/client/*.ts", "next/client/entries/*.ts"],
      exclude: ["next/client/*.test.ts"],
      // A cumulative 100% across every metric, mirroring the Python core, with no buffer.
      thresholds: {
        lines: 100,
        branches: 100,
        functions: 100,
        statements: 100,
      },
    },
  },
});
