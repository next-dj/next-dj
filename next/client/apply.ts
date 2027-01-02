// Envelope parsing, the built-in verbs, the custom-op registry, and script
// neutralisation before insertion. The server authors every address and verb.

import { between, fireRemoved, morph, morphRange } from "./morph";
import type { Bounds, MorphOptions } from "./morph";
import type { DirtyTracker } from "./dirty";
import { readPatch } from "./head";
import type { HeadPatch } from "./head";
import type { Act } from "./leave";
import type { Place } from "./order";
import type { Pages } from "./pages";
import {
  ATTR_ACTION,
  ATTR_ADOPTED,
  ATTR_BOUNDARY,
  ATTR_KEY,
  ATTR_RECORD,
  ATTR_MORPH_EVENTS,
  ATTR_ZONE,
  CSRF_FIELD,
  LAYER,
  WITHIN,
  asString,
  formName,
  holding,
  isRecord,
  matching,
  pageOf,
  webUrl,
} from "./protocol";
import type { Diagnostics, Dispatch, Fire, PageUrl, PartialError } from "./protocol";
import type { Stack } from "./stack";

export interface Target {
  zone?: string;
  // The list the zone holds the link of, which goes with it.
  list?: string;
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
  zone?: string;
  // The ms the refreshes of the zone share one GET for.
  [WITHIN]?: number;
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
  /** Set when the server refused the visitor instead of running the action. */
  refused?: boolean;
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

// The opt-in for the per-node morph events, on the target or any of its ancestors.
const MORPH_EVENTS = `[${ATTR_MORPH_EVENTS}]`;

const INERT = /^(application\/([\w.-]+\+)?json|text\/((x-)?template|html|plain))$/i;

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
function isAsset(value: unknown): value is Asset {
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
  request_id?: string | undefined;
  // When the server began to render the reply of an action, in epoch milliseconds.
  rendered?: number | undefined;
}

/** A custom-op handler, which pushes the elements it inserts for the mount pass. */
export type OpHandler = (
  patch: CustomPatch,
  ctx: ApplyContext,
  touched: Element[],
) => void;

export interface ApplyContext {
  dispatch: Dispatch;
  mergeContext: (data: Record<string, unknown>) => void;
  root: Document;
  dev: boolean;
}

/** The part of the layer stack the applier needs. */
export type LayerBridge = Pick<Stack, "open" | "close" | "toast">;

/** One move of an address, from a url op. */
export interface Move {
  href: PageUrl;
  action: "push" | "replace";
}

/** The asset and version bridge the applier consults around the ops. */
export interface AssetBridge {
  loadCss(manifest: readonly Asset[], done: () => void, zones?: string[]): void;
  loadJs(manifest: readonly Asset[]): void;
  stale(version: string): boolean;
  /** Load the page of another release, false where the loop guard keeps this one. */
  renew: (
    version: string,
    zones?: string[],
    asked?: boolean,
    load?: Act["refuse"],
  ) => boolean;
}

/** A mount callback run over every inserted subtree, the DOMContentLoaded stand-in. */
export type MountCallback = (root: ParentNode) => void;

export interface MountRegistry {
  /** Run the registered callbacks over a freshly inserted subtree. */
  run(root: ParentNode): void;
}

/** The post-insert pass, next:mounted and the registry over each attached node. */
export function mountNodes(nodes: readonly Element[], registry: MountRegistry): void {
  for (const node of nodes) {
    if (!node.isConnected) continue;
    node.dispatchEvent(new CustomEvent("next:mounted", { bubbles: true }));
    registry.run(node);
  }
}

// The mutable state of one apply, threaded through the ops so two overlapping applies
// (the second starting while the first defers behind loadCss) stay apart.
interface ApplyState extends ApplyOptions {
  isDirty: (field: Element) => boolean;
  visit: NonNullable<ApplyOptions["visit"]>;
  // An answer that closes its layer addresses what is under it. Any other one leaves the
  // form it answers and the zones its request named to the page they were on.
  closes: boolean;
  // The dialogs its ops opened bare by the zone of each, null for one that stayed shut. The
  // ops after them fill that zone there or nowhere, and once it has closed, the page again.
  bare: Map<string, Element | null>;
  late: boolean;
  // The node of the op under way, looked up once for the judgement and for the verb.
  node: Element | null;
  // What the ops wrote whole, the rows they added included, then the containers they added
  // rows to and those they took one from, whose other rows stay as they are.
  touched: Element[];
  grown: Element[];
  cut: (Element | null)[];
  // The meta and url ops, held for the commit phase so their order in the envelope
  // cannot decide which history entry receives the title.
  head?: HeadPatch;
  moves: Move[];
}

/** The request context of one apply. */
export interface ApplyOptions {
  snapshot?: number | undefined;
  key?: string | null | undefined;
  // The element that sent the request, whose place the form of another record may have.
  from?: Element | undefined;
  // The place of the answer among the others, which says what it may still write and is
  // told what it wrote ahead of the mount, whose requests are younger. Absent for a push,
  // which has no order.
  place?: Place | undefined;
  // The address the envelope was asked for. Its page takes the title only while still
  // there, and so it does the address once a later action of the visitor leads.
  owner?: string | undefined;
  // The page the envelope belongs to, the dialog of a layer or the body. Its targets are
  // looked up there first, and its close, title and address go to that page. Absent
  // without an owner, they go to the top page.
  page?: Element | undefined;
  // That page once it is gone, as Pages.gone tells. Absent for one on screen.
  gone?: (() => Element | undefined) | undefined;
  // The page a zone the request named was found on, the only one it changes there.
  pages?: Pick<ReadonlyMap<string, Element>, "get"> | undefined;
  // Take the target of a visit op. Absent, the page leaves on its own account.
  visit?: ((href: string, refused: boolean) => void) | undefined;
  // Load the page an envelope of another release needs. Absent, the page owes the load.
  load?: Act["refuse"] | undefined;
  // Whether the action it answers still leads the page. A later one keeps its address.
  leads?: Act["leads"] | undefined;
  zones?: string[] | undefined;
  // Nodes a snapshot keeps with the styles the page applied, see MorphOptions.styled.
  styled?: boolean | undefined;
  response?: Response | undefined;
  // Read the before-apply detail of this apply alone, after the hooks and before the
  // public event, so a caller holds or reads it without a document listener.
  inspect?: ((detail: BeforeApply) => void) | undefined;
  before?: (() => void) | undefined;
  // Put the page the envelope brings in its place, ahead of the ops and in one commit
  // with them, as they may send requests of that page. It may take the moves of the url
  // ops as the address of that page, and any it leaves follow the ops.
  land?: ((moves: Move[]) => void) | undefined;
  done?: (applied: Applied) => void;
}

/**
 * What an ops hook runs once its own apply has landed, ahead of the applied hooks.
 *
 * A mount callback may apply an envelope of its own, so an applied hook would hear of the
 * inner apply first and could not tell which one its ops hook belongs to.
 */
export type Landed = (applied: Applied) => void;

/** The apply hooks of the chunks, each list in the order the runtime runs it. */
export interface ApplyHooks {
  before: readonly ((detail: BeforeApply) => void)[];
  ops: readonly ((targets: readonly Element[], page: boolean) => Landed | void)[];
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
  // Set when the place refused the ops, so the caller reports a drop, not a result.
  stale?: boolean;
  // Set for an envelope of another release, whether the page leaves to load it anew.
  leaving?: boolean | undefined;
  nodes?: readonly Element[];
}

export interface ApplyDeps {
  fire: Fire;
  // The bus alone, handed to a custom op as its context.dispatch.
  dispatch: Dispatch;
  mergeContext: (data: Record<string, unknown>) => void;
  document?: Document;
  // The dev flag custom ops read, a getter so the owner can flip it.
  dev: () => boolean;
  // The dev diagnostics, undefined until their chunk loads.
  diagnostics: () => Diagnostics | undefined;
  // What the visitor touched, which a morph reads and moves along with the fields.
  dirty: Pick<DirtyTracker, "isDirtySince" | "isTouched" | "carry">;
  // The pages on screen, whose addresses and heads the url and meta verbs write.
  pages: Pick<
    Pages,
    "begin" | "find" | "head" | "link" | "move" | "pathFor" | "showing" | "zone"
  >;
  // The two seams below are read through a call, not captured. The owner rebuilds them
  // under a live applier, and a captured instance would be the outgoing one.
  layers: () => LayerBridge;
  // The asset loader and version safeguard.
  assets: () => AssetBridge;
  // Take the target of a visit op of an envelope no request asked for.
  visit: (href: string) => void;
  // The mount registry, run over inserted subtrees.
  mount: MountRegistry;
  // Mark a zone name stale, which the zones chunk re-GETs once the ops have run.
  refresh: (zone: string, within?: number) => void;
  slot: (target: Target) => Bounds | undefined;
  // The token store a csrf meta rotates with the form inputs.
  rotate: (csrf: NonNullable<Envelope["csrf"]>) => void;
  // The hooks of the chunks, run before each public event.
  hooks: ApplyHooks;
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
    throw new TypeError("envelope is not an object");
  }
  const wire: RawEnvelope = raw;
  const version = asString(wire.version);
  if (version === undefined) {
    throw new TypeError("envelope has no version");
  }
  // Ops without a verb are dropped, so none throws mid-apply over a half-mutated DOM.
  const ops = Array.isArray(wire.ops) ? wire.ops.filter(isPatch) : [];
  const assets = Array.isArray(wire.assets) ? wire.assets.filter(isAsset) : [];
  diagnostics?.dropped(wire);
  const form = parseFormMeta(wire.form);
  const request_id = asString(raw.request_id);
  const rendered = Number(raw.rendered) || undefined;
  const envelope: Envelope = { version, ops, assets, form, request_id, rendered };
  if (isRecord(raw.csrf)) {
    const header = asString(raw.csrf.header);
    const token = asString(raw.csrf.token);
    if (header !== undefined && token !== undefined) {
      envelope.csrf = { header, token };
    }
  }
  return envelope;
}

