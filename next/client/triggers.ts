// Delegated handlers for the data-next-* triggers, bound once on the document.
// Sentinels are armed per inserted subtree after each apply and wait for the observer.

import {
  defaultClock,
  defaultConfirm,
  defaultObserver,
  defaultVisibility,
} from "./adapters";
import type { HistoryAdapter } from "./apply";
import type { LazyModule } from "./chunks";
import { inPlace, isPlainActivation } from "./events";
import { FORMS } from "./forms";
import type { Forms, FormsFactory } from "./forms";
import type { Order } from "./order";
import {
  ATTR_ACTION,
  ATTR_BOUNDARY,
  ATTR_CONFIRM,
  ATTR_DEFER,
  ATTR_ERROR,
  ATTR_KEY,
  ATTR_MARGIN,
  ATTR_MERGE,
  ATTR_PENDING,
  ATTR_POLL,
  ATTR_TARGET,
  ATTR_TRANSPORT,
  HEADER_MERGE,
  NUMBER_FIELD,
  ORIGIN_FIELD,
  faultOf,
  holding,
  matching,
  none,
  actionUrl,
  absolute,
  asUrl,
  linkUrl,
  pageKey,
  pageOf,
  put,
  resolveUrl,
  verdictOf,
} from "./protocol";
import type {
  Diagnostics,
  Fire,
  Judged,
  PageUrl,
  Verdict,
  WireTransport,
} from "./protocol";
import { isBusy, step } from "./state";
import { asked, targetZone } from "./submit";
import type { VisibilityAdapter } from "./sse";
import type { Clock, Errand, Outcome, Wire, WireRequest } from "./wire";
import type { Zones, ZonesFactory } from "./zones";

/** The geometry seam over IntersectionObserver, which jsdom does not model. */
export interface IntersectionAdapter {
  observe(el: Element, onView: (visible: boolean) => void, margin: string): () => void;
}

/** The confirm gate, injectable so tests drive accept and cancel without a dialog. */
export type ConfirmAdapter = (text: string) => boolean;

/** A request the triggers hand to the partial fetch. */
export type TriggerRequest = Omit<
  WireRequest,
  "from" | "wait" | "navigate" | "boundaries" | "send"
> & { from: Element };

/** A form submit, its url resolved as the browser would, as spelled if unparsable. */
export type Submission = Omit<TriggerRequest, "url"> & { url: string };

/** The request of a pagination link, the batch it fetches and the zones it fills. */
export type PageRequest = TriggerRequest & { zone: string };

/** The seams the triggers draw on. */
export interface TriggerDeps {
  // The partial fetch, named by zone and merge intent, never selectors.
  fetch: (request: TriggerRequest, errand?: Errand) => Promise<Outcome>;
  // The send of a pagination link, which a pager may own.
  page: (link: Element, request: PageRequest, errand: Errand) => Sent;
  // Whether a mutation is locked, so a press on its form in flight marks nothing.
  locked: (request: TriggerRequest) => boolean;
  // Abort the in-flight request on a queue, so a submit cancels its own validation.
  abort: (queue: string | Element) => void;
  // The ms a request holds back, the overload window or the backoff of a retry.
  backoff: Wire["backoff"];
  // Wait those ms, and on while another answer opens a longer window meanwhile.
  calm: Wire["calm"];
  // What is in flight for the zones of a page and when what they show was asked for.
  order: () => Pick<Order, "taken" | "shows" | "pay">;
  document?: Document;
  clock?: Clock;
  observer?: IntersectionAdapter;
  // The tab-visibility seam the SSE bridge shares, a hidden tab holds no poll timers.
  visibility?: VisibilityAdapter;
  // The zone re-GETs and the poller, exported by the zones chunk.
  zones: LazyModule<ZonesFactory>;
  // The inline validation and filter forms, exported by the forms chunk.
  forms?: LazyModule<FormsFactory> | undefined;
  // The owning page of an element.
  pageUrl: (el: Element) => string;
  // The confirm gate. Absent, the default calls window.confirm.
  confirm?: ConfirmAdapter;
  // The address-bar seam a filter submit syncs through, shared with the url verb.
  history: HistoryAdapter;
  // Records a new URL for the page a filter form is on, and answers false when the
  // address bar shows another page and must stay.
  rewrite: (el: Element, href: string) => boolean;
  // The dev channel that warns on a hand-written value outside its closed set, read
  // through a call so it arrives without rebuilding the listeners and timers.
  diagnostics: () => Diagnostics | undefined;
  // The runtime event channel the submit start and end go out on.
  fire: Fire;
}

