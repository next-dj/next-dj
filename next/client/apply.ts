// Envelope parsing, the built-in verbs, the custom-op registry, and script
// neutralisation before insertion. The server authors every address and verb.

import { between, fireRemoved, morph, morphRange } from "./morph";
import type { Bounds, MorphOptions } from "./morph";
import { readPatch, writeHead } from "./head";
import type { HeadPatch } from "./head";
import type { Intent, Navigation } from "./navigation";
import {
  ATTR_ACTION,
  ATTR_ADOPTED,
  ATTR_BOUNDARY,
  ATTR_KEY,
  ATTR_MORPH_EVENTS,
  ATTR_ZONE,
  HEADER_ZONE,
  asString,
  currentUrl,
  devReader,
  fire,
  isRecord,
  matching,
  webUrl,
} from "./protocol";
import type { DevFlag, Diagnostics, PartialError } from "./protocol";
import type { Navigate } from "./wire";

export interface Target {
  zone?: string;
  boundary?: string;
  slot?: string;
  body?: boolean;
  form?: string;
  field?: [string, string];
  css?: string;
}

/** The built-in verbs as a discriminated union keyed by op. */
/**
 * The parsed nodes a streamed document chunk hands over in place of `html`. They come
 * from the inert template the parser streamed in, so the markup is never parsed again.
 */
export interface Content {
  content?: DocumentFragment;
}

export interface MorphPatch extends Content {
  op: "morph";
  target?: Target;
  html?: string;
  extract?: boolean;
}

export interface ReplacePatch extends Content {
  op: "replace";
  target?: Target;
  html?: string;
}

export interface InnerPatch extends Content {
  op: "inner";
  target?: Target;
  html?: string;
}

/** How a merge row is matched against the container, the server's vocabulary. */
export type DedupeMode = "key" | "id";

export interface MergePatch {
  op: "append" | "prepend";
  target?: Target;
  html?: string;
  // The server always names the mode, and a missing one matches by data-next-key.
  dedupe?: DedupeMode;
}

export interface RemovePatch {
  op: "remove";
  target?: Target;
}

export interface RefreshPatch {
  op: "refresh";
  target?: Target;
  zone?: string;
}

export interface EventPatch {
  op: "event";
  name?: string;
  detail?: unknown;
}

export interface LayerOpenPatch {
  op: "layer.open";
  zone?: string;
  href?: string;
}

export interface LayerClosePatch {
  op: "layer.close";
  result?: unknown;
  dismiss?: boolean;
  reason?: string;
}

export interface ToastPatch {
  op: "toast";
  text?: string;
  variant?: string;
}

export interface UrlPatch {
  op: "url";
  href?: string;
  action?: string;
}

export interface VisitPatch {
  op: "visit";
  href?: string;
  external?: boolean;
}

export interface ContextPatch {
  op: "context";
  data?: unknown;
  replace?: boolean;
}

// Each key is the resolved tag value, null removing the tag and absent leaving it.
export interface MetaPatch {
  op: "meta";
  title?: unknown;
  description?: unknown;
  canonical?: unknown;
  robots?: unknown;
}

export type BuiltinPatch =
  | MorphPatch
  | ReplacePatch
  | InnerPatch
  | MergePatch
  | RemovePatch
  | RefreshPatch
  | EventPatch
  | LayerOpenPatch
  | LayerClosePatch
  | ToastPatch
  | UrlPatch
  | VisitPatch
  | ContextPatch
  | MetaPatch;

/** A custom op registered through defineOp, its payload open past the op. */
export interface CustomPatch {
  op: string;
  [extra: string]: unknown;
}

export type Patch = BuiltinPatch | CustomPatch;

// The built-in op names, kept in sync with the BuiltinPatch union. A custom op
// under a built-in name never reaches the registry, the switch claims it.
const BUILTIN_OPS = new Set<string>([
  "morph",
  "replace",
  "inner",
  "append",
  "prepend",
  "remove",
  "refresh",
  "event",
  "layer.open",
  "layer.close",
  "toast",
  "url",
  "visit",
  "context",
  "meta",
] satisfies BuiltinPatch["op"][]);

// The opt-in for the per-node morph events, on the target or any of its ancestors.
const MORPH_EVENTS = `[${ATTR_MORPH_EVENTS}]`;

const INERT = /^(application\/([\w.-]+\+)?json|text\/((x-)?template|html|plain))$/i;

// A predicate, not a boolean check, so #applyBuiltin keeps the per-op narrowing.
function isBuiltin(patch: Patch): patch is BuiltinPatch {
  return BUILTIN_OPS.has(patch.op);
}

// An op-less record is dropped at the boundary like any other malformed op.
export function isPatch(value: unknown): value is Patch {
  return isRecord(value) && typeof value.op === "string";
}

/** How an asset is inserted, the verb the loader acts on. */
export type AssetLoad = "link" | "script" | "module";

export interface Asset {
  kind: string;
  url: string;
  // The server-derived insertion verb. Absent for a custom kind with no verb.
  load?: AssetLoad;
  // The inline body of a co-located asset, absent on a URL-form asset.
  inline?: string;
  scope?: string;
}

