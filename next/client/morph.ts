// The morph engine brings an old subtree up to new HTML by reusing the live
// nodes that still match, so focus, caret, typed values, open details, and
// scroll survive a patch. Matching runs on id-sets, then a child walk reuses.

import { defaultMove } from "./adapters";
import type { Handover } from "./dirty";
import { ATTR_BUSY, ATTR_KEEP, ATTR_KEY, isBusy, matching } from "./protocol";

/** Whether a morph replaces the target itself or only its children. */
export type MorphMode = "node" | "children";

/** Relocate a live node before a reference node, a DI seam for the move adapter. */
export type Move = (parent: ParentNode, node: Node, before: Node | null) => void;

/** Injectable hooks and predicates that steer one morph run. */
export interface MorphOptions {
  // Morph the target itself or only its children. Default "node".
  mode?: MorphMode;
  // A dirty field keeps its live value against the server default. Default false.
  isDirty?: (field: Element) => boolean;
  // A touched <details> keeps its open state against a patch it never asked for, since
  // a toggle has no live focus. A touched choice is carried to its value. Default false.
  isTouched?: (el: Element) => boolean;
  // Told where every touched choice stands after the morph, so its touch goes along.
  carry?: (moves: readonly Handover[]) => void;
  // The move adapter, a DI seam so the native branch runs through a mock in jsdom.
  move?: Move;
  // Before a pair. false skips the whole pair and its subtree.
  beforeNode?: (oldNode: Node | null, newNode: Node) => boolean | void;
  // After a pair has morphed.
  afterNode?: (oldNode: Node, newNode: Node) => void;
  // An unmatched old node is about to be discarded. false keeps it.
  onDiscard?: (node: Node) => boolean | void;
  // Reports a node carrying both data-next-key and id, the dev channel's warning.
  keyed?: ((el: Element) => void) | undefined;
  // Fire the cancelable next:morph-element and next:morph-attribute events. Default
  // false, since a CustomEvent per node and per attribute costs a large patch dearly.
  events?: boolean;
  // Nodes with the styles the page applied, carried through the CSSOM. Default false.
  styled?: boolean | undefined;
}

type Ctx = Required<Omit<MorphOptions, "mode" | "keyed">> & {
  ids: Map<Element, Set<string>>;
};

const no = (): boolean => false;
const nothing = (): void => undefined;

type Keyed = MorphOptions["keyed"];

// Read the id through getAttribute, since the `id` property is subject to DOM
// clobbering, where an `<input name="id">` shadows form.id.
function readId(el: Element, keyed: Keyed): string | null {
  const key = el.getAttribute(ATTR_KEY);
  if (key !== null) {
    if (keyed !== undefined && el.getAttribute("id") !== null) keyed(el);
    return key;
  }
  return el.getAttribute("id");
}

// Build id-sets for one tree in a single pass. Each element's id bubbles into
// every ancestor's set, so a wrapper without an id still votes through its
// descendants. Collected ids are also added to the universe for the intersection.
function collectIds(
  root: Element,
  into: Map<Element, Set<string>>,
  universe: Set<string>,
  keyed: Keyed,
): void {
  consume(root, root, into, universe, keyed);
  const tagged = root.querySelectorAll(`[id],[${ATTR_KEY}]`);
  for (const el of tagged) {
    consume(el, root, into, universe, keyed);
  }
}

function consume(
  el: Element,
  root: Element,
  into: Map<Element, Set<string>>,
  universe: Set<string>,
  keyed: Keyed,
): void {
  const id = readId(el, keyed);
  if (id === null) return;
  universe.add(id);
  let node: Element | null = el;
  while (node !== null) {
    let set = into.get(node);
    if (set === undefined) {
      set = new Set();
      into.set(node, set);
    }
    set.add(id);
    if (node === root) break;
    node = node.parentElement;
  }
}

// Persistent ids live in both trees, an id on one side owns no match and cannot vote.
function intersects(a: Set<string> | undefined, persistent: Set<string>): boolean {
  if (a === undefined) return false;
  for (const id of a) {
    if (persistent.has(id)) return true;
  }
  return false;
}

function sharesPersistent(
  oldIds: Set<string> | undefined,
  newIds: Set<string>,
  persistent: Set<string>,
): boolean {
  if (oldIds === undefined) return false;
  for (const id of oldIds) {
    if (persistent.has(id) && newIds.has(id)) return true;
  }
  return false;
}

function isElement(node: Node): node is Element {
  return node.nodeType === 1;
}

