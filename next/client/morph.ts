// The morph engine brings an old subtree up to new HTML by reusing the live
// nodes that still match, so focus, caret, typed values, open details, and
// scroll survive a patch. Matching runs on id-sets, then a child walk reuses.

import { defaultMove } from "./adapters";
import type { Handover } from "./dirty";
import {
  ATTR_ACTION,
  ATTR_BUSY,
  ATTR_KEEP,
  ATTR_KEY,
  ATTR_RECORD,
  ATTR_ZONE,
  matching,
} from "./protocol";
import { isBusy } from "./state";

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

// Read once ahead of the morph, the ids that vote for each node and the name of each one.
interface Identities {
  ids: Map<Node, Set<string>>;
  names: Map<Node, string>;
}

type Ctx = Required<Omit<MorphOptions, "mode" | "keyed">> &
  Identities & {
    // Live in both trees, as an id on one side owns no match and cannot vote.
    persistent: Set<string>;
  };

const no = (): boolean => false;
const nothing = (): void => undefined;

type Keyed = MorphOptions["keyed"];

// Build the id-sets of one side and return every id in it. Each element's id bubbles into
// every ancestor's set, so a wrapper without an id still votes through its descendants. It
// stops below a key, a record or a zone, which is known by its name alone, so the ids that
// every form of a list repeats speak for none of its rows.
//
// The server names an element by its key, the action a form posts to and the record it
// edits, the zone, and the id of a kept node, as page code holds the state of that one.
// None stands for one of another name. The spaces keep a name apart from every id.
function collectIds(
  roots: Iterable<Element>,
  { ids, names }: Identities,
  keyed: Keyed,
): Set<string> {
  const universe = new Set<string>();
  const alone = `[${ATTR_KEY}],[${ATTR_RECORD}],[${ATTR_ZONE}]`;
  const tagged = `[id],[${ATTR_ACTION}],[${ATTR_KEEP}],${alone}`;
  for (const root of roots)
    for (const el of matching(root, tagged)) {
      // Through getAttribute, since the `id` property is subject to DOM clobbering, where
      // an `<input name="id">` shadows form.id.
      const own = el.getAttribute("id");
      const key = el.getAttribute(ATTR_KEY);
      const action = el.getAttribute(ATTR_ACTION);
      const record = el.getAttribute(ATTR_RECORD);
      const zone = el.getAttribute(ATTR_ZONE);
      const kept = el.hasAttribute(ATTR_KEEP);
      if (own !== null && key !== null) keyed?.(el);
      const name = `${key} ${action} ${record} ${zone} ${kept && own}`;
      const single = key ?? record ?? zone;
      if (kept || (single ?? action) !== null) {
        names.set(el, name);
        universe.add(name);
      }
      const known = single === null ? own : name;
      const id = known ?? name;
      universe.add(id);
      let node: Element | null = el;
      do {
        ids.set(node, (ids.get(node) ?? new Set()).add(id));
        // Every row may post to one action or hold a kept node without an id, so such a
        // name speaks for no element around.
        node = node === root || known === null ? null : node.parentElement;
      } while (node && !node.matches(alone));
    }
  return universe;
}

type Ids = Set<string> | undefined;

function intersects(ids: Ids, others: Ids): boolean {
  if (ids && others) for (const id of ids) if (others.has(id)) return true;
  return false;
}

function isElement(node: Node): node is Element {
  return node.nodeType === 1;
}

/** Whether a morph leaves the content of an element alone, as page code owns it. */
export const sealed = (el: Element): boolean =>
  el.hasAttribute(ATTR_KEEP) || el.tagName.includes("-") || el.shadowRoot !== null;

/** The zones whose render reaches an element, the closest one first. */
export function zonesOver(el: Element | null): Element[] {
  const zones: Element[] = [];
  for (let up = el; up && !sealed(up); up = up.parentElement)
    if (up.hasAttribute(ATTR_ZONE)) zones.push(up);
  return zones;
}

// Whether the old node may stand for the new one. Their ids may differ, as the server
// draws the ids of deferred boundaries anew.
const pairs = ({ names }: Identities, old: Node, fresh: Node): boolean =>
  old.nodeName === fresh.nodeName && names.get(old) === names.get(fresh);

// Whether an old node has a name that no new one asks for. It pairs with nothing, and at
// the pointer it would keep the nodes after it from their pairs.
function gone({ names, persistent }: Ctx, node: Node): boolean {
  const name = names.get(node);
  return name !== undefined && !persistent.has(name);
}

// Whether an old node ahead of a match only stands in its way, a text, or an element
// around records of which the answer holds none. A move of the match past it would move
// every row that follows as well.
function spent({ ids, persistent }: Ctx, node: Node): boolean {
  let lost = node.nodeType === 3;
  for (const id of ids.get(node) ?? []) {
    if (persistent.has(id)) return false;
    lost ||= id.includes(" ");
  }
  return lost;
}