// A wire load value outside the three verbs must not reach the asset loader.
export function isAssetLoad(value: unknown): value is AssetLoad {
  return value === "link" || value === "script" || value === "module";
}

/** Narrow an unknown wire entry to an Asset, dropping a malformed one. */
export function isAsset(value: unknown): value is Asset {
  return isWellFormedAsset(value) && isAssetLoad(value.load);
}

export interface FormMeta {
  uid: string;
  valid: boolean;
  errors: Record<string, string[]>;
}

/** The parsed wire envelope, read-only past the boundary. */
export interface Envelope {
  readonly version: string;
  readonly ops: readonly Patch[];
  readonly assets: readonly Asset[];
  readonly form: FormMeta | null;
  csrf?: { header: string; token: string };
  request_id?: string;
}

/** A custom-op handler, which pushes the elements it inserts for the mount pass. */
export type OpHandler = (
  patch: CustomPatch,
  ctx: ApplyContext,
  touched: Element[],
) => void;

export interface ApplyContext {
  dispatch: (event: string, detail: Record<string, unknown>) => void;
  mergeContext: (data: Record<string, unknown>) => void;
  root: Document;
  dev: boolean;
}

/** The layer-stack surface the applier needs, satisfied structurally by LayerStack. */
export interface LayerBridge {
  resolveZone(name: string, root: ParentNode, page?: string): Element | null;
  resolveSelector(selector: string, root: ParentNode): Element | null;
  urlFor(el: Element): string;
  open(opener: null, href?: string, zone?: string): unknown;
  close(detail: { result?: unknown; dismiss?: boolean; reason?: string }): void;
  head(patch: HeadPatch, page?: string): void;
  toast(text: string, variant: string): Element;
}

/** The history seam the navigation writes through, injectable for the jsdom harness. */
export interface HistoryAdapter {
  push(href: string, state?: unknown): void;
  replace(href: string, state?: unknown): void;
}

/** The asset and version bridge the applier consults around the ops. */
export interface AssetBridge {
  loadCss(manifest: readonly Asset[], done: () => void, zones?: string[]): void;
  loadJs(manifest: readonly Asset[]): void;
  versionMismatch(envelopeVersion: string, url: string, zones?: string[]): boolean;
}

/** A mount callback run over every inserted subtree, the DOMContentLoaded stand-in. */
export type MountCallback = (root: ParentNode) => void;

export interface MountRegistry {
  /** Run the registered callbacks over a freshly inserted subtree. */
  run(root: ParentNode): void;
}

/** The post-insert pass, next:mounted and the registry over each attached node. */
export function mountNodes(
  nodes: readonly Element[],
  registry: MountRegistry | undefined,
): void {
  for (const node of nodes) {
    if (!node.isConnected) continue;
    node.dispatchEvent(new CustomEvent("next:mounted", { bubbles: true }));
    registry?.run(node);
  }
}

/** The fetch bridge the refresh verb uses to re-GET a zone. */
export type ZoneFetch = (request: {
  url: string;
  zone: string;
  headers?: Record<string, string>;
}) => void;

// The mutable state of one apply, threaded through the ops so two overlapping applies
// (the second starting while the first defers behind loadCss) stay apart.
interface ApplyState {
  isDirty: (field: Element) => boolean;
  requestKey: string | undefined;
  page: string | undefined;
  owner: string | undefined;
  zones: string[] | undefined;
  isCurrent: ApplyOptions["isCurrent"];
  styled: boolean;
  touched: Element[];
  // The meta and url ops, held for the commit phase so their order in the envelope
  // cannot decide which history entry receives the title.
  head: HeadPatch | undefined;
  intents: Intent[];
}

/** The request context of one apply. */
export interface ApplyOptions {
  snapshot?: number | undefined;
  key?: string | undefined;
  // A safe GET may be superseded while its CSS loads, before its ops run.
  isCurrent?: ((zone?: string) => boolean) | undefined;
  // The page a safe zone GET fetched, scoping its zone patches to that page.
  page?: string | undefined;
  // The page a meta op belongs to, apart from page so a stream never scopes zones.
  owner?: string | undefined;
  zones?: string[] | undefined;
  // Nodes a snapshot keeps with the styles the page applied, see MorphOptions.styled.
  styled?: boolean | undefined;
  response?: Response | undefined;
  // Read the before-apply detail of this apply alone, after the hooks and before the
  // public event, so a caller holds or reads it without a document listener.
  inspect?: ((detail: BeforeApply) => void) | undefined;
  before?: (() => void) | undefined;
  done?: (applied: Applied) => void;
}

/** The apply hooks of the chunks, each list in the order the runtime runs it. */
export interface ApplyHooks {
  before: readonly ((detail: BeforeApply) => void)[];
  ops: readonly ((targets: readonly Element[]) => void)[];
  applied: readonly ((applied: Applied) => void)[];
}