// A hard match is two same-tag elements sharing a persistent id.
function isHardMatch(
  ctx: Ctx,
  oldNode: Node,
  newNode: Element,
  newIds: Set<string>,
  persistent: Set<string>,
): boolean {
  return (
    isElement(oldNode) &&
    oldNode.tagName === newNode.tagName &&
    sharesPersistent(ctx.ids.get(oldNode), newIds, persistent)
  );
}

// A soft match is a same-tag pair with no id, ids are reserved for a hard match.
function isSoftMatch(
  ctx: Ctx,
  oldNode: Node,
  newNode: Node,
  persistent: Set<string>,
): boolean {
  if (oldNode.nodeType !== newNode.nodeType) return false;
  if (isElement(oldNode) && isElement(newNode)) {
    if (oldNode.tagName !== newNode.tagName) return false;
    return !intersects(ctx.ids.get(oldNode), persistent);
  }
  return true;
}

// Find a match for one new child. A hard match is searched along the whole scan, a
// soft match only at the pointer, which is reserved when it carries a persistent id.
function findMatch(
  ctx: Ctx,
  pointer: Node | null,
  newChild: Node,
  persistent: Set<string>,
  end: Node | null,
): Node | null {
  // A child with no persistent id can only soft match, so a list of id-less rows
  // costs one step per row instead of a scan of every sibling left.
  const ids = isElement(newChild) ? ctx.ids.get(newChild) : undefined;
  if (ids !== undefined && isElement(newChild) && intersects(ids, persistent)) {
    for (let scan = pointer; scan && scan !== end; scan = scan.nextSibling) {
      if (isHardMatch(ctx, scan, newChild, ids, persistent)) return scan;
    }
  }
  if (!pointer || pointer === end) return null;
  return isSoftMatch(ctx, pointer, newChild, persistent) ? pointer : null;
}

// A hyphenated tag or a shadow root is atomic. On a tag match only attributes
// sync, and the engine never morphs its children or enters the shadow root.
function isAtomic(el: Element): boolean {
  return el.tagName.includes("-") || el.shadowRoot != null;
}

// A keep node is left untouched so a foreign root mounted into it survives, hard
// matched by id or paired by position when the server gives it no stable id.
function isKept(el: Element): boolean {
  return el.hasAttribute(ATTR_KEEP);
}

function emit(
  ctx: Ctx,
  target: Element,
  name: string,
  detail: Record<string, unknown>,
): boolean {
  if (!ctx.events) return true;
  const event = new CustomEvent(name, { bubbles: true, cancelable: true, detail });
  target.dispatchEvent(event);
  return !event.defaultPrevented;
}

/** Signal an element is about to detach so a mounted adapter root can unmount. */
export function fireRemoved(node: Element): void {
  node.dispatchEvent(new CustomEvent("next:removed", { bubbles: true }));
}

function discard(ctx: Ctx, node: Node): void {
  if (ctx.onDiscard(node) === false) return;
  if (isElement(node)) fireRemoved(node);
  (node as ChildNode).remove();
}

// Sync the live value/checked/selected. A typed value stays when the field is active or
// dirty, while a choice always follows the server here and holdChoices puts it back.
function syncLive(ctx: Ctx, oldEl: Element, newEl: Element): void {
  const tag = oldEl.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA") {
    const o = oldEl as HTMLInputElement;
    const n = newEl as HTMLInputElement;
    if (o.type === "file") return;
    if (o.matches(CONTROLS)) {
      // A parsed tree ignores the form attribute, so its live state may lose a radio.
      o.defaultChecked = o.checked = n.defaultChecked;
      return;
    }
    o.defaultValue = n.defaultValue;
    if (!isActiveOrDirty(ctx, o)) o.value = n.value;
    return;
  }
  if (tag === "OPTION") {
    const o = oldEl as HTMLOptionElement;
    const n = newEl as HTMLOptionElement;
    o.defaultSelected = n.defaultSelected;
    o.selected = n.selected;
  }
}

// Attributes owned by syncLive rather than the generic pass, the value/checked and
// selected twins, a touched <details> open, and a layer-owned <dialog> open.
function skipAttribute(ctx: Ctx, el: Element, newEl: Element, name: string): boolean {
  if (name === ATTR_BUSY || name === "aria-busy") return isBusy(el);
  const tag = el.tagName;
  if (name === "value") return tag === "INPUT" && !newEl.matches(CONTROLS);
  if (name === "checked") return tag === "INPUT";
  if (name === "selected") return tag === "OPTION";
  if (name === "open") {
    if (tag === "DIALOG") return true;
    // A <details> is server-owned until the user first toggles it, then the
    // user's for the life of the page, so a poll or SSE patch must not resync it
    // shut on a toggle that predates the snapshot and reads as clean.
    return tag === "DETAILS" && ctx.isTouched(el);
  }
  return false;
}

