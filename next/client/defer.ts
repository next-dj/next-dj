// The client trip of a deferred boundary: fetch its content once it loads or comes into
// view, retry an incomplete one with jitter, and back off on overload.

import type {
  Applied,
  BeforeApply,
  InnerPatch,
  Landed,
  MorphPatch,
  ReplacePatch,
} from "./apply";
import { focusable } from "./events";
import type { Left } from "./drain";
import type { Kernel } from "./kernel";
import { ORDER_ADOPT, ORDER_HOLD } from "./kernel";
import {
  ATTR_ADOPTED,
  ATTR_ASKS,
  ATTR_BOUNDARY,
  ATTR_BOUNDARY_KEY,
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
  NEVER,
  PLACE_BODY,
  TOKEN_FIELD,
  matching,
  none,
  resolveUrl,
  screenKey,
  streaming,
} from "./protocol";
import type { Moment, PageUrl } from "./protocol";
import type { Sent } from "./triggers";
import type { Outcome, WireRequest } from "./wire";

const WRAPPER = `[${ATTR_BOUNDARY}][${ATTR_TOKEN}]`;
// What a request can fetch on its own, a wrapper by its token or a zone by its name.
const ADDRESSED = `${WRAPPER},[${ATTR_ZONE}]`;
const INCOMPLETE = `[${ATTR_ERROR}=incomplete]`;
const IDLE = `[${ATTR_STATE}=idle]`;
const MANUAL = `[${ATTR_BOUNDARY}][${ATTR_DEFER}=manual]`;
// One the visitor has opened, ready or failed once answered and loading on its way.
const OPENED = `${MANUAL}:not(${IDLE})`;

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
  | "now"
  | "order"
  | "verdict"
>;

type BoundaryOp = (InnerPatch | MorphPatch | ReplacePatch) & {
  [CHUNK_STATE]?: string;
  [CHUNK_KIND]?: string;
  token?: string;
};

// What a boundary asks for, the same over the renders of one question. The boundary of a
// stream carries no digest of it and goes by its key.
const questionOf = (el: Element): string | null =>
  el.getAttribute(ATTR_ASKS) ?? el.getAttribute(ATTR_BOUNDARY_KEY);

// The id and the token of a boundary, which each render draws anew.
const renderOf = (el: Element): string => `${el.id} ${el.getAttribute(ATTR_TOKEN)}`;

