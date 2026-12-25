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
import {
  ATTR_ACTION,
  ATTR_CONFIRM,
  ATTR_DEFER,
  ATTR_DIALOG,
  ATTR_KEY,
  ATTR_MARGIN,
  ATTR_MERGE,
  ATTR_PENDING,
  ATTR_POLL,
  ATTR_TARGET,
  ATTR_TRANSPORT,
  HEADER_IDEMPOTENCY,
  HEADER_MERGE,
  HEADER_ORIGIN,
  fire,
  isBusy,
  matching,
  newId,
  actionUrl,
  linkUrl,
  pageKey,
  resolveUrl,
} from "./protocol";
import type { Diagnostics, PageUrl, WireTransport } from "./protocol";
import type { VisibilityAdapter } from "./sse";
import type { Clock } from "./wire";
import type { Zones, ZonesFactory } from "./zones";

const ARMED = 0;
const IDLE = 1;
const SENT = 2;
const LEFT = 3;
const OWED = 4;
const DONE = 5;

/** The geometry seam over IntersectionObserver, which jsdom does not model. */
export interface IntersectionAdapter {
  observe(el: Element, onView: (visible: boolean) => void, margin: string): () => void;
}

/** The confirm gate, injectable so tests drive accept and cancel without a dialog. */
export type ConfirmAdapter = (text: string) => boolean;

/** A request the triggers hand to the partial fetch. */
export interface TriggerRequest {
  url: PageUrl;
  method?: string;
  uid?: string;
  zone?: string;
  queue?: string;
  headers?: Record<string, string>;
  body?: BodyInit;
  abortable?: boolean;
  key?: string;
  owner?: string;
  // The dialog of the sending element, null outside every layer.
  layer?: Element | null;
  transport?: WireTransport;
  background?: boolean;
  turn?: "zone" | undefined;
}

/** A form submit, its url resolved as the browser would, as spelled if unparsable. */
export type Submission = Omit<TriggerRequest, "url"> & { url: string };

/** The request of a pagination link, the batch it fetches and the zones it fills. */
export type PageRequest = TriggerRequest & { zone: string };

/** The seams the triggers draw on. */
export interface TriggerDeps {
  // The partial fetch, named by zone and merge intent, never selectors.
  fetch: (request: TriggerRequest) => void | Promise<{ status: string }>;
  // The send of a pagination link, which a pager may own.
  page: (link: Element, request: PageRequest) => Sent;
  // Whether a mutation is locked, so a press on its form in flight marks nothing.
  locked: (request: TriggerRequest) => boolean;
  // Abort the in-flight request on a queue, so a submit cancels its own validation.
  abort: (key: string) => void;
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
  // The host page of the layer an element sits in, undefined outside every layer.
  layerHost: (el: Element) => string | undefined;
  // The confirm gate. Absent, the default calls window.confirm.
  confirm?: ConfirmAdapter;
  // The address-bar seam a filter submit syncs through, shared with the url verb.
  history?: HistoryAdapter;
  // Records a new URL for the page a filter form is on, and answers false when the
  // address bar shows another page and must stay. Absent, the bar is always updated.
  rewrite?: (el: Element, href: string) => boolean;
  // The dev channel that warns on a hand-written value outside its closed set, read
  // through a call so it arrives without rebuilding the listeners and timers.
  diagnostics: () => Diagnostics | undefined;
  // The runtime event channel the submit start and end go out on.
  dispatch: (event: string, detail: Record<string, unknown>) => void;
}