export interface BeforeApply {
  envelope: Envelope;
  readonly response?: Response | undefined;
  readonly boundaries: Element[];
  hold: () => () => void;
}

/** The parsed envelope of one apply and whether every op of it succeeded. */
export interface Applied {
  envelope: Envelope;
  ok: boolean;
  // Set when isCurrent refused the ops, so the caller reports a drop, not a result.
  stale?: boolean;
  nodes?: readonly Element[];
}

export interface ApplyDeps {
  dispatch: (event: string, detail: Record<string, unknown>) => void;
  mergeContext: (data: Record<string, unknown>) => void;
  document?: Document;
  // The dev flag custom ops read, a getter so the owner can flip it.
  dev?: DevFlag;
  // The dev diagnostics once their chunk loads. Absent or undefined, nothing reports.
  diagnostics?: () => Diagnostics | undefined;
  // The morph dirty predicate from a request snapshot. Absent, no field is dirty.
  dirtySince?: (snapshot: number) => (field: Element) => boolean;
  // Whether an element was ever touched, carrying <details> open state past a patch.
  isTouched?: (el: Element) => boolean;
  // The four seams below are read through a call, not captured. The owner rebuilds
  // them under a live applier, and a captured instance would be the outgoing one.
  // The layer stack. Absent, zone resolve falls back to the document.
  layers?: () => LayerBridge;
  // The address bar the url verb and a layer's held push commit to, absent a no-op.
  navigation?: () => Navigation;
  // The navigation seam for the visit verb. Absent, the verb is a no-op.
  navigate?: () => Navigate;
  // The asset loader and version safeguard. Absent, ops run with no asset handling.
  assets?: () => AssetBridge;
  // The mount registry, run over inserted subtrees. Absent, only next:mounted fires.
  mount?: MountRegistry;
  // The zone re-GET used by the refresh verb. Absent, it is a no-op.
  refresh?: ZoneFetch;
  // The current URL for the version safeguard. Absent, the document location is used.
  here?: () => string;
  slot?: (target: Target) => Bounds | undefined;
  // The token store a csrf meta rotates with the form inputs. Absent, only they rotate.
  rotate?: (csrf: NonNullable<Envelope["csrf"]>) => void;
  // The hooks of the chunks, run before each public event. Absent, none run.
  hooks?: ApplyHooks;
}

// The raw wire envelope, every field still unknown until parseEnvelope narrows it.
type RawEnvelope = Record<string, unknown>;

// Narrow a form-errors record, keeping only string-array values.
function parseFormErrors(value: unknown): Record<string, string[]> {
  if (!isRecord(value)) return {};
  const errors: Record<string, string[]> = {};
  for (const [field, messages] of Object.entries(value)) {
    if (Array.isArray(messages) && messages.every((m) => typeof m === "string")) {
      errors[field] = messages;
    }
  }
  return errors;
}

// Build the typed form meta from its unknown wire value, null when absent.
function parseFormMeta(value: unknown): FormMeta | null {
  if (!isRecord(value)) return null;
  const uid = asString(value.uid) ?? "";
  const valid = value.valid === true;
  return { uid, valid, errors: parseFormErrors(value.errors) };
}

// Well-formedness is blind to the kind, since the server may register custom kinds.
export function isWellFormedAsset(
  value: unknown,
): value is { kind: string; load: AssetLoad | undefined; inline?: unknown } {
  return (
    isRecord(value) &&
    typeof value.kind === "string" &&
    (value.load === undefined || isAssetLoad(value.load)) &&
    (typeof value.url === "string" || typeof value.inline === "string")
  );
}

/** Narrow an unknown JSON value into an Envelope, collapsing absent meta. */
export function parseEnvelope(raw: unknown, diagnostics?: Diagnostics): Envelope {
  if (!isRecord(raw)) {
    throw new TypeError("partial envelope is not an object");
  }
  const wire: RawEnvelope = raw;
  const version = asString(wire.version);
  if (version === undefined) {
    throw new TypeError("partial envelope is missing version");
  }
  // Ops without a verb are dropped, so none throws mid-apply over a half-mutated DOM.
  const ops = Array.isArray(wire.ops) ? wire.ops.filter(isPatch) : [];
  const assets = Array.isArray(wire.assets) ? wire.assets.filter(isAsset) : [];
  diagnostics?.dropped(wire);
  const form = parseFormMeta(wire.form);
  const envelope: Envelope = { version, ops, assets, form };
  if (isRecord(raw.csrf)) {
    const header = asString(raw.csrf.header);
    const token = asString(raw.csrf.token);
    if (header !== undefined && token !== undefined) {
      envelope.csrf = { header, token };
    }
  }
  const requestId = asString(raw.request_id);
  if (requestId !== undefined) {
    envelope.request_id = requestId;
  }
  return envelope;
}

