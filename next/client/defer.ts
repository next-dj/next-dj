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
import { ORDER_ADOPT, ORDER_STAMP } from "./kernel";
import {
  ATTR_ADOPTED,
  ATTR_BOUNDARY,
  ATTR_BUSY,
  ATTR_CARRIER,
  ATTR_DEFER,
  ATTR_ERROR,
  ATTR_FETCH,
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
import type { Outcome, WireRequest } from "./wire";

const WRAPPER = `[${ATTR_BOUNDARY}][${ATTR_TOKEN}]`;
// What a request can fetch on its own, a wrapper by its token or a zone by its name.
const ADDRESSED = `${WRAPPER},[${ATTR_ZONE}]`;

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
  | "backoff"
>;

type BoundaryOp = (InnerPatch | MorphPatch | ReplacePatch) & {
  [CHUNK_STATE]?: string;
  [CHUNK_KIND]?: string;
  token?: string;
};

// The status of a bare refusal, as an envelope brings what its boundary shows.
const statusOf = ({ error, envelope }: Outcome): number =>
  !envelope && error?.kind === "http" ? error.status : 0;

const rearm = ({ error }: Outcome): { status: string } => ({
  status: error !== undefined && error.kind !== "http" ? "error" : "ok",
});

export function createDefer(
  kernel: DeferHost,
  listening: AddEventListenerOptions = {},
): Left {
  const doc = document;
  const { partial } = kernel;
  const send = (request: WireRequest): Promise<Outcome> => partial.fetch(request);
  const trips = new WeakMap<Element, string>();
  const retried = new WeakSet<Element>();
  let reloaded = false;
  const queues = new WeakMap<Element, string>();
  let halted = false;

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
      if (auto) reloadOnce(forbid);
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

  // A boundary a stream left incomplete that no request can reach, in no zone and with no
  // token, is a response cut short: the page loads once and the server streams it again,
  // as a retry control outside every address does.
  function unreachable(el: Element): void {
    if (reloaded || !el.hasAttribute(ATTR_BOUNDARY)) return;
    reloaded = true;
    reloadOnce();
  }

  // Each boundary a stream left incomplete is retried once after a jittered backoff and
  // no sooner than the overload breaker of its origin allows, so no stampede follows.
  function incomplete(el: Element): void {
    const target = el.closest(ADDRESSED);
    if (halted || retried.has(target ?? el)) return;
    retried.add(target ?? el);
    if (target === null) return unreachable(el);
    const url = partial.layers.urlFor(target);
    const later = (): void => {
      const wait = kernel.backoff(url);
      if (halted) return;
      if (wait > 0) setTimeout(later, wait);
      else void request(target, true);
    };
    setTimeout(later, kernel.backoff(url, 1));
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
    if (mode === "visible") kernel.watch(el, () => request(el, true).then(rearm));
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

  // The harness tears the chunk down between cases, a page keeps it armed.
  TEST: listening.signal?.addEventListener("abort", () => (halted = true));
  doc.addEventListener("click", onClick, listening);
  kernel.hook("before", ORDER_ADOPT, (detail) => eachBoundary(detail, carry));
  kernel.hook("applied", ORDER_STAMP, (applied) => eachBoundary(applied, stamp));
  kernel.serve("fetch", (el) => request(el));
  partial.onMount(`${WRAPPER}[${ATTR_STATE}=idle]`, activate);
  matching(doc, `[${ATTR_ERROR}=incomplete]`).forEach(incomplete);
  return incomplete;
}