/** The triggers handle, installed once and scanned per apply. */
export interface Triggers {
  // Bind the delegated listeners once, the lifecycle of the layer stack.
  install(doc: Document): () => void;
  // Arm the sentinels and start the polls of a freshly inserted subtree, and look again
  // for the zones a refresh waits for.
  scan(root: ParentNode): void;
  /**
   * Mark comma-joined zone names stale, settled once the GETs they caused are.
   *
   * A failed load of the zones chunk settles it too, and a later landing sends the GETs.
   */
  refresh(names: string): Promise<void>;
  submission(form: HTMLFormElement, submitter?: Element | null): Submission;
  /** Carry the pending marks of a form through one send, the submit events around it. */
  pending<T extends { status: string } | void>(
    form: HTMLFormElement,
    submitter: HTMLElement | null,
    send: () => Promise<T> | T,
  ): Promise<T>;
  sender(el?: Element): Pick<TriggerRequest, "owner" | "layer" | "headers">;
  /** Send once per entry of an element into view, the sentinels' watch. */
  watch: Watch;
  sweep(): void;
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

export type Sent = ReturnType<TriggerDeps["fetch"]>;

export type Watch = (el: Element, send: () => Sent) => void;

/** The transport a form's requests ride, `any` letting them over the open socket. */
export function transportOf(form: Element): WireTransport {
  return form.getAttribute(ATTR_TRANSPORT) === "any" ? "any" : "http";
}

/** The zone an interactive element targets, named on itself or an ancestor. */
export function targetZone(el: Element): string | null {
  return el.closest(`[${ATTR_TARGET}]`)?.getAttribute(ATTR_TARGET) ?? null;
}

/** Build the trigger handlers over the given seams. */
export function createTriggers(deps: TriggerDeps): Triggers {
  const doc = deps.document ?? document;
  const clock = deps.clock ?? defaultClock();
  const observer = deps.observer ?? defaultObserver();
  const confirm = deps.confirm ?? defaultConfirm();
  const visibility = deps.visibility ?? defaultVisibility();
  const { diagnostics, dispatch, layerHost, pageUrl } = deps;
  // The sends in flight per form, whose pending marks stay until the last one settles.
  const submitting = new WeakMap<HTMLFormElement, { count: number }>();
  // Sentinels already armed, so a re-inserted element fires no second GET.
  const activated = new WeakSet<Element>();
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

  // A pagination link or sentinel GETs the next page with a merge intent.
  function paginate(el: Element, zone: string, turn?: "zone"): Sent {
    const href = el.getAttribute("href");
    if (href === null || href === "") return;
    // Resolved as the link is read, since a pager may push before a retry sends it.
    const url = linkUrl(href, doc);
    if (url === undefined) return;
    const merge = String(el.getAttribute(ATTR_MERGE));
    const request = { url, zone, headers: { [HEADER_MERGE]: merge }, turn };
    return deps.page(el, request);
  }

  // Bound in the bubble phase, so a submit the form's own handlers cancelled stays so.
  function onSubmit(event: Event): void {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    if (!form.hasAttribute(ATTR_ACTION) || event.defaultPrevented) return;
    const submitter = (event as SubmitEvent).submitter;
    // A submitter asking for another method or browsing context posts natively.
    const method = submitter?.getAttribute("formmethod")?.toLowerCase() ?? "";
    if (method !== "" && method !== "post") return;
    if (!inPlace(submitter?.getAttribute("formtarget") ?? form.getAttribute("target")))
      return;
    // Intercept as a partial mutation under the lock of the form instance. Without the
    // runtime the form posts natively, so this is the enhancement, never the only path.
    const submitted = submission(form, submitter);
    // An unparsable action is left to the browser, which sends nothing.
    const url = linkUrl(submitted.url, doc);
    if (url === undefined) return;
    event.preventDefault();
    const request = { ...submitted, url };
    if (!deps.locked(request))
      void pending<{ status: string } | void>(form, submitter ?? null, () =>
        deps.fetch(request),
      );
  }

  // The form and its pressed button carry the pending marks until the request settles,
  // whatever its outcome, an abort and a network failure included. The form keeps its
  // marks until its last send settles, and its aria-busy while a request holds it.
  async function pending<T extends { status: string } | void>(
    form: HTMLFormElement,
    submitter: HTMLElement | null,
    send: () => Promise<T> | T,
  ): Promise<T> {
    const detail = { form, submitter };
    const sends = submitting.get(form) ?? { count: 0 };
    submitting.set(form, sends);
    sends.count += 1;
    for (const el of [form, submitter]) el?.setAttribute(ATTR_PENDING, "");
    form.setAttribute("aria-busy", "true");
    fire(doc, dispatch, "partial:submit-start", detail);
    let status = "error";
    try {
      const outcome = await send();
      if (outcome) status = outcome.status;
      return outcome;
    } finally {
      submitter?.removeAttribute(ATTR_PENDING);
      if ((sends.count -= 1) === 0) {
        submitting.delete(form);
        form.removeAttribute(ATTR_PENDING);
        if (!isBusy(form)) form.removeAttribute("aria-busy");
      }
      fire(doc, dispatch, "partial:submit-end", { ...detail, status });
    }
  }

  function submission(form: HTMLFormElement, submitter?: Element | null): Submission {
    // A submit cancels its own validation, the debounce armed on blur as much as the
    // request already sent, so no late answer morphs the form over this response.
    forms?.cancel(form);
    // The pressed button's formaction overrides the form's, as on a native submit.
    const raw =
      submitter?.getAttribute("formaction") ?? form.getAttribute("action") ?? "";
    // An unparsable action stays as it is spelled, which its sender refuses.
    const url = actionUrl(raw, doc) ?? raw;
    const body = new FormData(form);
    // A native submit carries the pressed button, so replay its name onto the body.
    const name = submitter?.getAttribute("name") ?? "";
    if (name !== "") body.append(name, submitter?.getAttribute("value") ?? "");
    // The declared zone travels as the morph target, without one the server uses uid.
    const zone = targetZone(form);
    // The form's own key, so the response morphs this instance.
    const key = form.getAttribute(ATTR_KEY);
    return {
      url,
      method: "POST",
      // Without an action uid the lock is the page posted to, keyed as every page is.
      uid: form.getAttribute(ATTR_ACTION) ?? pageKey(url, doc),
      ...sender(form),
      ...(zone !== null ? { zone } : {}),
      ...(key !== null ? { key } : {}),
      body,
      transport: transportOf(form),
    };
  }

  // A mutation fired from inside a layer names the host page, so the server returns
  // the user there and not to the step page in the modal. Its key is its own, so the
  // server runs the action once however often the transport resends it. Its dialog is
  // read now, so a layer.close in the reply shuts the layer it came from.
  function sender(el?: Element): Pick<TriggerRequest, "owner" | "layer" | "headers"> {
    const origin = el && layerHost(el);
    return {
      ...(el && { owner: pageUrl(el), layer: el.closest(`[${ATTR_DIALOG}]`) }),
      headers: {
        [HEADER_IDEMPOTENCY]: newId(),
        ...(origin !== undefined && { [HEADER_ORIGIN]: origin }),
      },
    };
  }

  // Bound in the capture phase, so a cancelled confirm stops every later handler.
  function onConfirm(event: Event): void {
    const el = event.target;
    if (!(el instanceof Element)) return;
    const confirmer = el.closest(`[${ATTR_CONFIRM}]`);
    if (confirmer === null) return;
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
    if (link === null || !isPlainActivation(event, link)) return;
    const zone = link.getAttribute(ATTR_TARGET);
    if (zone !== null && zone !== "") {
      event.preventDefault();
      void paginate(link, zone, "zone");
    }
  }

  // One request per entry into view, tracked so _reset can stop the ones still waiting.
  function watch(el: Element, send: () => Sent): void {
    observed.get(el)?.();
    let state = ARMED;
    let stop = (): void => undefined;
    const finish = (): void => {
      state = DONE;
      stop();
      observed.delete(el);
    };
    const fire = (): void => {
      state = SENT;
      const sent = send();
      if (sent instanceof Promise)
        void sent.then(
          ({ status }) => settle(status === "error"),
          () => settle(true),
        );
      else settle(false);
    };
    const settle = (failed: boolean): void => {
      if (state === DONE) return;
      if (!failed || !el.isConnected) finish();
      else if (state === OWED) fire();
      else state = state === LEFT ? ARMED : IDLE;
    };
    stop = observer.observe(
      el,
      (visible) => {
        if (!el.isConnected) finish();
        else if (!visible) state = state < SENT ? ARMED : LEFT;
        else if (state === ARMED) fire();
        else if (state === LEFT) state = OWED;
      },
      el.getAttribute(ATTR_MARGIN) ?? "",
    );
    if (state === DONE) stop();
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
        pageUrl,
        fetch: (page, zone, background) => {
          const url = resolveUrl(page, doc);
          return url && deps.fetch({ url, zone, background });
        },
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
      if (zone === null || activated.has(el)) continue;
      activated.add(el);
      watch(el, () => paginate(el, zone));
    }
    // A page with no validated form or trigger never fetches the forms.
    if (!forms && deps.forms && matching(root, FORMS).length > 0) {
      const started = epoch;
      deps.forms.whenLoaded((factory) => {
        TEST: if (started !== epoch) return;
        adopt(factory);
      });
    }
    // The inserted subtree may hold a zone a refresh waits for.
    void zones?.refresh();
    // A subtree with no poll zone fetches no chunk for one.
    const polled = matching(root, `[${ATTR_POLL}]`);
    if (polled.length > 0)
      withZones((built) => {
        for (const el of polled) built.start(el);
      });
  }

  function install(target: Document): () => void {
    if (detach !== null) detach();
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
    refresh: (names) =>
      new Promise((resolve) => {
        withZones((built) => resolve(built.refresh(names)));
        void deps.zones.load().then((factory) => factory ?? resolve());
      }),
    submission,
    pending,
    sender,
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