export class Applier {
  readonly #ops = new Map<string, OpHandler>();
  readonly #dispatch: (event: string, detail: Record<string, unknown>) => void;
  readonly #mergeContext: (data: Record<string, unknown>) => void;
  readonly #document: Document;
  readonly #dirtySince: (snapshot: number) => (field: Element) => boolean;
  readonly #isTouched: (el: Element) => boolean;
  readonly #layers: () => LayerBridge | undefined;
  readonly #navigation: () => Navigation | undefined;
  readonly #navigate: () => Navigate | undefined;
  readonly #assets: () => AssetBridge | undefined;
  readonly #mount: MountRegistry | undefined;
  readonly #refresh: ZoneFetch | undefined;
  readonly #here: () => string;
  readonly #slot: (target: Target) => Bounds | undefined;
  readonly #rotate: ApplyDeps["rotate"];
  readonly #hooks: ApplyHooks;
  readonly #dev: () => boolean;
  readonly #diagnostics: () => Diagnostics | undefined;
  readonly #holds = new Set<object>();
  readonly #queued: (() => void)[] = [];
  /** Harness seam, absent from the shipped bundles: drop every custom op and hold. */
  declare _reset: () => void;

  constructor(deps: ApplyDeps) {
    this.#dispatch = deps.dispatch;
    this.#mergeContext = deps.mergeContext;
    this.#document = deps.document ?? document;
    this.#dev = devReader(deps.dev);
    this.#diagnostics = deps.diagnostics ?? (() => undefined);
    this.#dirtySince = deps.dirtySince ?? (() => () => false);
    this.#isTouched = deps.isTouched ?? (() => false);
    this.#layers = deps.layers ?? (() => undefined);
    this.#navigation = deps.navigation ?? (() => undefined);
    this.#navigate = deps.navigate ?? (() => undefined);
    this.#assets = deps.assets ?? (() => undefined);
    this.#mount = deps.mount;
    this.#refresh = deps.refresh;
    this.#here = deps.here ?? (() => currentUrl(this.#document));
    this.#slot = deps.slot ?? (() => undefined);
    this.#rotate = deps.rotate;
    this.#hooks = deps.hooks ?? { before: [], ops: [], applied: [] };
    TEST: this._reset = () => {
      this.#ops.clear();
      this.#holds.clear();
      this.#queued.length = 0;
    };
  }

  /** Register a custom op handler under a non-built-in name. */
  defineOp(name: string, handler: OpHandler): void {
    this.#ops.set(name, handler);
  }