function isActiveOrDirty(ctx: Ctx, el: Element): boolean {
  return el.ownerDocument.activeElement === el || ctx.isDirty(el);
}

// The declarations to compare and carry, as a refused old style keeps only its text.
function styles(
  ctx: Ctx,
  oldEl: Element,
  newEl: Element,
): [CSSStyleDeclaration, CSSStyleDeclaration] | undefined {
  if (!ctx.styled) return undefined;
  const old = (oldEl as Partial<ElementCSSInlineStyle>).style;
  const applied = (newEl as Partial<ElementCSSInlineStyle>).style;
  return old && applied && [old, applied];
}

// Three-phase attribute sync: add missing, update changed, remove extra.
// Matching attributes are left alone so no extra mutation restarts a CSS
// animation or wakes a MutationObserver. Each change is cancelable.
function syncAttributes(ctx: Ctx, oldEl: Element, newEl: Element): void {
  const newAttrs = newEl.attributes;
  for (const attr of Array.from(newAttrs)) {
    if (skipAttribute(ctx, oldEl, newEl, attr.name)) continue;
    const style = attr.name === "style" ? styles(ctx, oldEl, newEl) : undefined;
    if (
      style
        ? style[0].cssText === style[1].cssText
        : oldEl.getAttribute(attr.name) === attr.value
    )
      continue;
    if (
      emit(ctx, oldEl, "next:morph-attribute", {
        name: attr.name,
        mutationType: "update",
      })
    ) {
      try {
        if (style) style[0].cssText = style[1].cssText;
        else oldEl.setAttribute(attr.name, attr.value);
      } catch {
        // Invalid DOM attribute names (@change, :class) are skipped silently.
      }
    }
  }
  // Snapshot the old names, since removeAttribute mutates the live NamedNodeMap and
  // a fixed list keeps the pass stable while it removes.
  const oldNames = Array.from(oldEl.attributes, (attr) => attr.name);
  for (const name of oldNames) {
    if (newEl.hasAttribute(name) || skipAttribute(ctx, oldEl, newEl, name)) continue;
    if (emit(ctx, oldEl, "next:morph-attribute", { name, mutationType: "remove" })) {
      oldEl.removeAttribute(name);
    }
  }
}

// Morph one pair in place, the old node reused and never the new one grafted in.
function morphNode(
  ctx: Ctx,
  oldEl: Element,
  newEl: Element,
  persistent: Set<string>,
): void {
  if (ctx.beforeNode(oldEl, newEl) === false) return;
  if (!emit(ctx, oldEl, "next:morph-element", { newNode: newEl })) return;

  if (isKept(oldEl)) {
    // A keep node with an id is untouched: no attribute sync, no recursion.
    ctx.afterNode(oldEl, newEl);
    return;
  }

  // A checked radio that takes a new name would uncheck the group it enters.
  if (oldEl instanceof HTMLInputElement) oldEl.checked = false;
  syncAttributes(ctx, oldEl, newEl);
  syncLive(ctx, oldEl, newEl);

  if (!isAtomic(oldEl)) {
    morphChildren(ctx, oldEl, newEl, persistent);
  }
  ctx.afterNode(oldEl, newEl);
}

// New children walk left to right against an insertion pointer into the old ones. A
// match at the pointer morphs in place, a match further on moves before it.
function morphChildren(
  ctx: Ctx,
  oldParent: Element,
  newParent: ParentNode,
  persistent: Set<string>,
  first: Node | null = oldParent.firstChild,
  end: Node | null = null,
): void {
  let pointer = first;
  let newChild = newParent.firstChild;
  while (newChild !== null) {
    const next = newChild.nextSibling;
    const match = findMatch(ctx, pointer, newChild, persistent, end);
    if (match === null) {
      // Unmatched, the only path new content takes into the document.
      if (ctx.beforeNode(null, newChild) !== false) {
        oldParent.insertBefore(newChild, pointer);
      }
      newChild = next;
      continue;
    }
    if (match === pointer) {
      pointer = match.nextSibling;
    } else {
      ctx.move(oldParent, match, pointer);
    }
    applyMatch(ctx, match, newChild, persistent);
    newChild = next;
  }
  while (pointer && pointer !== end) {
    const after = pointer.nextSibling;
    discard(ctx, pointer);
    pointer = after;
  }
}