/** The triggers handle, installed once and scanned per apply. */
export interface Triggers {
  // Bind the delegated listeners once, the lifecycle of the layer stack.
  install(doc: Document): () => void;
  // Arm the sentinels and start the polls of a freshly inserted subtree, and look again
  // for the zones a refresh waits for.
  scan(root: ParentNode): void;
  /** Mark comma-joined zone names stale, the calls inside within ms sharing one GET. */
  refresh(names: string, within?: number): void;
  /** Look again at the zones a refresh still owes, one that shows an older answer too. */
  look(zone?: Element): void;
  submission(form: HTMLFormElement, submitter?: HTMLElement | null): Submission;
  /** Carry the marks of a form through one send, the submit events around it. */
  pending(
    form: HTMLFormElement,
    submitter: HTMLElement | null,
    send: () => Promise<Outcome>,
  ): Promise<Outcome>;
  /** Send once an element is in view, and again after a pause while nothing answers. */
  watch: Watch;
  sweep(): void;
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

export type Sent = void | Promise<Judged>;

export type Watch = (el: Element, send: () => Sent) => void;

/** The transport a form's requests ride, `any` letting them over the open socket. */
export function transportOf(form: Element): WireTransport {
  return form.getAttribute(ATTR_TRANSPORT) === "any" ? "any" : "http";
}

/** Build the trigger handlers over the given seams. */
export function createTriggers(deps: TriggerDeps): Triggers {
  const doc = deps.document ?? document;
  const clock = deps.clock ?? defaultClock();
  const observer = deps.observer ?? defaultObserver();
  const confirm = deps.confirm ?? defaultConfirm();
  const visibility = deps.visibility ?? defaultVisibility();
  const { diagnostics, pageUrl } = deps;
  // The form of each send in flight, once per send, so the last one ends its marks.
  const sending: HTMLFormElement[] = [];
  // The address each sentinel is armed for, so a re-inserted one fires no second GET.
  const activated = new WeakMap<Element, string | null>();
  // Live observer teardowns by element. A reveal drops its own entry once its request
  // settles, so an infinite scroll does not pile them up for the life of the page.
  const observed = new Map<Element, () => void>();
  let detach: (() => void) | null = null;
  // The forms once their chunk has loaded, and the document the triggers listen on.
  let forms: Forms | undefined;
  let listened: Document | undefined;
  let detachForms: (() => void) | undefined;

  function adopt(factory: FormsFactory): void {
    forms ??= factory({ ...deps, document: doc, clock });
    if (listened && !detachForms) detachForms = forms.install(listened);
  }

  const landed = deps.forms?.get();
  if (landed) adopt(landed);

  // The address a link of a list names, read against the page the link is on, as a layer
  // over it holds the address bar, unless the document names a base of its own.
  function linkOf(el: Element): PageUrl | undefined {
    const href = el.getAttribute("href");
    if (!href) return undefined;
    const base = doc.querySelector("base[href]")
      ? doc.baseURI
      : resolveUrl(pageUrl(el), doc);
    return absolute(asUrl(href, base));
  }

  // A pagination link or sentinel GETs the next page with a merge intent.
  function paginate(el: Element, zone: string, turn?: "zone"): Sent {
    // Resolved as the link is read, since a pager may push before a retry sends it.
    const url = linkOf(el);
    if (!url) return;
    const merge = String(el.getAttribute(ATTR_MERGE));
    const request = { url, zone, from: el, headers: { [HEADER_MERGE]: merge }, turn };
    // The rows go to the list that still asks for them, by this link or its successor.
    const page = pageOf(el);
    const links = `[${ATTR_MERGE}]${holding(ATTR_TARGET, zone)}`;
    const still = (): boolean =>
      matching(page, links).some(
        (link) => pageOf(link) === page && linkOf(link) === url,
      );
    return deps.page(el, request, { still });
  }

  // Bound in the bubble phase, so a submit the form's own handlers cancelled stays so.
  function onSubmit(event: Event): void {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    if (!form.hasAttribute(ATTR_ACTION) || event.defaultPrevented) return;
    const submitter = (event as SubmitEvent).submitter;
    // A submitter asking for another method or browsing context posts natively.
    const method = submitter?.getAttribute("formmethod") ?? "post";
    if (method.toLowerCase() !== "post") return;
    if (!inPlace(asked(form, submitter, "target"))) {
      // The form stays on the screen, so its next press is an action of its own. The
      // browser reads the fields in this task, as the submit ends.
      const field = form.querySelector<HTMLInputElement>(`input[name=${NUMBER_FIELD}]`);
      if (field) {
        field.disabled = true;
        clock.setTimeout(() => (field.disabled = false), 0);
      }
      return;
    }
    // Intercept as a partial mutation under the lock of the form instance. Without the
    // runtime the form posts natively, so this is the enhancement, never the only path.
    const submitted = submission(form, submitter);
    // An unparsable action is left to the browser, which sends nothing.
    const url = linkUrl(submitted.url, doc);
    if (!url) return;
    event.preventDefault();
    const request = { ...submitted, url };
    if (!deps.locked(request))
      void pending(form, submitter ?? null, () => deps.fetch(request));
  }

  // The form and its pressed button carry the pending marks until the request settles,
  // whatever its outcome, an abort and a network failure included. The form keeps its
  // marks until its last send settles, and its aria-busy while a request holds it. The
  // form takes no busy mark, as a stream passes over the boundaries in a busy element.
  async function pending(
    form: HTMLFormElement,
    submitter: HTMLElement | null,
    send: () => Promise<Outcome>,
  ): Promise<Outcome> {
    const detail = { form, submitter };
    sending.push(form);
    submitter?.setAttribute(ATTR_PENDING, "");
    form.setAttribute(ATTR_PENDING, "");
    form.setAttribute("aria-busy", "true");
    deps.fire("partial:submit-start", detail);
    let outcome = none("error");
    try {
      return (outcome = await send());
    } finally {
      sending.splice(sending.indexOf(form), 1);
      submitter?.removeAttribute(ATTR_PENDING);
      if (!sending.includes(form)) {
        form.removeAttribute(ATTR_PENDING);
        if (!isBusy(form)) form.removeAttribute("aria-busy");
      }
      const fault = faultOf(outcome);
      if (fault !== undefined && fault !== form.getAttribute(ATTR_ERROR)) {
        // The root of a boundary goes back to the state a reload looks for.
        const rest = form.hasAttribute(ATTR_BOUNDARY) ? "ready" : null;
        put(form, fault ? "error" : rest, fault);
      }
      deps.fire("partial:submit-end", { ...outcome, ...detail });
    }
  }

  function submission(
    form: HTMLFormElement,
    submitter?: HTMLElement | null,
  ): Submission {
    // A submit cancels its own validation, the debounce armed on blur as much as the
    // request already sent, so no late answer morphs the form over this response.
    forms?.cancel(form);
    const raw = asked(form, submitter, "action");
    // An unparsable action stays as it is spelled, which its sender refuses.
    const url = actionUrl(raw, doc) ?? raw;
    const key = form.getAttribute(ATTR_KEY);
    // The pressed button goes with the fields, as on a native submit.
    const body = new FormData(form, submitter);
    return {
      url,
      method: "POST",
      // Without an action uid the lock is the page posted to, keyed as every page is.
      uid: form.getAttribute(ATTR_ACTION) ?? pageKey(url, doc),
      from: form,
      // The declared zone travels as the morph target, without one the server uses uid.
      zone: targetZone(form),
      // The form's own key, so the response morphs this instance.
      key,
      body,
      // Not the element, as a morph may replace it or hand it to a form of another page.
      form: [url, key, body.get(ORIGIN_FIELD) as string].join(),
      transport: transportOf(form),
    };
  }

  // Bound in the capture phase, so a cancelled confirm stops every later handler.
  function onConfirm(event: Event): void {
    const el = event.target;
    if (!(el instanceof Element)) return;
    const confirmer = el.closest(`[${ATTR_CONFIRM}]`);
    if (!confirmer) return;
    if (!confirm(String(confirmer.getAttribute(ATTR_CONFIRM)))) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }

  // Bound in the bubble phase, so a handler on the link that cancelled the click wins.
  function onClick(event: Event): void {
    const el = event.target;
    if (!(el instanceof Element)) return;
    const link = el.closest(`a[${ATTR_MERGE}][${ATTR_TARGET}]`);
    if (!link || !isPlainActivation(event, link)) return;
    const zone = link.getAttribute(ATTR_TARGET);
    if (zone) {
      event.preventDefault();
      void paginate(link, zone, "zone");
    }
  }

  // The pause is the backoff of the wire, and it goes on for as long as the element stays
  // in view. An answer ends it, a refusal included, and the entry in observed lets _reset
  // stop the ones still waiting.
  function watch(el: Element, send: () => Sent): void {
    observed.get(el)?.();
    let seen = false;
    let idle = true;
    let done = false as boolean;
    let attempts = 0;
    let stop = (): void => undefined;
    const finish = (): void => {
      // A newer watch of the element may already stand in its place.
      if (done) return;
      done = true;
      stop();
      observed.delete(el);
    };
    const fire = (): void => {
      if (!el.isConnected) return finish();
      if (done || !seen || !idle) return;
      idle = false;
      const sent = send();
      if (sent) void sent.then(verdictOf, () => "silence" as const).then(settle);
      else finish();
    };
    const settle = async (verdict: Verdict): Promise<void> => {
      if (verdict !== "silence" || !el.isConnected) return finish();
      await deps.calm((attempts += 1));
      idle = true;
      fire();
    };
    stop = observer.observe(
      el,
      (visible) => {
        seen = visible;
        fire();
      },
      el.getAttribute(ATTR_MARGIN) ?? "",
    );
    if (done) stop();
    else observed.set(el, finish);
  }

  // The zone re-GETs, built on first use once their chunk has loaded.
  let zones: Zones | undefined;
  // Bumped by _reset, so a chunk landing late starts no poller for a dead instance.
  let epoch = 0;

  function withZones(run: (built: Zones) => void): void {
    const started = epoch;
    deps.zones.whenLoaded((factory) => {
      TEST: if (started !== epoch) return;
      zones ??= factory({
        clock,
        visibility,
        document: doc,
        pageOf,
        fetch: (from, zone, errand) => {
          const url = resolveUrl(pageUrl(from), doc);
          if (url) void deps.fetch({ url, zone, from, background: true }, errand);
        },
        order: deps.order,
        backoff: deps.backoff,
        diagnostics,
      });
      run(zones);
    });
  }

  function scan(root: ParentNode): void {
    diagnostics()?.attrs(root);
    // Only marked sentinels arm an observer, plain pagination links stay clicks.
    for (const el of matching(root, `[${ATTR_MERGE}][${ATTR_DEFER}]`)) {
      const zone = el.getAttribute(ATTR_TARGET);
      const href = el.getAttribute("href");
      if (zone === null || activated.get(el) === href) continue;
      activated.set(el, href);
      watch(el, () => paginate(el, zone));
    }
    // A page with no validated form or filter never fetches the forms.
    if (!forms && deps.forms && matching(root, FORMS).length) {
      const started = epoch;
      deps.forms.whenLoaded((factory) => {
        TEST: if (started !== epoch) return;
        adopt(factory);
      });
    }
    // The inserted subtree may hold a zone a refresh waits for.
    zones?.look(root);
    // A subtree with no poll zone fetches no chunk for one.
    const polled = matching(root, `[${ATTR_POLL}]`);
    if (polled.length)
      withZones((built) => {
        for (const el of polled) built.start(el);
      });
  }

  function install(target: Document): () => void {
    detach?.();
    // One controller owns every listener of this install, so no teardown can drift
    // from the capture flag its addEventListener used.
    const controller = new AbortController();
    const signal = controller.signal;
    listened = target;
    detachForms = forms?.install(target);
    signal.addEventListener("abort", () => {
      detachForms?.();
      detachForms = listened = undefined;
    });
    target.addEventListener("submit", onSubmit, { signal });
    target.addEventListener("click", onConfirm, { capture: true, signal });
    target.addEventListener("click", onClick, { signal });
    // The visibility subscription pauses and resumes the poll timers. Its teardown
    // runs on the signal, so a second detach stays a no-op.
    const stopVisibility = visibility.onChange(() => zones?.wake());
    signal.addEventListener("abort", stopVisibility, { once: true });
    detach = () => controller.abort();
    return detach;
  }

  const exposed = {
    install,
    scan,
    refresh(names, within) {
      // Read ahead of the chunk, whose load an answer to a later request may outrun.
      const told = step();
      withZones((built) => built.refresh(names, within, told));
    },
    // Where nobody has refreshed a zone nothing is owed, so no chunk is fetched to look.
    look: (zone) => zones?.look(zone),
    submission,
    pending,
    watch,
    sweep() {
      for (const [el, finish] of observed) if (!el.isConnected) finish();
    },
  } satisfies Omit<Triggers, "_reset"> as Triggers;

  TEST: {
    exposed._reset = () => {
      for (const finish of observed.values()) finish();
      zones?._reset();
      epoch += 1;
      // Also remove the listeners install added, so a reset instance handles no event.
      detach?.();
      detach = null;
    };
  }

  return exposed;
}