type Verb = (applier: Applier, patch: Patch, state: ApplyState) => void;

// One handler per member of the BuiltinPatch union, each typed by its own variant.
type Verbs = {
  [K in BuiltinPatch["op"]]: (
    applier: Applier,
    patch: BuiltinPatch & { op: K },
    state: ApplyState,
  ) => void;
};

export class Applier {
  // A custom op under a built-in name never reaches the registry, the verb claims it.
  static readonly #verbs: Verbs = {
    // The default verb, parsing and neutralising content then morphing the live
    // target. extract carves the target node out of a full document.
    morph(applier, patch, state) {
      const options: MorphOptions = {
        ...applier.#deps.dirty,
        isDirty: state.isDirty,
        keyed: applier.#deps.diagnostics()?.keyed,
        styled: state.styled,
      };
      if (state.place) options.beforeNode = state.place.pair;
      const html = patch.html ?? "";
      const bounds = applier.#bounds(patch.target);
      if (bounds) {
        options.events = !!bounds[0].closest(MORPH_EVENTS);
        morphRange(bounds, applier.#fragment(patch), options);
        state.touched.push(...between(bounds));
        return;
      }
      const { node } = state;
      if (!node) return;
      options.events = !!node.closest(MORPH_EVENTS);
      const content =
        patch.extract === true
          ? applier.#extract(html, patch.target, state)
          : applier.#fragment(patch);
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
    },
    replace(applier, patch, state) {
      const { node } = state;
      if (!node) return;
      const fragment = applier.#fragment(patch);
      // Every root element captured before the fragment empties into the
      // document, so the mount pass revives each replacement, not only the first.
      const inserted = Array.from(fragment.children);
      fireRemoved(node);
      node.replaceWith(fragment);
      state.touched.push(...inserted);
    },
    inner(applier, patch, state) {
      const { node } = state;
      if (!node) return;
      const fragment = applier.#fragment(patch);
      // Each old child detaches when the contents swap, so each child element
      // gets its own next:removed while it is still connected.
      for (const child of Array.from(node.children)) fireRemoved(child);
      node.replaceChildren(fragment);
      state.touched.push(node);
    },
    append: (applier, patch, state) => applier.#merge(patch, state),
    prepend: (applier, patch, state) => applier.#merge(patch, state),
    remove(_applier, _patch, state) {
      const { node } = state;
      if (!node) return;
      state.cut.push(node.parentElement);
      fireRemoved(node);
      node.remove();
    },
    // The op says that the data under a name is stale. Which pages show the zone is read
    // once every op has run, so the op resolves no element and no URL.
    refresh(applier, patch) {
      if (patch.zone !== undefined) applier.#deps.refresh(patch.zone, patch[WITHIN]);
    },
    event(applier, patch) {
      if (patch.name === undefined) return;
      const detail = isRecord(patch.detail) ? patch.detail : {};
      applier.#deps.fire(patch.name, detail);
    },
    // An href without a zone names no container, the same rule the server
    // builder enforces, so the malformed op stays a no-op.
    "layer.open"(applier, patch, state) {
      const { href, zone } = patch;
      if (href !== undefined && zone === undefined) return;
      const pages = applier.#deps.pages;
      const under = zone && pages.zone(zone);
      if (!state.late) {
        const url = href === undefined ? href : applier.#url(href, state);
        void applier.#deps.layers().open(null, url, zone);
      }
      if (href !== undefined || zone === undefined) return;
      // The dialog is on the page by now, unless a listener has closed it again.
      const root = pages.zone(zone);
      // Deleted first, so the map keeps the order the layers lie in.
      state.bare.delete(zone);
      state.bare.set(zone, root && root !== under ? root.closest(LAYER) : null);
    },
    "layer.close"(applier, patch, state) {
      // Only an explicit close patch reaches the stack, so a validation error, which
      // addresses no layer, leaves the modal open. A reply that arrives after a nested
      // layer opened still closes the layer it was sent from, never the one on top, and
      // one of an address no page shows closes none.
      if (!state.page && state.owner !== undefined) return;
      applier.#deps
        .layers()
        .close({ ...patch, dismiss: patch.dismiss === true }, state.page);
    },
    // The item joins the mount pass like any inserted node, so onMount enhances it.
    toast(applier, patch, state) {
      if (patch.text === undefined) return;
      state.touched.push(
        applier.#deps.layers().toast(patch.text, patch.variant ?? "info"),
      );
    },
    // History from a server-validated href: push or replace, never authored.
    url(applier, patch, state) {
      if (patch.href === undefined) return;
      const action = patch.action === "replace" ? "replace" : "push";
      state.moves.push({ href: applier.#url(patch.href, state), action });
    },
    // A redirect is a hard navigation, not a history push. The same seam carries
    // an external redirect, the client does not branch on the external flag. Only an
    // http or https target navigates, location.assign would run a javascript: URL.
    visit(applier, patch, state) {
      if (patch.href === undefined) return;
      const target = webUrl(applier.#deps.pages.link(state.page, patch.href));
      if (target) state.visit(target, patch.refused === true);
    },
    // Merging into the client context fires context-updated, so islands react.
    context(applier, patch) {
      if (isRecord(patch.data)) applier.#deps.mergeContext(patch.data);
    },
    // A later meta op overrides an earlier one tag by tag. One with no readable tag is
    // dropped, so it cannot mark a layer as titled.
    meta(applier, patch, state) {
      const head = readPatch(patch);
      if (Object.keys(head).length) state.head = { ...state.head, ...head };
    },
  };
  readonly #deps: ApplyDeps;
  readonly #document: Document;
  readonly #ops = new Map<string, OpHandler>();
  readonly #holds = new Set<object>();
  readonly #queued: (() => void)[] = [];
  /** Harness seam, absent from the shipped bundles: drop every custom op and hold. */
  declare _reset: () => void;

  constructor(deps: ApplyDeps) {
    this.#deps = deps;
    this.#document = deps.document ?? document;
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
    const { zones, place, done } = options;
    const parsed = parseEnvelope(raw, this.#deps.diagnostics());
    const assets = this.#deps.assets();
    const stale = assets.stale(parsed.version);
    // Only the visits of another release run, as the document they load brings it.
    const visits = stale ? parsed.ops.filter(({ op }) => op === "visit") : [];
    const mismatch = stale && !visits.length;
    const envelope = stale ? { ...parsed, ops: visits, assets: [] } : parsed;
    // Captured per-apply and threaded through the ops, so two overlapping
    // applies keep their dirty predicate, request key, and touched set apart.
    const state: ApplyState = {
      ...options,
      // A push answers no request, so no touch is later than it.
      isDirty: this.#deps.dirty.isDirtySince(options.snapshot ?? Infinity),
      visit: options.visit ?? this.#deps.visit,
      closes: envelope.ops.some(({ op }) => op === "layer.close"),
      late: options.leads?.() === false,
      bare: new Map(),
      node: null,
      touched: [],
      grown: [],
      cut: [],
      moves: [],
    };
    // Find the node an op writes, kept for its verb, and answer the list it goes with. The
    // link of a list belongs to the page the list is on, and to no other one.
    const aim = (op: Patch): Element | null => {
      const target = targetOf(op);
      const list = target?.list ? this.#resolve({ zone: target.list }, state) : null;
      state.node =
        list && target?.zone
          ? this.#deps.pages.zone(target.zone, pageOf(list), true)
          : this.#resolve(target, state);
      return list;
    };
    // The nodes of the ops that write, each aimed by the test. A target that throws names
    // none and is reported as its op runs.
    const targeted = (writes: (op: Patch) => boolean): Element[] =>
      envelope.ops.flatMap((op) => {
        try {
          if (!writes(op)) return [];
          const bounds = this.#bounds(targetOf(op));
          if (bounds) return between(bounds);
          return state.node ? [state.node] : [];
        } catch {
          return [];
        }
      });
    // Resolved once for the before-apply listeners and once more after the ops, which
    // put in place the boundaries a reader of the applied page goes on to fill.
    let boundaries: Element[] | undefined;
    const detail = {
      envelope,
      response: options.response,
      get boundaries() {
        return (boundaries ??= targeted((op) => {
          aim(op);
          return true;
        }).flatMap((node) => matching(node, `[${ATTR_BOUNDARY}]`)));
      },
      hold: () => {
        const token = {};
        this.#holds.add(token);
        return () => {
          if (this.#holds.delete(token))
            while (!this.#holds.size && this.#queued.length) this.#queued.shift()?.();
        };
      },
    } satisfies BeforeApply;
    // A version mismatch loads the page instead of an apply.
    let leaving: boolean | undefined;
    if (mismatch)
      leaving = assets.renew(envelope.version, zones, !!options.leads, options.load);
    else {
      for (const hook of this.#deps.hooks.before) hook(detail);
      options.inspect?.(detail);
    }
    if (mismatch || !this.#deps.fire("partial:before-apply", detail, true)) {
      done?.({ envelope, ok: false, leaving });
      return envelope;
    }
    const runOps = (): void => {
      if (place?.live() === false) {
        // partial:before-apply has fired, so a partial:applied still closes the pair.
        const stale = { envelope, ok: false, nodes: [], stale: true };
        this.#deps.fire("partial:applied", stale);
        done?.(stale);
        return;
      }
      options.before?.();
      place?.read(envelope);
      // An op inside a zone that shows a newer answer changes nothing there, and neither
      // does one for a link whose list does.
      const writes = (op: Patch): boolean => {
        const list = aim(op);
        return !place || (place.admits(state.node) && place.admits(list));
      };
      // Resolved once more for the hooks of the ops, right ahead of the first op.
      let targets: Element[] | undefined;
      const landed = this.#deps.hooks.ops.map((hook) =>
        hook((targets ??= targeted(writes)), place?.page === true),
      );
      boundaries = undefined;
      this.#runOps(envelope, state, writes, landed, done);
    };
    const gated = (): void => {
      if (this.#holds.size) this.#queued.push(runOps);
      else runOps();
    };
    assets.loadCss(envelope.assets, gated, zones);
    return envelope;
  }

  #runOps(
    envelope: Envelope,
    state: ApplyState,
    writes: (op: Patch) => boolean,
    landed: readonly (Landed | void)[],
    done: ApplyOptions["done"],
  ): void {
    // Opened before the ops, so a layer.close writing history folds into this commit.
    const pages = this.#deps.pages;
    const end = pages.begin();
    let applied: { envelope: Envelope; ok: boolean; nodes?: Element[] } = {
      envelope,
      ok: false,
    };
    // ok becomes false on any caught failure, and partial:applied reports it.
    let ok = true;
    const run = (op: Patch): void => {
      // A failing op is contained, the rest apply and it surfaces as partial:error.
      try {
        if (writes(op) && !this.#timedOp(op, state)) ok = false;
      } catch (error) {
        ok = false;
        this.#opError(op, error, state);
      }
    };
    try {
      // The moves first, as the page an envelope brings lands at its address.
      for (const op of envelope.ops) if (op.op === "url") run(op);
      state.land?.(state.moves);
      for (const op of envelope.ops) if (op.op !== "url") run(op);
      // An answer that closed its layer goes on with the page under it, and one of a
      // page that is gone for another reason moves none. A later action keeps the
      // address it led its own page to, and no other one.
      const { head, owner, closes, late } = state;
      const gone = state.gone?.();
      const page = closes && gone ? undefined : state.page;
      const stays = state.page && !gone && pages.pathFor(page) === owner;
      const moves = (closes || !gone) && (stays || !late) ? state.moves : [];
      // Without a move the title goes to the page that shows the address asked for.
      const own = !!moves[0] || owner === undefined || stays;
      const titled = own ? page : pages.showing(owner);
      // History before the head, so the entry being left keeps its own title.
      for (const { href, action } of moves) pages.move(page, href, action);
      if (head && (own || (titled ?? gone) !== gone))
        pages.head(head, titled, !!moves[0]);
      if (envelope.csrf) this.#rotateCsrf(envelope.csrf);
      // JS after the ops, so the target DOM is in place. Each URL runs once.
      this.#deps.assets().loadJs(envelope.assets);
      const { touched, grown, cut } = state;
      state.place?.landed(touched, [...grown, ...cut]);
      const nodes = [...grown, ...touched];
      const all = { envelope, ok, nodes };
      try {
        mountNodes(nodes, this.#deps.mount);
      } finally {
        for (const settle of landed) settle?.(all);
      }
      applied = all;
      for (const hook of this.#deps.hooks.applied) hook(applied);
      this.#deps.fire("partial:applied", applied);
    } finally {
      end();
      done?.(applied);
    }
  }

  // Dev times every op, production stops at the first line, one branch on the hot path.
  #timedOp(patch: Patch, state: ApplyState): boolean {
    const diagnostics = this.#deps.diagnostics();
    const run = (): boolean => this.#applyOp(patch, state);
    return diagnostics ? diagnostics.timed(patch, run) : run();
  }

  // Returns false for an unknown verb, a thrown op is caught by the caller.
  #applyOp(patch: Patch, state: ApplyState): boolean {
    // Built-ins first, an own key so a prototype name never reads as a verb.
    if (Object.hasOwn(Applier.#verbs, patch.op)) {
      (Applier.#verbs[patch.op as BuiltinPatch["op"]] as Verb)(this, patch, state);
      return true;
    }
    // A custom op shares this apply path and ApplyContext with the built-ins.
    const handler = this.#ops.get(patch.op);
    if (handler) {
      handler(patch as CustomPatch, this.#context(), state.touched);
      return true;
    }
    // An unknown verb is a single skipped op, never a poisoned envelope.
    this.#opError(patch, new Error(`unknown op ${patch.op}`), state);
    return false;
  }

  // The partial:error of one failed op, shared by the throw path and unknown verbs.
  #opError(patch: Patch, error: unknown, { zones }: ApplyState): void {
    const target = describeTarget(targetOf(patch));
    this.#deps.fire("partial:error", {
      kind: "op",
      op: patch.op,
      ...(target && { target }),
      error,
      ...(zones && { zones }),
    } satisfies PartialError);
  }

  #context(): ApplyContext {
    return {
      dispatch: this.#deps.dispatch,
      mergeContext: this.#deps.mergeContext,
      root: this.#document,
      dev: this.#deps.dev(),
    };
  }

  // Carve the target node out of a full-document reply, still script-neutralised. A
  // reply that holds no such node fails the op, as any other node of it is another one.
  #extract(html: string, target: Target | undefined, state: ApplyState): Element {
    const parsed = new DOMParser().parseFromString(html, "text/html");
    const found = this.#resolveIn(parsed, target, state);
    if (!found) throw new Error("no node at the target");
    this.#neutraliseScripts(found, target);
    return found;
  }

  // append and prepend dedupe rows under the patch's mode, replacing a matching
  // node in place so a re-fetched list cannot double its rows.
  #merge(patch: MergePatch, state: ApplyState): void {
    const { node } = state;
    if (!node) return;
    const mode = patch.dedupe;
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
      if (existing?.parentNode === node) {
        fireRemoved(existing);
        fired = true;
      }
      // The index is a snapshot, and the hook may detach the row it fired on, while
      // replaceWith on a detached node is a no-op that would swallow this row. A hit that
      // left the container reads as a miss.
      if (existing?.parentNode !== node) {
        fresh.append(child);
        missed.push([key, child]);
        continue;
      }
      existing.replaceWith(child);
      // A live scan would find the replacement from here on, so a later row with the
      // same key replaces the row just inserted, not the detached node.
      index.set(key, child);
    }
    if (fired && missed.length) this.#reconcile(node, missed, mode);
    if (patch.op === "append") node.append(fresh);
    else node.prepend(fresh);
    state.touched.push(...incoming);
    state.grown.push(node);
  }

  // One rebuild per merge, only when a hook left rows unmatched, so it stays bounded.
  #reconcile(node: Element, missed: [string, Element][], mode?: DedupeMode): void {
    const live = keyIndex(node, mode);
    for (const [key, child] of missed) {
      const existing = live.get(key);
      if (!existing) continue;
      fireRemoved(existing);
      // A hook here can still detach its own row, and the fresh fragment holds the
      // replacement, so a row that replaced nothing is inserted at the edge.
      if (existing.parentNode !== node) continue;
      existing.replaceWith(child);
      live.set(key, child);
    }
  }

  // Parse through <template> and neutralise every script before the node reaches
  // the live document, so no server html can run a script through a patch. Content a
  // chunk already parsed is neutralised the same way.
  #fragment(patch: Content & { html?: string; target?: Target }): DocumentFragment {
    let content = patch.content;
    if (!content) {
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
      this.#deps.diagnostics()?.stripped(describeTarget(target));
    }
    // querySelectorAll does not reach template content, and a consented block runs
    // its scripts when revealed, so template content is cleaned as well. A block
    // rendered with the page keeps its scripts, since it did not come from a patch.
    for (const template of root.querySelectorAll("template")) {
      this.#neutraliseScripts(template.content, target);
    }
  }

  // Resolved on the page of the envelope as the op runs, before the commit writes its
  // history, else the op fails.
  #url(href: string, { page }: ApplyState): PageUrl {
    const url = this.#deps.pages.link(page, href, true);
    if (!url) throw new TypeError(`invalid URL ${href}`);
    return url;
  }