export function createDefer(
  kernel: DeferHost,
  listening: AddEventListenerOptions = {},
): Left {
  const doc = document;
  const { partial } = kernel;
  const send = (request: WireRequest): Promise<Outcome> => partial.fetch(request);
  // The render of each boundary that was asked for, and when.
  const asked = new WeakMap<Element, [render: string, at: Moment]>();
  const retried = new WeakSet<Element>();
  // The requests on their way, by the id of the boundary each was sent for.
  const going = new Map<string, Promise<Outcome>>();
  // The places of what the visitor had opened where the ops of now write, those of an
  // apply around this one included, and the place each `manual` boundary has past them.
  let opened: ReadonlySet<string | undefined> = new Set();
  let places: Map<Element, string> | undefined;

  // A 409 or an expired token needs a fresh page, which reloads no second time.
  const reloadOnce = (looped?: () => void): void =>
    void kernel.once(location.href, undefined, looped);

  // Focus inside a boundary its content replaced goes back to the new boundary, unless the
  // visitor has moved it elsewhere meanwhile.
  async function settled(el: Element, sent: WireRequest): Promise<Outcome> {
    const { id } = el;
    const active = doc.activeElement;
    const inside = el.contains(active) && active !== el ? active : null;
    const done = send(sent);
    if (sent.boundaries) going.set(id, done);
    const outcome = await done;
    if (going.get(id) === done) going.delete(id);
    const target = doc.getElementById(id) ?? (el as HTMLElement);
    if (inside?.isConnected === false && doc.activeElement === doc.body)
      focusable(target).focus();
    return outcome;
  }

  // Stop each request whose boundary has left the page or was drawn anew, as a render
  // gives it another id and asks by itself.
  function stop(): void {
    for (const id of going.keys())
      if (!doc.getElementById(id)) {
        going.delete(id);
        kernel.abort(id);
      }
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
    const { error } = outcome;
    // An envelope brings what its boundary shows, so only a bare refusal is acted on.
    if (kernel.verdict(outcome) !== "refusal" || error?.kind !== "http") return outcome;
    const { status, body } = error;
    // Only a DEBUG server explains a refused token, and only to the dev diagnostics.
    if ((status === 403 || status === 409) && body)
      kernel.diagnostics()?.rejected(el, body.trim());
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
    const sent = { url, zone, from: el, turn: auto ? undefined : "zone" } as const;
    return settled(el, sent);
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
  // no sooner than the overload breaker allows, so no stampede follows. One that a newer
  // answer has filled in the meantime is left to that answer.
  function incomplete(el: Element): void {
    const target = el.closest(ADDRESSED);
    if (target === null || retried.has(target)) return;
    retried.add(target);
    void kernel.calm(1, listening.signal).then((over) => {
      if (over && target.isConnected && matching(target, INCOMPLETE)[0])
        void request(target, true);
    });
  }

  function activate(el: Element): void {
    stop();
    const mode = el.getAttribute(ATTR_DEFER);
    // Asked for once a render, told by the last answer that wrote the boundary as well.
    const render = renderOf(el);
    const [last, at = NEVER] = asked.get(el) ?? [];
    const same = last === render && at >= kernel.order().written(el);
    if (same || !el.isConnected) return;
    asked.set(el, [render, kernel.now()]);
    if (mode === "load") load(el);
    if (mode === "visible") kernel.watch(el, () => see(el));
    if (opened.size && opened.has((places ??= placesOf()).get(el)))
      void request(el, true);
  }

  // The watch sends again what nothing answered, unless a press has filled the boundary
  // meanwhile or a render has put another thing in its element. A newer request stands in
  // for the one it dropped.
  function see(el: Element): Sent {
    if (el.getAttribute(ATTR_DEFER) !== "visible") return;
    if (el.getAttribute(ATTR_STATE) === "ready") return;
    const sent = going.get(el.id) ?? request(el, true);
    return sent.then((outcome) =>
      outcome.status === "dropped" ? none("ok") : outcome,
    );
  }

  // The place of each `manual` boundary, by the zone it is in, its question and its turn
  // among the equal ones there, which nothing but their order tells apart.
  function placesOf(): Map<Element, string> {
    const turns = new Map<string, number>();
    return new Map(
      matching(doc, MANUAL).map((el) => {
        const zone = el.closest(`[${ATTR_ZONE}]`)?.getAttribute(ATTR_ZONE);
        const asks = screenKey(el, `${zone} ${questionOf(el)}`);
        const turn = turns.get(asks) ?? 0;
        turns.set(asks, turn + 1);
        return [el, `${turn} ${asks}`];
      }),
    );
  }

  // Note what the visitor had opened where the ops are about to write, so its next render
  // is asked for as it mounts. Another page opens none of it.
  function capture(targets: readonly Element[], page: boolean): Landed {
    const outer = opened;
    places = undefined;
    // A boundary that is a target itself takes its own content.
    const own = targets.flatMap((el) => Array.from(el.querySelectorAll(OPENED)));
    if (page) opened = new Set();
    else if (own.length) {
      const stood = placesOf();
      opened = new Set([...outer, ...own.map((el) => stood.get(el))]);
    }
    return (applied) => {
      eachBoundary(applied, stamp);
      stop();
      opened = outer;
      places = undefined;
    };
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
  kernel.hook("ops", ORDER_HOLD, capture);
  kernel.serve("fetch", (el) => request(el));
  partial.onMount(WRAPPER + IDLE, activate);
  matching(doc, INCOMPLETE).forEach(incomplete);
  return incomplete;
}