  /**
   * Parse and apply a wire envelope, returning the parsed form.
   *
   * The phases run in a fixed order of version, before-apply, CSS delta, ops, history
   * and head, JS delta, mount, applied, then next:navigated. CSS gates the ops, so the
   * rest runs in a continuation.
   */
  apply(raw: unknown, options: ApplyOptions = {}): Envelope {
    const { snapshot, key, page, owner = page, zones, isCurrent, done } = options;
    const envelope = parseEnvelope(raw, this.#diagnostics());
    // Captured per-apply and threaded through the ops, so two overlapping
    // applies keep their dirty predicate, request key, and touched set apart.
    const state: ApplyState = {
      isDirty: snapshot === undefined ? () => false : this.#dirtySince(snapshot),
      requestKey: key,
      page,
      owner,
      zones,
      isCurrent,
      styled: options.styled === true,
      touched: [],
      head: undefined,
      intents: [],
    };
    const roots = (op: Patch): Element[] => {
      const bounds = this.#bounds(targetOf(op));
      if (bounds) return between(bounds);
      const node = this.#resolve(targetOf(op), state);
      return node ? [node] : [];
    };
    // Resolved once for the before-apply listeners and once more after the ops, which
    // put in place the boundaries a reader of the applied page goes on to fill.
    let boundaries: Element[] | undefined;
    const detail = {
      envelope,
      response: options.response,
      get boundaries() {
        return (boundaries ??= envelope.ops.flatMap((op) =>
          roots(op).flatMap((node) => matching(node, `[${ATTR_BOUNDARY}]`)),
        ));
      },
      hold: () => {
        const token = {};
        this.#holds.add(token);
        return () => {
          if (this.#holds.delete(token))
            while (this.#holds.size === 0 && this.#queued.length > 0)
              this.#queued.shift()?.();
        };
      },
    } satisfies BeforeApply;
    // A version mismatch is a full visit instead of an apply, guarded against a
    // reload loop inside the bridge. true means the bridge took over.
    const mismatch = this.#assets()?.versionMismatch(
      envelope.version,
      this.#here(),
      zones,
    );
    if (!mismatch) {
      for (const hook of this.#hooks.before) hook(detail);
      options.inspect?.(detail);
    }
    if (mismatch || !this.#emit("partial:before-apply", detail, true)) {
      done?.({ envelope, ok: false });
      return envelope;
    }
    const runOps = (): void => {
      if (isCurrent?.() === false) {
        // partial:before-apply has fired, so a partial:applied still closes the pair.
        const stale = { envelope, ok: false, nodes: [], stale: true };
        this.#emit("partial:applied", stale, false);
        done?.(stale);
        return;
      }
      options.before?.();
      // Resolved once more for the hooks of the ops, right ahead of the first op.
      let targets: Element[] | undefined;
      for (const hook of this.#hooks.ops)
        hook((targets ??= envelope.ops.flatMap(roots)));
      boundaries = undefined;
      this.#runOps(envelope, state, done);
    };
    const gated = (): void => {
      if (this.#holds.size > 0) this.#queued.push(runOps);
      else runOps();
    };
    const assets = this.#assets();
    if (assets !== undefined) {
      assets.loadCss(envelope.assets, gated, zones);
    } else {
      gated();
    }
    return envelope;
  }

  #runOps(envelope: Envelope, state: ApplyState, done: ApplyOptions["done"]): void {
    // Opened before the ops, so a layer.close writing history folds into this commit.
    const commit = this.#navigation()?.begin();
    let applied: { envelope: Envelope; ok: boolean; nodes?: Element[] } = {
      envelope,
      ok: false,
    };
    try {
      // ok becomes false on any caught failure, and partial:applied reports it.
      let ok = true;
      const lost = (state.zones ?? [])
        .filter((zone) => state.isCurrent?.(zone) === false)
        .map((zone) => this.#resolve({ zone }, state));
      for (const op of envelope.ops) {
        // A failing op is contained, the rest apply and it surfaces as partial:error.
        try {
          const node = lost.length > 0 ? this.#resolve(targetOf(op), state) : null;
          if (lost.some((el) => el?.contains(node))) continue;
          if (!this.#timedOp(op, state)) ok = false;
        } catch (error) {
          ok = false;
          this.#opError(op, error, state.zones);
        }
      }
      // History before the head, so the entry being left keeps its own title.
      commit?.claim(state.owner);
      for (const intent of state.intents) commit?.write(intent);
      if (state.head !== undefined) this.#commitHead(state.head, state);
      if (envelope.csrf) this.#rotateCsrf(envelope.csrf);
      // JS after the ops, so the target DOM is in place. Each URL runs once.
      this.#assets()?.loadJs(envelope.assets);
      mountNodes(state.touched, this.#mount);
      applied = { envelope, ok, nodes: state.touched };
      for (const hook of this.#hooks.applied) hook(applied);
      this.#emit("partial:applied", applied, false);
    } finally {
      commit?.end();
      done?.(applied);
    }
  }

  // Applied to the stack as the ops left it. An envelope that changes the URL sets the
  // head of the page it moves to, the top of the stack, not of the page it fetched.
  #commitHead(head: HeadPatch, state: ApplyState): void {
    const layers = this.#layers();
    if (layers === undefined) writeHead(this.#document, head);
    else layers.head(head, state.intents.length > 0 ? undefined : state.owner);
  }

  // Dev times every op, production stops at the first line, one branch on the hot path.
  #timedOp(patch: Patch, state: ApplyState): boolean {
    const diagnostics = this.#diagnostics();
    const run = (): boolean => this.#applyOp(patch, state);
    return diagnostics === undefined ? run() : diagnostics.timed(patch, run);
  }

  // Returns false for an unknown verb, a thrown op is caught by the caller.
  #applyOp(patch: Patch, state: ApplyState): boolean {
    // Built-ins first, so the switch narrows each verb and the remaining patch
    // narrows to CustomPatch for the handler with no cast.
    if (isBuiltin(patch)) {
      this.#applyBuiltin(patch, state);
      return true;
    }
    // A custom op shares this apply path and ApplyContext with the built-ins.
    const handler = this.#ops.get(patch.op);
    if (handler !== undefined) {
      handler(patch, this.#context(), state.touched);
      return true;
    }
    // An unknown verb is a single skipped op, never a poisoned envelope.
    this.#opError(patch, new Error(`unknown op ${patch.op}`), state.zones);
    return false;
  }

  // The partial:error of one failed op, shared by the throw path and unknown verbs.
  #opError(patch: Patch, error: unknown, zones: string[] | undefined): void {
    const target = describeTarget(targetOf(patch));
    this.#emit(
      "partial:error",
      {
        kind: "op",
        op: patch.op,
        ...(target !== undefined ? { target } : {}),
        error,
        ...(zones !== undefined ? { zones } : {}),
      } satisfies PartialError,
      false,
    );
  }

  // A switch, not the registry, so each built-in verb keeps its static variant.
  #applyBuiltin(patch: BuiltinPatch, state: ApplyState): void {
    switch (patch.op) {
      case "morph":
        this.#morph(patch, state);
        return;
      case "replace":
        this.#replace(patch, state);
        return;
      case "inner":
        this.#inner(patch, state);
        return;
      case "append":
      case "prepend":
        this.#merge(patch, state);
        return;
      case "remove":
        this.#remove(patch, state);
        return;
      case "refresh":
        this.#refreshOp(patch, state);
        return;
      case "event":
        this.#event(patch);
        return;
      case "layer.open":
        this.#layerOpen(patch);
        return;
      case "layer.close":
        this.#layerClose(patch);
        return;
      case "toast":
        this.#toast(patch, state);
        return;
      case "url":
        this.#url(patch, state);
        return;
      case "visit":
        this.#visit(patch);
        return;
      case "context":
        this.#contextOp(patch);
        return;
      case "meta":
        this.#meta(patch, state);
        return;
    }
  }

  #context(): ApplyContext {
    return {
      dispatch: this.#dispatch,
      mergeContext: this.#mergeContext,
      root: this.#document,
      dev: this.#dev(),
    };
  }

  // An href without a zone names no container, the same rule the server
  // builder enforces, so the malformed op stays a no-op.
  #layerOpen(patch: LayerOpenPatch): void {
    if (patch.href !== undefined && patch.zone === undefined) return;
    this.#layers()?.open(null, patch.href, patch.zone);
  }

  #layerClose(patch: LayerClosePatch): void {
    // Only an explicit close patch reaches the stack, so a validation error, which
    // addresses no layer, leaves the modal open.
    this.#layers()?.close({
      result: patch.result,
      dismiss: patch.dismiss === true,
      ...(patch.reason !== undefined ? { reason: patch.reason } : {}),
    });
  }

  // The item joins the mount pass like any inserted node, so onMount enhances it.
  #toast(patch: ToastPatch, state: ApplyState): void {
    if (patch.text === undefined) return;
    const item = this.#layers()?.toast(patch.text, patch.variant ?? "info");
    if (item !== undefined) state.touched.push(item);
  }

  // History from a server-validated href: push or replace, never authored.
  #url(patch: UrlPatch, state: ApplyState): void {
    if (patch.href === undefined) return;
    const action = patch.action === "replace" ? "replace" : "push";
    state.intents.push({ href: patch.href, action });
  }

  // A redirect is a hard navigation, not a history push. The same seam carries
  // an external redirect, the client does not branch on the external flag. Only an
  // http or https target navigates, location.assign would run a javascript: URL.
  #visit(patch: VisitPatch): void {
    if (patch.href === undefined) return;
    const target = webUrl(patch.href, this.#document);
    if (target !== undefined) this.#navigate()?.(target);
  }

  // Merging into the client context fires context-updated, so islands react.
  #contextOp(patch: ContextPatch): void {
    if (isRecord(patch.data)) this.#mergeContext(patch.data);
  }

  // A later meta op overrides an earlier one tag by tag. One with no readable tag is
  // dropped, so it cannot mark a layer as titled.
  #meta(patch: MetaPatch, state: ApplyState): void {
    const head = readPatch(patch);
    if (Object.keys(head).length > 0) state.head = { ...state.head, ...head };
  }

  // The default verb, parsing and neutralising content then morphing the live
  // target. extract carves the target node out of a full document.
  #morph(patch: MorphPatch, state: ApplyState): void {
    const options: MorphOptions = {
      isDirty: state.isDirty,
      isTouched: this.#isTouched,
      keyed: this.#diagnostics()?.keyed,
      styled: state.styled,
    };
    const html = patch.html ?? "";
    const bounds = this.#bounds(patch.target);
    if (bounds) {
      options.events = bounds[0].closest(MORPH_EVENTS) !== null;
      morphRange(bounds, this.#fragment(patch), options);
      state.touched.push(...between(bounds));
      return;
    }
    const node = this.#resolve(patch.target, state);
    if (node === null) return;
    options.events = node.closest(MORPH_EVENTS) !== null;
    const content =
      patch.extract === true
        ? this.#extract(html, patch.target, state)
        : this.#fragment(patch);
    // A root-tag change recreates the node, so morph returns the live root to
    // mark, not the detached original the mount pass would skip.
    const result = morph(node, content, {
      ...options,
      mode:
        patch.target?.boundary === undefined || node.hasAttribute(ATTR_ADOPTED)
          ? "node"
          : "children",
    });
    state.touched.push(result);
  }

  // Carve the target node out of a full-document reply, still script-neutralised. A
  // reply that holds no such node fails the op, as any other node of it is another one.
  #extract(html: string, target: Target | undefined, state: ApplyState): Element {
    const parsed = new DOMParser().parseFromString(html, "text/html");
    const found = this.#resolveIn(parsed, target, state);
    if (found === null) throw new Error("the reply holds no node at the target");
    this.#neutraliseScripts(found, target);
    return found;
  }

  #replace(patch: ReplacePatch, state: ApplyState): void {
    const node = this.#resolve(patch.target, state);
    if (node === null) return;
    const fragment = this.#fragment(patch);
    // Every root element captured before the fragment empties into the
    // document, so the mount pass revives each replacement, not only the first.
    const inserted = Array.from(fragment.children);
    fireRemoved(node);
    node.replaceWith(fragment);
    state.touched.push(...inserted);
  }

  #inner(patch: InnerPatch, state: ApplyState): void {
    const node = this.#resolve(patch.target, state);
    if (node === null) return;
    const fragment = this.#fragment(patch);
    // Each old child detaches when the contents swap, so each child element
    // gets its own next:removed while it is still connected.
    for (const child of Array.from(node.children)) fireRemoved(child);
    node.replaceChildren(fragment);
    state.touched.push(node);
  }

  // append and prepend dedupe rows under the patch's mode, replacing a matching
  // node in place so a re-fetched list cannot double its rows.
  #merge(patch: MergePatch, state: ApplyState): void {
    const node = this.#resolve(patch.target, state);
    if (node === null) return;
    // Any spelling but "id" keys the default way, so a malformed wire value degrades to
    // the documented default rather than losing every match.
    const mode: DedupeMode = patch.dedupe === "id" ? "id" : "key";
    const fragment = this.#fragment(patch);
    const incoming = Array.from(fragment.children);
    // New rows collect into a fragment so prepend inserts them all in their
    // source order in one move, rather than one-by-one which would reverse them.
    const fresh = this.#document.createDocumentFragment();
    // The keyed rows that found no match, carried with their key so the
    // reconcile pass below can look them up again without re-reading the key.
    const missed: [string, Element][] = [];
    // One pass over the live children, not a scan per row, so n rows and m cost
    // n + m. The index waits for the first keyed row, a keyless batch matches nothing.
    let index: Map<string, Element> | undefined;
    // Whether an unmount hook ran, the only point where page code can stale the index.
    let fired = false;
    for (const child of incoming) {
      const key = keyOf(child, mode);
      if (key === null) {
        fresh.append(child);
        continue;
      }
      index ??= keyIndex(node, mode);
      const existing = index.get(key);
      // The index is a snapshot, and replaceWith on a detached node is a no-op
      // that would swallow this row. A hit that left the container reads as a miss.
      if (existing?.parentNode !== node) {
        fresh.append(child);
        missed.push([key, child]);
        continue;
      }
      fireRemoved(existing);
      fired = true;
      // The hook may detach the row it fired on, so the match is re-checked.
      if (existing.parentNode !== node) {
        fresh.append(child);
        missed.push([key, child]);
        continue;
      }
      existing.replaceWith(child);
      // A live scan would find the replacement from here on, so a later row with the
      // same key replaces the row just inserted, not the detached node.
      index.set(key, child);
    }
    if (fired && missed.length > 0) this.#reconcile(node, missed, mode);
    if (patch.op === "append") node.append(fresh);
    else node.prepend(fresh);
    state.touched.push(node, ...incoming);
  }

  // One rebuild per merge, only when a hook left rows unmatched, so it stays bounded.
  #reconcile(node: Element, missed: [string, Element][], mode: DedupeMode): void {
    const live = keyIndex(node, mode);
    for (const [key, child] of missed) {
      const existing = live.get(key);
      if (existing === undefined) continue;
      fireRemoved(existing);
      // A hook here can still detach its own row, and the fresh fragment holds the
      // replacement, so a row that replaced nothing is inserted at the edge.
      if (existing.parentNode !== node) continue;
      existing.replaceWith(child);
      live.set(key, child);
    }
  }

  #remove(patch: RemovePatch, state: ApplyState): void {
    const node = this.#resolve(patch.target, state);
    if (node === null) return;
    fireRemoved(node);
    node.remove();
  }

  // refresh re-GETs the zone with its own cookies, against the page that owns
  // the zone so a base-page zone refreshes even while a modal holds the address
  // bar. A zone absent from the DOM falls back to the current URL.
  #refreshOp(patch: RefreshPatch, state: ApplyState): void {
    const zone = patch.zone ?? patch.target?.zone;
    if (zone === undefined) return;
    const node = this.#resolve({ zone }, state);
    const layers = this.#layers();
    const url =
      node !== null && layers !== undefined ? layers.urlFor(node) : this.#here();
    this.#refresh?.({ url, zone, headers: { [HEADER_ZONE]: zone } });
  }

  #event(patch: EventPatch): void {
    if (patch.name === undefined) return;
    const detail = isRecord(patch.detail) ? patch.detail : {};
    this.#emit(patch.name, detail, false);
  }

  // Parse through <template> and neutralise every script before the node reaches
  // the live document, so no server html can run a script through a patch. Content a
  // chunk already parsed is neutralised the same way.
  #fragment(patch: Content & { html?: string; target?: Target }): DocumentFragment {
    let content = patch.content;
    if (content === undefined) {
      const template = this.#document.createElement("template");
      template.innerHTML = patch.html ?? "";
      content = template.content;
    }
    this.#neutraliseScripts(content, patch.target);
    return content;
  }

  #neutraliseScripts(root: ParentNode, target: Target | undefined): void {
    for (const script of root.querySelectorAll("script")) {
      if (INERT.test(script.type)) continue;
      script.remove();
      this.#diagnostics()?.stripped(describeTarget(target));
    }
    // querySelectorAll does not reach template content, and a consented block runs
    // its scripts when revealed, so template content is cleaned as well. A block
    // rendered with the page keeps its scripts, since it did not come from a patch.
    for (const template of root.querySelectorAll("template")) {
      this.#neutraliseScripts(template.content, target);
    }
  }

  #bounds(target: Target | undefined): Bounds | undefined {
    return target && this.#slot(target);
  }

  // Resolve against the live document. A zone goes to the layer stack with the
  // envelope's page, so a base-page poll cannot morph a same-named modal zone.
  #resolve(target: Target | undefined, state: ApplyState): Element | null {
    const layers = this.#layers();
    if (target?.zone !== undefined && layers !== undefined) {
      return layers.resolveZone(target.zone, this.#document, state.page);
    }
    return this.#resolveIn(this.#document, target, state);
  }

  // Resolve a target against any root. The layer-aware zone resolve lives in
  // #resolve, so the parsed extract document never consults the stack.
  #resolveIn(
    root: Document,
    target: Target | undefined,
    state: ApplyState,
  ): Element | null {
    if (target === undefined) return null;
    if (target.zone !== undefined) {
      return root.querySelector(`[${ATTR_ZONE}="${CSS.escape(target.zone)}"]`);
    }
    if (target.boundary !== undefined) {
      return root.getElementById(target.boundary);
    }
    if (target.form !== undefined) {
      return this.#resolveForm(root, target.form, state);
    }
    if (target.field !== undefined) {
      const [uid, name] = target.field;
      const form = this.#resolveForm(root, uid, state);
      if (form === null) return null;
      return form.querySelector(`[name="${CSS.escape(name)}"]`);
    }
    if (target.css !== undefined) {
      return root.querySelector(target.css);
    }
    return null;
  }

  // A repeated form shares one action uid across rows, so an in-flight key picks
  // the submitted row. A keyless request falls back to the first uid match.
  #resolveForm(root: Document, uid: string, state: ApplyState): Element | null {
    const key = state.requestKey;
    if (key !== undefined) {
      const scoped = this.#formQuery(
        root,
        `[${ATTR_ACTION}="${CSS.escape(uid)}"][${ATTR_KEY}="${CSS.escape(key)}"]`,
      );
      if (scoped !== null) return scoped;
    }
    return this.#formQuery(root, `[${ATTR_ACTION}="${CSS.escape(uid)}"]`);
  }

  // In the live document a modal form wins over a same-uid form under it.
  // The parsed extract document holds no layers, so it keeps the plain lookup.
  #formQuery(root: Document, selector: string): Element | null {
    const layers = this.#layers();
    if (root === this.#document && layers !== undefined) {
      return layers.resolveSelector(selector, root);
    }
    return root.querySelector(selector);
  }

  // Rotate the CSRF token in every form of the document so unmorphed forms do
  // not keep a stale token after a `rotate_token` in a layer login, and in the store
  // with them, so the header of the next mutation never trails the inputs.
  #rotateCsrf(csrf: NonNullable<Envelope["csrf"]>): void {
    const inputs = this.#document.querySelectorAll<HTMLInputElement>(
      'input[name="csrfmiddlewaretoken"]',
    );
    for (const input of inputs) {
      input.value = csrf.token;
    }
    this.#rotate?.(csrf);
  }

  #emit(event: string, detail: Record<string, unknown>, cancelable: boolean): boolean {
    return fire(this.#document, this.#dispatch, event, detail, cancelable);
  }
}

