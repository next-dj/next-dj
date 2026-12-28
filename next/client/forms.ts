// Inline validation and filter forms, the forms chunk. A page whose mount finds none of
// their marks never fetches it, and until it loads the browser submits the forms itself.

import type { HistoryAdapter } from "./apply";
import { inPlace } from "./events";
import {
  ATTR_ACTION,
  ATTR_DEBOUNCE,
  ATTR_KEY,
  ATTR_TARGET,
  ATTR_TRIGGER,
  ATTR_VALIDATE,
  HEADER_VALIDATE,
  LAYER,
  absolute,
  actionUrl,
} from "./protocol";
import {
  actionOf,
  getUrl,
  samePage,
  submitZones,
  targetZone,
  withFields,
} from "./submit";
import { transportOf } from "./triggers";
import type { TriggerRequest } from "./triggers";
import type { Clock } from "./wire";

/**
 * The marks that make a page fetch the forms chunk.
 *
 * A target counts on whatever a filter reads it from, its form, a field or an ancestor.
 * A pagination link and the form of an action name theirs for the core.
 */
export const FORMS = `form[${ATTR_VALIDATE}],[${ATTR_TARGET}]:not(a,[${ATTR_ACTION}])`;

/** The seams the forms draw on, the ones the triggers hand over. */
export interface FormsDeps {
  fetch: (request: TriggerRequest) => unknown;
  abort: (queue: string | Element) => void;
  document: Document;
  clock: Clock;
  history: HistoryAdapter;
  rewrite: (el: Element, href: string) => boolean;
  pageUrl: (el: Element) => string;
}

/** The forms handle, installed with the triggers. */
export interface Forms {
  /** Bind the listeners of the triggers, submits and blurs, returning their teardown. */
  install(doc: Document): () => void;
  /** Drop the pending validation of a form, as its submit supersedes it. */
  cancel(form: HTMLFormElement): void;
}

export type FormsFactory = (deps: FormsDeps) => Forms;

export function createForms(deps: FormsDeps): Forms {
  const { document: doc, clock, history, rewrite, pageUrl } = deps;
  // The deferred send of a form. The debounce timer and the request it sends share one
  // controller, so a newer event or a submit cancels whichever of the two is pending.
  const pending = new WeakMap<HTMLFormElement, AbortController>();

  // Drop the form's pending send, timer and in-flight request alike.
  function cancel(form: HTMLFormElement): void {
    pending.get(form)?.abort();
    pending.delete(form);
  }

  // Arm the next send of a form past the debounce its trigger names, superseding the
  // one before it. A form that left the page while it waited sends nothing.
  function defer(form: HTMLFormElement, trigger: Element, send: () => void): void {
    cancel(form);
    const controller = new AbortController();
    const { signal } = controller;
    pending.set(form, controller);
    signal.addEventListener("abort", () => deps.abort(form), { once: true });
    const raw = trigger.closest(`[${ATTR_DEBOUNCE}]`)?.getAttribute(ATTR_DEBOUNCE);
    const ms = Number.parseInt(raw ?? "", 10);
    // A layer that closes takes the focus from its form while the form is still in the
    // document, its dialog no longer open.
    const run = (): void => {
      if (form.isConnected && !form.closest(`${LAYER}:not([open])`)) send();
    };
    if (!(ms > 0)) return run();
    const handle = clock.setTimeout(run, ms);
    signal.addEventListener("abort", () => clock.clearTimeout(handle), { once: true });
  }

  // A filter goes out as a zone GET, replaceState syncs the bar, not a visit.
  function filter(form: HTMLFormElement, zone: string, to: URL): void {
    const url = absolute(to);
    // A form that outlived its page, as a persisted one does, filters a page that is
    // no longer on screen, so the address of the one that is stays as it is.
    if (samePage(to, pageUrl(form)) && rewrite(form, url)) history.replace(url);
    // The wire stamps X-Next-Zone from request.zone, triggers pass intent, not headers.
    void deps.fetch({ url, zone, from: form, turn: "zone" });
  }

  // Inline validation on blur. The FormData drops file fields so a multipart form
  // does not re-upload on every blur, and the abortable queue collapses a burst.
  function validateField(form: HTMLFormElement, field: string): void {
    const url = actionUrl(form.getAttribute("action") ?? "", doc);
    if (url === undefined) return;
    const data = new FormData();
    for (const [name, value] of new FormData(form)) {
      if (value instanceof File) continue;
      data.append(name, value);
    }
    void deps.fetch({
      url,
      from: form,
      method: "POST",
      // The validate POST carries a body but mutates nothing. It uses an abortable
      // queue of its own, never the uid lock, so a new blur or submit aborts it.
      queue: form,
      key: form.getAttribute(ATTR_KEY),
      // The declared zone, so the server can answer a validation with a zone morph.
      zone: targetZone(form),
      abortable: true,
      headers: { [HEADER_VALIDATE]: field },
      body: data,
      transport: transportOf(form),
    });
  }

  // A form that posts is an action, never a filter, wherever its trigger stands.
  function onTrigger(event: Event): void {
    const el = event.target;
    if (!(el instanceof Element)) return;
    const trigger = el.closest(`[${ATTR_TRIGGER}]`);
    if (trigger?.getAttribute(ATTR_TRIGGER) !== event.type) return;
    const zone = targetZone(trigger);
    const form = trigger.closest<HTMLFormElement>(
      `form:not([method=post i],[${ATTR_ACTION}])`,
    );
    if (!zone || !form) return;
    defer(form, trigger, () => {
      const url = actionOf(form);
      if (url) filter(form, zone, withFields(url, form));
    });
  }

  // A submit supersedes the send a trigger of its form still waits with, the wire the one
  // already sent for the same zone.
  function onSubmit(event: Event): void {
    const url = getUrl(event, { inPlace, submitZones }, pageUrl, true);
    if (!url) return;
    const form = event.target as HTMLFormElement;
    event.preventDefault();
    cancel(form);
    filter(form, submitZones(form), url);
  }

  // A form that outlives its page would send the waiting trigger over the page its own
  // submit opened. Any other trigger of a visit has no send waiting.
  function onVisit(event: Event): void {
    cancel((event as CustomEvent<{ trigger: HTMLFormElement }>).detail.trigger);
  }

  function onBlur(event: FocusEvent): void {
    const el = event.target;
    if (!(el instanceof HTMLElement)) return;
    const form = el.closest(`form[${ATTR_VALIDATE}]`);
    if (!(form instanceof HTMLFormElement)) return;
    const name = el.getAttribute("name");
    if (name === null || name === "") return;
    // The focus among the boxes of one field, moved by a morph or a key, never leaves it.
    const to = event.relatedTarget;
    if (to instanceof HTMLInputElement && to.form === form && to.name === name) return;
    defer(form, form, () => validateField(form, name));
  }

  return {
    install(target) {
      // One controller owns every listener of this install, so no teardown can drift
      // from the capture flag its addEventListener used.
      const controller = new AbortController();
      const signal = controller.signal;
      for (const type of ["input", "change"])
        target.addEventListener(type, onTrigger, { signal });
      target.addEventListener("submit", onSubmit, { signal });
      target.addEventListener("router:start", onVisit, { signal });
      // Capture for blur, which does not bubble.
      target.addEventListener("blur", onBlur, { capture: true, signal });
      return () => controller.abort();
    },
    cancel,
  };
}
