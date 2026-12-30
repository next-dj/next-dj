// The client trip of a deferred boundary: fetch its content once it loads or comes into
// view, retry an incomplete one with jitter, and back off on overload.

import type {
  Applied,
  BeforeApply,
  InnerPatch,
  MorphPatch,
  ReplacePatch,
} from "./apply";
import { focusable } from "./events";
import type { Left } from "./drain";
import type { Kernel } from "./kernel";
import { ORDER_ADOPT, ORDER_CAPTURE, ORDER_STAMP } from "./kernel";
import {
  ATTR_ADOPTED,
  ATTR_BOUNDARY,
  ATTR_BOUNDARY_KEY,
  ATTR_BUSY,
  ATTR_CARRIER,
  ATTR_DEFER,
  ATTR_DIALOG,
  ATTR_ERROR,
  ATTR_FETCH,
  ATTR_KEY,
  ATTR_PREFIX,
  ATTR_RETRY,
  ATTR_STATE,
  ATTR_TOKEN,
  ATTR_ZONE,
  CHUNK_KIND,
  CHUNK_STATE,
  HEADER_BOUNDARY,
  HEADER_ZONE,
  PLACE_BODY,
  TOKEN_FIELD,
  matching,
  none,
  resolveUrl,
  streaming,
} from "./protocol";
import type { PageUrl } from "./protocol";
import type { Sent } from "./triggers";
import type { Outcome, WireRequest } from "./wire";

const WRAPPER = `[${ATTR_BOUNDARY}][${ATTR_TOKEN}]`;
// What a request can fetch on its own, a wrapper by its token or a zone by its name.
const ADDRESSED = `${WRAPPER},[${ATTR_ZONE}]`;
const IDLE = `[${ATTR_STATE}=idle]`;
const MANUAL = `[${ATTR_BOUNDARY}][${ATTR_DEFER}=manual]`;
// One the visitor has asked for, ready once filled and loading on its way.
const PRESSED = `${MANUAL}:not(${IDLE})`;
const NAMES = [ATTR_KEY, ATTR_ZONE, ATTR_DIALOG];

export type DeferHost = Pick<
  Kernel,
  | "partial"
  | "serve"
  | "hook"
  | "watch"
  | "diagnostics"
  | "abort"
  | "leave"
  | "once"
  | "calm"
>;

type BoundaryOp = (InnerPatch | MorphPatch | ReplacePatch) & {
  [CHUNK_STATE]?: string;
  [CHUNK_KIND]?: string;
  token?: string;
};

// The status of a bare refusal, as an envelope brings what its boundary shows.
const statusOf = ({ error, envelope }: Outcome): number =>
  !envelope && error?.kind === "http" ? error.status : 0;

// The way down to a boundary, the same over two renders. Each element on it goes by its
// name, else by its tag, and a wrapper never by its id, which every render draws anew.
const placeOf = ({ parentElement: up }: Element): string =>
  up
    ? placeOf(up) +
      " " +
      (NAMES.map((name) => up.getAttribute(name)).find(Boolean) ??
        ((!up.hasAttribute(ATTR_BOUNDARY) && up.id) || up.tagName))
    : "";
// The call a boundary comes from, without the count its key adds for each render of an
// included template, which moves as rows come and go.
const callOf = (el: Element): string =>
  String(el.getAttribute(ATTR_BOUNDARY_KEY)).replace(/^([^.:]*)\.\d+/, "$1");