// Find a match for one new child. A hard match is searched along the whole scan, a
// soft match only at the pointer, which is reserved when it carries a persistent id.
function findMatch(
  ctx: Ctx,
  pointer: Node | null,
  newChild: Node,
  end: Node | null,
): Node | null {
  // A child with no persistent id can only soft match, so a list of id-less rows
  // costs one step per row instead of a scan of every sibling left.
  const ids = ctx.ids.get(newChild);
  if (intersects(ids, ctx.persistent)) {
    for (let scan = pointer; scan && scan !== end; scan = scan.nextSibling) {
      // A hard match is a pair that shares an id. The ids of the new child are walked, as
      // an old element around a long list holds the names of all its rows.
      if (intersects(ids, ctx.ids.get(scan)) && pairs(ctx, scan, newChild)) return scan;
    }
  }
  // A soft match is a pair at the pointer, whose ids no hard match may still ask for.
  return pointer &&
    pointer !== end &&
    pairs(ctx, pointer, newChild) &&
    !intersects(ctx.ids.get(pointer), ctx.persistent)
    ? pointer
    : null;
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

// Take an old node out and return the one after it.
function discard(ctx: Ctx, node: Node): Node | null {
  const after = node.nextSibling;
  if (ctx.onDiscard(node) !== false) {
    if (isElement(node)) fireRemoved(node);
    (node as ChildNode).remove();
  }
  return after;
}

// Sync the live value/checked/selected. A typed value stays when the field is active or
// dirty under the name it had, as another name makes it another field. A choice always
// follows the server here and holdChoices puts it back.
function syncLive(ctx: Ctx, oldEl: Element, newEl: Element, was: string | null): void {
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
    if (plain(was ?? "") !== plain(o.name) || !isActiveOrDirty(ctx, o))
      o.value = n.value;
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
function morphNode(ctx: Ctx, oldEl: Element, newEl: Element): void {
  if (ctx.beforeNode(oldEl, newEl) === false) return;
  if (!emit(ctx, oldEl, "next:morph-element", { newNode: newEl })) return;

  // A keep node is left untouched so a foreign root mounted into it survives.
  if (!oldEl.hasAttribute(ATTR_KEEP)) {
    // A checked radio that takes a new name would uncheck the group it enters.
    if (oldEl instanceof HTMLInputElement) oldEl.checked = false;
    const was = oldEl.getAttribute("name");
    syncAttributes(ctx, oldEl, newEl);
    syncLive(ctx, oldEl, newEl, was);
    // A hyphenated tag or a shadow root is atomic. Only its attributes sync, and the
    // engine never morphs its children or enters the shadow root.
    if (!sealed(oldEl)) morphChildren(ctx, oldEl, newEl);
  }
  ctx.afterNode(oldEl, newEl);
}

// New children walk left to right against an insertion pointer into the old ones. A
// match at the pointer morphs in place, a match further on moves before it.
function morphChildren(
  ctx: Ctx,
  oldParent: Element,
  newParent: ParentNode,
  first: Node | null = oldParent.firstChild,
  end: Node | null = null,
): void {
  let pointer = first;
  let newChild = newParent.firstChild;
  while (newChild) {
    const next = newChild.nextSibling;
    while (pointer && pointer !== end && gone(ctx, pointer))
      pointer = discard(ctx, pointer);
    const match = findMatch(ctx, pointer, newChild, end);
    if (match) {
      while (pointer && pointer !== match && spent(ctx, pointer))
        pointer = discard(ctx, pointer);
      if (match === pointer) pointer = match.nextSibling;
      else ctx.move(oldParent, match, pointer);
      applyMatch(ctx, match, newChild);
    }
    // Unmatched, the only path new content takes into the document.
    else if (ctx.beforeNode(null, newChild) !== false)
      oldParent.insertBefore(newChild, pointer);
    newChild = next;
  }
  while (pointer && pointer !== end) pointer = discard(ctx, pointer);
}

// A match always shares its new pair's tag, so an atomic element with a changed
// tag never matches. It is inserted new and the old one discarded, which gives a
// custom element the correct connected and disconnected callbacks.
function applyMatch(ctx: Ctx, match: Node, newChild: Node): void {
  if (isElement(match)) morphNode(ctx, match, newChild as Element);
  // A text or a comment matches its own kind, only the value is synced.
  else if (match.nodeValue !== newChild.nodeValue) match.nodeValue = newChild.nodeValue;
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

// The field of one record, as the keyed rows of a form may repeat a name.
const label = (el: Element): string =>
  `${el.closest(`[${ATTR_KEY}]`)?.getAttribute(ATTR_KEY)} ${el.getAttribute("name")}`;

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
  const labels = new Map<Element, string>(all.map((el) => [el, label(el)]));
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
          : peers.find(
              (peer) => list || (labels.get(peer) ?? label(peer)) === labels.get(item),
            );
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
  if (!el || el === doc.body) return;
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
  body: (ctx: Ctx) => void,
): void {
  const found: Identities = { ids: new Map(), names: new Map() };
  const known = collectIds(olds, found, options.keyed);
  const asked = collectIds(fresh, found, options.keyed);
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
    ...found,
    persistent: new Set([...known].filter((id) => asked.has(id))),
  };
  const snap = snapshotFocus(doc);
  const restoreChoices = holdChoices(ctx, doc, [...olds, ...fresh], snap);
  body(ctx);
  restoreChoices();
  restoreFocus(doc, snap);
}

/** Bring target up to html and return the root, a new node where the two never pair. */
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
  if (!root) return target;
  let result: Element = target;
  prepare(target.ownerDocument, [target], [root], options, (ctx) => {
    if (pairs(ctx, target, root)) {
      morphNode(ctx, target, root);
      return;
    }
    // A root of another tag or name recreates the node in the target's position.
    const parent = target.parentNode;
    if (parent) {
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
  prepare(parent.ownerDocument, olds, content.children, options, (ctx) =>
    morphChildren(ctx, parent, content, first, end),
  );
}