// The dedup key of a list row. "key" reads data-next-key then falls back to id, "id"
// reads only id, so a row with a key but no id has no identity and always inserts.
// The id is read from the attribute, as morph reads it. The property is subject to DOM
// clobbering, where an <input name="id"> shadows form.id with the field itself.
function keyOf(el: Element, mode: DedupeMode): string | null {
  const raw = el.getAttribute("id") ?? "";
  const id = raw === "" ? null : raw;
  if (mode === "id") return id;
  return el.getAttribute(ATTR_KEY) ?? id;
}

// Index the keyed children of a merge container under the keying rule the incoming rows
// use, first holder of a key wins. A keyless child never matches.
function keyIndex(container: Element, mode: DedupeMode): Map<string, Element> {
  const index = new Map<string, Element>();
  for (const child of container.children) {
    const key = keyOf(child, mode);
    if (key !== null && !index.has(key)) index.set(key, child);
  }
  return index;
}

// The human-readable address an op aimed at, for the error detail. A foreign or
// empty record describes nothing, the same as an absent target.
function targetOf(patch: { op: string; target?: unknown }): Target | undefined {
  return isRecord(patch.target) ? patch.target : undefined;
}

// The addresses a target may carry, in the order #resolveIn reads them, so a
// description names the address the op resolved through.
const TARGET_KEYS = [
  "zone",
  "boundary",
  "form",
  "field",
  "css",
] as const satisfies (keyof Target)[];

// The human-readable address a target spells. Absent when it carries no
// recognised address, or when that address refuses to serialise (a circular
// value), so a description that cannot be produced reads as no description.
function describeTarget(target: Target | undefined): string | undefined {
  for (const key of TARGET_KEYS) {
    const value = target?.[key];
    if (value === undefined) continue;
    try {
      return `${key} ${JSON.stringify(value)}`;
    } catch {
      return undefined;
    }
  }
  return undefined;
}