export function createDefer(
  kernel: DeferHost,
  listening: AddEventListenerOptions = {},
): Left {
  const doc = document;
  const { partial } = kernel;
  const send = (request: WireRequest): Promise<Outcome> => partial.fetch(request);
  const trips = new WeakMap<Element, string>();
  const retried = new WeakSet<Element>();
  const queues = new WeakMap<Element, string>();
  // The boundaries the visitor has asked for, read ahead of the ops that may replace one.
  let pressed = new Set<string>();

  // A 409 or an expired token needs a fresh page, which reloads no second time.
  const reloadOnce = (looped?: () => void): void =>
    void kernel.once(location.href, undefined, looped);

  // Focus inside a boundary its content replaced goes back to the new boundary.
  async function settled(el: Element, sent: WireRequest): Promise<Outcome> {
    const active = doc.activeElement;
    const inside = el.contains(active) && active !== el ? active : null;
    const outcome = await send(sent);
    const target = doc.getElementById(el.id) ?? (el as HTMLElement);
    if (inside !== null && !inside.isConnected) focusable(target).focus();
    return outcome;
  }

  // A morph that reuses an element under the id of a new render leaves the trip of the
  // old id on a queue of its own, whose release would put back a stale state, so the
  // activation drops it even while a visible boundary waits out of view.
  function requeue(el: Element): void {
    const last = queues.get(el);
    if (last !== undefined && last !== el.id) kernel.abort(last);
    queues.set(el, el.id);
  }

  // The token travels where the boundary's carrier says, in a header or a form body.
  async function boundary(
    el: Element,
    page: PageUrl,
    token: string,
    auto: boolean,
  ): Promise<Outcome> {
    const [place, field = TOKEN_FIELD] = (el.getAttribute(ATTR_CARRIER) ?? "").split(
      ":",
    );
    const headers: Record<string, string> = { [HEADER_ZONE]: el.id };
    const turn = auto ? undefined : "zone";
    const sent: WireRequest = {
      url: page,
      from: el,
      headers,
      queue: el.id,
      boundaries: [el],
      turn,
    };
    if (place === PLACE_BODY) {
      sent.method = "POST";
      sent.abortable = true;
      sent.body = new URLSearchParams({ [field]: token });
    } else headers[HEADER_BOUNDARY] = token;
    const outcome = await settled(el, sent);
    const status = statusOf(outcome);
    // Only a DEBUG server explains a refused token, and only to the dev diagnostics.
    const { error } = outcome;
    if ((status === 403 || status === 409) && error?.kind === "http" && error.body)
      kernel.diagnostics()?.rejected(el, error.body.trim());
    if (status === 409) reloadOnce();
    const forbid = (): void => el.setAttribute(ATTR_ERROR, "forbidden");
    if (status === 403) {
      if (auto && !el.matches(MANUAL)) reloadOnce(forbid);
      else forbid();
    }
    return outcome;
  }

  function request(el: Element, auto = false): Promise<Outcome> {
    const token = el.getAttribute(ATTR_TOKEN);
    const zone = el.getAttribute(ATTR_ZONE);
    const url = resolveUrl(partial.layers.urlFor(el), doc);
    if (url === undefined) return Promise.resolve(none("dropped"));
    if (token !== null) return boundary(el, url, token, auto);
    if (zone === null) return Promise.resolve(none("dropped"));
    return settled(el, { url, zone, from: el, turn: auto ? undefined : "zone" });
  }

  function retry(control: Element): void {
    const owner = control.closest(ADDRESSED);
    if (owner === null) kernel.leave();
    else void request(owner);
  }

  // A load boundary is fetched after the parse, unless the page streams, where the
  // document is still parsing as the boundaries arrive.
  function load(el: Element): void {
    const fetch = (): void => void request(el, true);
    if (doc.readyState === "loading" && !streaming(doc))
      doc.addEventListener("DOMContentLoaded", fetch, { ...listening, once: true });
    else fetch();
  }

  // Each boundary a stream left incomplete is retried once after a jittered backoff and
  // no sooner than the overload breaker of its origin allows, so no stampede follows.
  function incomplete(el: Element): void {
    const target = el.closest(ADDRESSED);
    if (target === null || retried.has(target)) return;
    retried.add(target);
    void kernel
      .calm(partial.layers.urlFor(target), 1, listening.signal)
      .then((over) => void (over && request(target, true)));
  }

  // A navigation that lands twice morphs a boundary in place under the id of the new
  // render, so the id and the token together name one trip of the element.
  function activate(el: Element): void {
    const mode = el.getAttribute(ATTR_DEFER);
    const trip = [el.id, el.getAttribute(ATTR_TOKEN)].join(" ");
    if (trips.get(el) === trip) return;
    trips.set(el, trip);
    requeue(el);
    if (mode === "load") load(el);
    if (mode === "visible") kernel.watch(el, () => see(el));
  }

  // The watch sends again what nothing answered, unless a press has filled the boundary
  // meanwhile. An envelope is an answer whatever its status, and a newer request stands
  // in for the one it dropped.
  function see(el: Element): Sent {
    if (el.getAttribute(ATTR_STATE) === "ready") return;
    return request(el, true).then((outcome) =>
      outcome.envelope || outcome.status === "dropped" ? none("ok") : outcome,
    );
  }

  // The manual boundaries that match by their call and place, without the ones that share
  // both with any other one, as nothing tells those apart.
  function manual(selector: string): [name: string, el: Element][] {
    const all = new Map<string, Element | null>();
    for (const el of doc.querySelectorAll(MANUAL)) {
      const name = callOf(el) + placeOf(el);
      all.set(name, all.has(name) ? null : el);
    }
    return [...all].flatMap(([name, el]) =>
      el?.matches(selector) ? [[name, el]] : [],
    );
  }

  // Every name is spelled out over the whole page, so only an op about to change what the
  // visitor has asked for pays for it.
  function capture(targets: readonly Element[]): void {
    const held = targets.some((target) => matching(target, PRESSED).length);
    pressed = new Set(held ? manual(PRESSED).map(([name]) => name) : []);
  }

  // Ask again for what the visitor saw, unless the answer brought another page.
  function askAgain({ envelope }: Applied): void {
    const ops = envelope.ops as readonly BoundaryOp[];
    if (!pressed.size || ops.some(({ target }) => target?.slot ?? target?.body)) return;
    for (const [name, el] of manual(IDLE))
      if (pressed.has(name)) void request(el, true);
  }

  function eachBoundary(
    { envelope }: BeforeApply | Applied,
    run: (op: BoundaryOp, el: Element) => void,
  ): void {
    for (const op of envelope.ops as readonly BoundaryOp[]) {
      const el = doc.getElementById(op.target?.boundary ?? "");
      if (el !== null) run(op, el);
    }
  }

  // An adopted boundary is replaced by its content's root, so that root takes over the
  // id and the data-next attributes the boundary carried.
  function carry(op: BoundaryOp, el: Element): void {
    if (op.op !== "morph" || !el.hasAttribute(ATTR_ADOPTED)) return;
    const parsed = doc.createElement("template");
    parsed.innerHTML = op.html ?? "";
    const root = parsed.content.firstElementChild;
    if (root === null) return;
    for (const { name, value } of el.attributes) {
      if (
        (name === "id" ||
          (name.startsWith(ATTR_PREFIX) && !name.startsWith(ATTR_BUSY))) &&
        !root.hasAttribute(name)
      )
        root.setAttribute(name, value);
    }
    // Handed over as the nodes they are, so the markup is parsed once.
    op.content = parsed.content;
    delete op.html;
  }

  function stamp(op: BoundaryOp, el: Element): void {
    if (op[CHUNK_STATE] !== undefined)
      el.setAttribute(ATTR_STATE, op[CHUNK_STATE] === "error" ? "error" : "ready");
    if (op[CHUNK_STATE] === "error")
      el.setAttribute(ATTR_ERROR, op[CHUNK_KIND] ?? "error");
    if (op.token === undefined) return;
    el.setAttribute(ATTR_TOKEN, op.token);
  }

  function onClick(event: Event): void {
    const target = event.target;
    const control =
      target instanceof Element
        ? target.closest(`[${ATTR_FETCH}],[${ATTR_RETRY}]`)
        : null;
    if (control === null) return;
    const wrapper = control.hasAttribute(ATTR_FETCH)
      ? control.closest(WRAPPER)
      : control;
    if (wrapper === null) return;
    event.preventDefault();
    if (wrapper === control) retry(control);
    else void request(wrapper);
  }

  doc.addEventListener("click", onClick, listening);
  kernel.hook("before", ORDER_ADOPT, (detail) => eachBoundary(detail, carry));
  // Past the hook of a reload, which puts the live nodes back ahead of the ops.
  kernel.hook("ops", ORDER_CAPTURE, capture);
  kernel.hook("applied", ORDER_STAMP, (applied) => {
    eachBoundary(applied, stamp);
    askAgain(applied);
  });
  kernel.serve("fetch", (el) => request(el));
  partial.onMount(WRAPPER + IDLE, activate);
  matching(doc, `[${ATTR_ERROR}=incomplete]`).forEach(incomplete);
  return incomplete;
}
