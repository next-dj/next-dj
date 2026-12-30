import { readFileSync } from "node:fs";
import { join } from "node:path";
import eslint from "@eslint/js";
import { buildSync } from "esbuild";
import tseslint from "typescript-eslint";
import vitest from "@vitest/eslint-plugin";
import prettier from "eslint-config-prettier";

const TS_SOURCES = [
  "next/client/*.ts",
  "next/client/entries/*.ts",
  "vitest.config.ts",
  "eslint.config.mjs",
  "next/client/build.mjs",
];

const LABELS = {
  selector: "LabeledStatement[label.name!='TEST']",
  message: "Only the TEST label is allowed, it marks a harness seam.",
};

const LOCATION =
  ":matches(Identifier[name='location'], MemberExpression[property.name='location'])";
const calls = (names) =>
  `CallExpression > MemberExpression.callee:matches([property.name=/^(${names})$/], [property.value=/^(${names})$/])`;
const LEAVES = [
  `${calls("assign|replace|reload")} > ${LOCATION}.object`,
  `AssignmentExpression > MemberExpression.left > ${LOCATION}.object`,
  `AssignmentExpression > ${LOCATION}.left`,
  `VariableDeclarator > ${LOCATION}.init`,
  `${calls("go|back|forward")} > Identifier.object[name=/^(history|navigation)$/]`,
  `${calls("navigate|reload|traverseTo")} > Identifier.object[name='navigation']`,
  `${calls("open")} > Identifier.object[name=/^(window|globalThis)$/]`,
  calls("submit|requestSubmit"),
].map((selector) => ({ selector, message: "Leave the page through leave.ts." }));
const LEAVE_ADAPTERS = {
  selector: "ImportSpecifier[imported.name=/^default(Navigate|Reload)$/]",
  message: "Only partial.ts hands the leave adapters over, to leave.ts.",
};

// The modules that run in the runtime bundle, read off the bundles build.mjs makes. One
// that several of them take a piece of belongs to the one that takes the most.
function runtimeModules() {
  const script = readFileSync(
    join(import.meta.dirname, "next/client/build.mjs"),
    "utf8",
  );
  const named = script.matchAll(/"(next\/client\/[\w/]+\.ts)"/g);
  const entries = Array.from(named, ([, entry]) => entry);
  const { metafile } = buildSync({
    entryPoints: entries,
    absWorkingDir: import.meta.dirname,
    bundle: true,
    minify: true,
    target: "es2022",
    outdir: "dist",
    write: false,
    metafile: true,
    dropLabels: ["TEST"],
    logLevel: "silent",
  });
  const most = new Map();
  for (const { entryPoint, inputs } of Object.values(metafile.outputs))
    for (const [file, { bytesInOutput }] of Object.entries(inputs))
      if (bytesInOutput > (most.get(file)?.bytes ?? 0))
        most.set(file, { bytes: bytesInOutput, entryPoint });
  return [...most]
    .filter(([, { entryPoint }]) => entryPoint === "next/client/next.ts")
    .map(([file]) => file);
}

// What protocol.ts keeps state behind, which a chunk would import a copy of.
const STATEFUL = {
  group: ["**/protocol"],
  importNames: [
    "step",
    "stamp",
    "stamped",
    "now",
    "markBusy",
    "isBusy",
    "rested",
    "rest",
  ],
  allowTypeImports: true,
  message: "A chunk gets a copy of its state. Take it from the kernel or the deps.",
};

export default tseslint.config(
  {
    ignores: [
      "node_modules/**",
      ".venv/**",
      ".uv-cache/**",
      "htmlcov/**",
      "**/coverage/**",
      "dist/**",
      "docs/_build/**",
      "**/*.min.js",
    ],
  },
  {
    files: TS_SOURCES,
    extends: [
      eslint.configs.recommended,
      tseslint.configs.strictTypeChecked,
      tseslint.configs.stylisticTypeChecked,
      prettier,
    ],
    languageOptions: {
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
    rules: {
      "@typescript-eslint/switch-exhaustiveness-check": "error",
      "@typescript-eslint/consistent-type-imports": "error",
      // House idiom: `() => void expr` shorthand for fire-and-forget seams.
      "@typescript-eslint/no-confusing-void-expression": "off",
      "@typescript-eslint/restrict-template-expressions": [
        "error",
        { allowNumber: true },
      ],
      // The window-exposed Next API is a deliberate static-only class.
      "@typescript-eslint/no-extraneous-class": ["error", { allowStaticOnly: true }],
      // Morph hooks return `boolean | void` so implicit-void callbacks fit.
      "@typescript-eslint/no-invalid-void-type": "off",
      // A TEST label marks a harness seam the shipped build drops, never a jump target.
      "no-unused-labels": "off",
      "no-restricted-syntax": ["error", LABELS],
    },
  },
  {
    files: ["next/client/*.ts", "next/client/entries/*.ts"],
    ignores: ["next/client/*.test.ts", "next/client/adapters.ts"],
    rules: {
      "no-restricted-syntax": ["error", LABELS, ...LEAVES, LEAVE_ADAPTERS],
    },
  },
  {
    files: ["next/client/partial.ts"],
    rules: { "no-restricted-syntax": ["error", LABELS, ...LEAVES] },
  },
  {
    files: ["next/client/*.ts", "next/client/entries/*.ts"],
    ignores: [
      "next/client/*.test.ts",
      "next/client/test-doubles.ts",
      ...runtimeModules(),
    ],
    rules: {
      "@typescript-eslint/no-restricted-imports": ["error", { patterns: [STATEFUL] }],
    },
  },
  {
    files: ["eslint.config.mjs", "next/client/build.mjs"],
    extends: [tseslint.configs.disableTypeChecked],
  },
  {
    files: ["next/client/*.test.ts"],
    plugins: { vitest },
    rules: {
      ...vitest.configs.recommended.rules,
      // Tests assert presence with !, stub seams with empty and awaitless
      // async functions, and reach into internals the unsafe family flags.
      "@typescript-eslint/no-non-null-assertion": "off",
      "@typescript-eslint/require-await": "off",
      "@typescript-eslint/no-empty-function": "off",
      "@typescript-eslint/no-unnecessary-condition": "off",
      "@typescript-eslint/no-unsafe-assignment": "off",
      "@typescript-eslint/no-unsafe-argument": "off",
      "@typescript-eslint/no-unsafe-member-access": "off",
      "@typescript-eslint/no-unsafe-call": "off",
      "@typescript-eslint/no-unsafe-return": "off",
    },
  },
  {
    files: ["next/client/morph.bugs.test.ts"],
    rules: {
      // The bug checklist drives a table whose assertions live in a `verify`
      // callback, so the rule is taught to count it as an assertion site.
      "vitest/expect-expect": ["error", { assertFunctionNames: ["expect", "verify"] }],
    },
  },
);