// A match always shares its new pair's tag, so an atomic element with a changed
// tag never matches. It is inserted new and the old one discarded, which gives a
// custom element the correct connected and disconnected callbacks.
function applyMatch(
  ctx: Ctx,
  match: Node,
  newChild: Node,
  persistent: Set<string>,
): void {
  if (isElement(match) && isElement(newChild)) {
    morphNode(ctx, match, newChild, persistent);
    return;
  }
  // Text and comments match by nodeType, only nodeValue is synced.
  if (match.nodeValue !== newChild.nodeValue) {
    match.nodeValue = newChild.nodeValue;
  }
}

type Control = HTMLInputElement | HTMLSelectElement;
type Choice = Element & { value: string; checked?: boolean; selected?: boolean };
type Held = [item: Choice, value: string, on: boolean];

const CONTROLS = "select,input[type=radio],input[type=checkbox]";
const isOn = ([, , on]: Held): boolean => on;

// The choices of one select, or the peers of one name in one form, by their value.
type Group = Map<string, Choice[]>;
type GroupKey = readonly [owner: Element | null, field: string];

// A name without its numbers, as a formset renumbers its rows once one of them is gone.
const plain = (name: string): string => name.replace(/\d+/g, "");

function groupKey(el: Control): GroupKey {
  if ("options" in el) return [el, plain(el.name)];
  return [el.name ? el.form : el, `${el.type} ${el.name}`];
}

// Index the page in one pass, so holding many boxes costs no scan for each of them.
function readGroups(controls: Iterable<Control>): (key: GroupKey) => Group {
  const owners = new Map<Element | null, Map<string, Group>>();
  const groupOf = ([owner, field]: GroupKey): Group => {
    const fields = owners.get(owner) ?? new Map<string, Group>();
    const group = fields.get(field) ?? (new Map() as Group);
    owners.set(owner, fields.set(field, group));
    return group;
  };
  for (const el of controls) {
    const group = groupOf(groupKey(el));
    for (const item of "options" in el ? el.options : [el]) {
      const peers = group.get(item.value);
      if (peers) peers.push(item);
      else group.set(item.value, [item]);
    }
  }
  return groupOf;
}

// Remember what the visitor chose by value, since the morph may hand the element
// another value, and return the way to put it back. The touch and the focus follow the
// value too, or the next answer would look for them on the element left behind. A patch
// with a choice in it reads the whole page, as a radio it inserts unchecks any peer.
function holdChoices(
  ctx: Ctx,
  doc: Document,
  trees: Element[],
  snap: FocusSnapshot,
): () => void {
  const read = (): Control[] => [...doc.querySelectorAll<Control>(CONTROLS)];
  const all = trees.some((el) => matching(el, `option,${CONTROLS}`).length)
    ? read()
    : [];
  const mine = all.filter((el) => isActiveOrDirty(ctx, el) || ctx.isTouched(el));
  if (!mine[0]) return nothing;
  const before = readGroups(all);
  const names = new Map<Element, string>(all.map((el) => [el, el.name]));
  const held = mine.map((el) => {
    const pinned = isActiveOrDirty(ctx, el);
    const { type, name, value: own } = el;
    const box = type === "checkbox";
    const list = "options" in el;
    const live = list ? "selected" : "checked";
    const key = groupKey(el);
    const group = before(key);
    // Boxes of one name are ticked apart, so the clean ones still follow the server.
    const kept = (box ? [el as Choice] : [...group.values()].flat())
      .filter((item) => box || list || item[live])
      .map((item): Held => [item, item.value, item[live] === true]);
    // Rows of boxes with one shared value are told apart by the element alone.
    const shared = box && group.get(own)?.[1];
    return (after: typeof before): Handover => {
      const find = (item: Choice, value: string): Choice | undefined => {
        const peers = after(key).get(value) ?? [];
        const renumbered =
          !list &&
          item.isConnected &&
          item.value === value &&
          plain((item as HTMLInputElement).name) === plain(name);
        if (renumbered || peers.includes(item)) return item;
        // A control that came by this name from another row holds a choice of its own.
        return shared
          ? undefined
          : peers.find((peer) => list || (names.get(peer) ?? name) === name);
      };
      const found = kept.flatMap(([item, value, on]): Held[] => {
        const target = find(item, value);
        return target ? [[target, value, on]] : [];
      });
      const heir = list ? el : find(el, own);
      if (heir && snap.el === el) snap.el = heir;
      // Once every chosen value is gone from the list, the answer of the server stands.
      if (found.some(isOn) !== kept.some(isOn)) return [el, undefined];
      if (pinned) for (const [target, , on] of found) target[live] = on;
      return [el, heir];
    };
  });
  return () => {
    const after = readGroups(read());
    ctx.carry(held.map((restore) => restore(after)));
  };
}