  #bounds(target: Target | undefined): Bounds | undefined {
    return target && this.#deps.slot(target);
  }

  // Resolve against the live document. A zone the request named stays on the page it was
  // found on, and any other one is looked up from the page of the envelope. The layers the
  // envelope opened bare come before both, each for its own zone and then for what it holds.
  #resolve(target: Target | undefined, state: ApplyState): Element | null {
    const zone = target?.zone;
    if (zone === undefined) return this.#resolveIn(this.#document, target, state);
    const selector = holding(ATTR_ZONE, zone);
    const own = state.bare.get(zone);
    if (own === null) return null;
    if (own?.isConnected) return own.querySelector(selector);
    for (const layer of [...state.bare.values()].reverse()) {
      const found = layer?.isConnected && layer.querySelector(selector);
      if (found) return found;
    }
    const { page, closes, gone } = state;
    const held = closes ? undefined : state.pages?.get(zone);
    return this.#deps.pages.zone(zone, held ?? page, !!held, gone?.());
  }

  // Resolve a target against any root. The layer-aware zone resolve lives in
  // #resolve, so the parsed extract document never consults the stack.
  #resolveIn(
    root: Document,
    target: Target | undefined,
    state: ApplyState,
  ): Element | null {
    const { zone, boundary, form, field, css } = target ?? {};
    if (zone !== undefined) return root.querySelector(holding(ATTR_ZONE, zone));
    if (boundary !== undefined) return root.getElementById(boundary);
    const [uid = form, name] = field ?? [];
    if (uid !== undefined) {
      const found = this.#resolveForm(root, uid, state);
      return name === undefined
        ? found
        : (found?.querySelector(holding("name", name)) ?? null);
    }
    return css === undefined ? null : root.querySelector(css);
  }

  // A repeated form shares one action uid across rows, so the key of the request picks
  // the submitted row. A form with another key or a record of its own is another row, one
  // without either is the only instance. A form without a key goes by its record, or by
  // having none, and a request of no form takes the first uid match.
  // In the live document a form is looked up on the page of the sender alone, as its twin
  // on another page is a form nobody submitted. The parsed extract document holds no
  // layers, so it keeps the plain lookup.
  #resolveForm(root: Document, uid: string, state: ApplyState): Element | null {
    const { key, from, page, closes, gone } = state;
    const live = root === this.#document;
    const form = holding(ATTR_ACTION, uid);
    const at = (name: string): Element | null =>
      live
        ? this.#deps.pages.find(form + name, page, !closes, gone?.())
        : root.querySelector(form + name);
    const bare = `:not([${ATTR_KEY}])`;
    const nameless = `${bare}:not([${ATTR_RECORD}])`;
    if (typeof key === "string") return at(holding(ATTR_KEY, key)) ?? at(nameless);
    if (!page || !from?.matches(form)) return at("");
    const record = formName(from);
    const own = at(record ? bare + holding(ATTR_RECORD, record) : nameless);
    if (own || live) return own;
    // The record may be made or gone by now, so the one form the page did not show stands
    // in. Of several nothing tells which, and a wrong one would take the next text.
    const shown = matching(page, form).map(formName);
    const fresh = matching(root, form).filter((el) => !shown.includes(formName(el)));
    return fresh[1] ? null : (fresh[0] ?? null);
  }

  // Rotate the CSRF token in every form of the document so unmorphed forms do
  // not keep a stale token after a `rotate_token` in a layer login, and in the store
  // with them, so the header of the next mutation never trails the inputs.
  #rotateCsrf(csrf: NonNullable<Envelope["csrf"]>): void {
    const inputs = this.#document.querySelectorAll<HTMLInputElement>(
      `input[name="${CSRF_FIELD}"]`,
    );
    for (const input of inputs) {
      input.value = csrf.token;
    }
    this.#deps.rotate(csrf);
  }
}

// The dedup key of a list row. "key" reads data-next-key then falls back to id, "id"
// reads only id, so a row with a key but no id has no identity and always inserts.
// The id is read from the attribute, as morph reads it. The property is subject to DOM
// clobbering, where an <input name="id"> shadows form.id with the field itself.
// Any spelling but "id" keys the default way, so a malformed wire value degrades to the
// documented default rather than losing every match.
function keyOf(el: Element, mode?: DedupeMode): string | null {
  const raw = el.getAttribute("id");
  const id = raw === "" ? null : raw;
  if (mode === "id") return id;
  return el.getAttribute(ATTR_KEY) ?? id;
}

// Index the keyed children of a merge container under the keying rule the incoming rows
// use, first holder of a key wins. A keyless child never matches.
function keyIndex(container: Element, mode?: DedupeMode): Map<string, Element> {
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
