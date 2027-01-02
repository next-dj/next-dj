import eslint from "@eslint/js";
import tseslint from "typescript-eslint";
import vitest from "@vitest/eslint-plugin";
import prettier from "eslint-config-prettier";

const TS_SOURCES = [
  "next/client/*.ts",
  "next/client/entries/*.ts",
  "vitest.config.ts",
  "eslint.config.mjs",
  "next/client/*.mjs",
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
const ADDRESSES = [
  "MemberExpression[property.name=/^(pushState|replaceState|scrollRestoration)$/]",
  `MemberExpression[property.name=/^(href|pathname|search|hash)$/] > ${LOCATION}.object`,
  `CallExpression[callee.name='String'] > ${LOCATION}.arguments`,
  `${calls("toString")} > ${LOCATION}.object`,
].map((selector) => ({
  selector,
  message: "Ask pages.ts for an address and write the history through it.",
}));
const HISTORY_STATE = {
  selector:
    "MemberExpression[property.name='state'] > :matches(Identifier[name='history'], MemberExpression[property.name='history']).object",
  message:
    "Only pages.ts reads the state of an entry, through the history it is given.",
};
const HISTORY_ADAPTER = {
  selector: "ImportSpecifier[imported.name='defaultHistory']",
  message: "Only partial.ts hands the history adapter over, to pages.ts.",
};

// By its type, as a document goes by any name. Every node has the base of its document.
const documentAddress = {
  meta: {
    type: "problem",
    schema: [],
    messages: {
      ask: "Ask pages.ts for an address, the document may show another page.",
    },
  },
  create({ report, sourceCode }) {
    const { getTypeAtLocation } = sourceCode.parserServices;
    const check = (key, holder) => {
      if (!/^(URL|documentURI|baseURI)$/.test(key.name)) return;
      const type = getTypeAtLocation(holder);
      const isDocument = ({ symbol }) => symbol?.name === "Document";
      if (key.name === "baseURI" || (type.types ?? [type]).some(isDocument))
        report({ node: key, messageId: "ask" });
    };
    return {
      MemberExpression: ({ property, object }) => check(property, object),
      "ObjectPattern > Property": ({ key, parent }) => check(key, parent),
    };
  },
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
    plugins: { client: { rules: { "document-address": documentAddress } } },
    rules: {
      "client/document-address": "error",
      "no-restricted-syntax": [
        "error",
        LABELS,
        ...LEAVES,
        LEAVE_ADAPTERS,
        ...ADDRESSES,
        HISTORY_STATE,
        HISTORY_ADAPTER,
      ],
    },
  },
  {
    files: ["next/client/partial.ts"],
    rules: {
      "no-restricted-syntax": ["error", LABELS, ...LEAVES, ...ADDRESSES, HISTORY_STATE],
    },
  },
  {
    files: ["next/client/pages.ts"],
    rules: {
      "no-restricted-syntax": [
        "error",
        LABELS,
        ...LEAVES,
        LEAVE_ADAPTERS,
        ...ADDRESSES,
        HISTORY_ADAPTER,
      ],
    },
  },
  {
    // The harness plays the browser.
    files: ["next/client/test-doubles.ts"],
    rules: { "no-restricted-syntax": ["error", LABELS, ...LEAVES, LEAVE_ADAPTERS] },
  },
  {
    // The owner, the parsing of a URL a server spelled, and those that ask what the
    // browser would load or jump to by itself.
    files: ["pages", "protocol", "router", "wire", "defer", "test-doubles"].map(
      (name) => `next/client/${name}.ts`,
    ),
    rules: { "client/document-address": "off" },
  },
  {
    files: ["eslint.config.mjs", "next/client/*.mjs"],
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