type TextField = HTMLInputElement | HTMLTextAreaElement;

interface FocusSnapshot {
  el: Element | null;
  range?: [
    field: TextField,
    start: number,
    end: number,
    direction: NonNullable<TextField["selectionDirection"]>,
  ];
}

function snapshotFocus(doc: Document): FocusSnapshot {
  const el = doc.activeElement;
  if (!(el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement))
    return { el };
  const { selectionStart: start, selectionEnd: end, selectionDirection: way } = el;
  return start === null || end === null || way === null
    ? { el }
    : { el, range: [el, start, end, way] };
}

// Restore focus only on a real loss, a stray focus() is itself visible. A reused
// active node keeps focus natively since it never left the document.
function restoreFocus(doc: Document, { el, range }: FocusSnapshot): void {
  if (el === null || el === doc.body) return;
  if (doc.activeElement === el || !el.isConnected) return;
  (el as HTMLElement).focus();
  // The morph may have turned the field into a type without a selection.
  if (range && range[0].selectionStart !== null) {
    const [field, ...selection] = range;
    field.setSelectionRange(...selection);
  }
}

// Parse a string through an inert <template>, a non-string is already parsed.
function parseContent(
  target: Element,
  html: string | Element | DocumentFragment,
): Element | DocumentFragment {
  if (typeof html !== "string") return html;
  const template = target.ownerDocument.createElement("template");
  template.innerHTML = html;
  return template.content;
}

function prepare(
  doc: Document,
  olds: Iterable<Element>,
  fresh: Iterable<Element>,
  options: MorphOptions,
  body: (ctx: Ctx, persistent: Set<string>) => void,
): void {
  const keyed = options.keyed;
  const ids = new Map<Element, Set<string>>();
  const oldUniverse = new Set<string>();
  const newUniverse = new Set<string>();
  for (const el of olds) collectIds(el, ids, oldUniverse, keyed);
  for (const el of fresh) collectIds(el, ids, newUniverse, keyed);
  const persistent = new Set<string>();
  for (const id of oldUniverse) {
    if (newUniverse.has(id)) persistent.add(id);
  }
  const ctx: Ctx = {
    isDirty: no,
    isTouched: no,
    carry: nothing,
    move: defaultMove,
    beforeNode: nothing,
    afterNode: nothing,
    onDiscard: nothing,
    events: false,
    styled: false,
    ...options,
    ids,
  };
  const snap = snapshotFocus(doc);
  const restoreChoices = holdChoices(ctx, doc, [...olds, ...fresh], snap);
  body(ctx, persistent);
  restoreChoices();
  restoreFocus(doc, snap);
}

/** Bring target up to html and return the root, a new node if the root tag changed. */
export function morph(
  target: Element,
  html: string | Element | DocumentFragment,
  options: MorphOptions = {},
): Element {
  const content = parseContent(target, html);
  if (options.mode === "children") {
    morphRange([target, null, null], content, options);
    return target;
  }
  const root =
    content instanceof DocumentFragment ? content.firstElementChild : content;
  if (root === null) return target;
  let result: Element = target;
  prepare(target.ownerDocument, [target], [root], options, (ctx, persistent) => {
    if (target.tagName === root.tagName) {
      morphNode(ctx, target, root, persistent);
      return;
    }
    // A changed root tag recreates the node in the target's position.
    const parent = target.parentNode;
    if (parent !== null) {
      parent.insertBefore(root, target);
      fireRemoved(target);
      target.remove();
    }
    result = root;
  });
  return result;
}

export type Bounds = [parent: Element, start: Node | null, end: Node | null];

export function between([parent, start, end]: Bounds): Element[] {
  const found: Element[] = [];
  for (
    let node = start ? start.nextSibling : parent.firstChild;
    node && node !== end;
    node = node.nextSibling
  )
    if (isElement(node)) found.push(node);
  return found;
}

export function morphRange(
  bounds: Bounds,
  content: Element | DocumentFragment,
  options: MorphOptions = {},
): void {
  const [parent, start, end] = bounds;
  const first = start ? start.nextSibling : parent.firstChild;
  const olds = between(bounds);
  prepare(parent.ownerDocument, olds, content.children, options, (ctx, ids) =>
    morphChildren(ctx, parent, content, ids, first, end),
  );
}
