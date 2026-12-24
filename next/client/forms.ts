// Inline validation and filter forms, the forms chunk. A page whose mount finds neither
// a validated form nor a trigger never fetches it, and the forms post as they would
// without it until it loads.

import { defaultClock, defaultHistory } from "./adapters";
import type { HistoryAdapter } from "./apply";
import {
  ATTR_ACTION,
  ATTR_DEBOUNCE,
  ATTR_TRIGGER,
  ATTR_VALIDATE,
  HEADER_VALIDATE,
  absolute,
  actionUrl,
  currentUrl,
  sameOrigin,
} from "./protocol";
import { targetZone, transportOf } from "./triggers";
import type { TriggerRequest } from "./triggers";
import type { Clock } from "./wire";

/** The marks that make a page fetch the forms chunk. */
export const FORMS = `form[${ATTR_VALIDATE}],[${ATTR_TRIGGER}]`;

/** The seams the forms draw on, the ones the triggers hand over. */
export interface FormsDeps {
  fetch: (request: TriggerRequest) => unknown;
  abort: (key: string) => void;
  document?: Document;
  clock?: Clock;
  history?: HistoryAdapter;
  rewrite?: (el: Element, href: string) => boolean;
  // The owning page of an element. Absent, it is the page in the address bar.
  pageUrl?: (el: Element) => string;
}

/** The forms handle, installed with the triggers. */
export interface Forms {
  /** Bind the input, change and blur listeners, returning their teardown. */
  install(doc: Document): () => void;
  /** Drop the pending validation of a form, as its submit supersedes it. */
  cancel(form: HTMLFormElement): void;
}

export type FormsFactory = (deps: FormsDeps) => Forms;

export function createForms(deps: FormsDeps): Forms {
  const doc = deps.document ?? document;
  const clock = deps.clock ?? defaultClock();
  const history = deps.history ?? defaultHistory();
  const rewrite = deps.rewrite ?? ((): boolean => true);
  const pageUrl = deps.pageUrl ?? ((): string => currentUrl(doc));
  // The deferred send of a form. The debounce timer and the request it sends share one
  // controller, so a newer event or a submit cancels whichever of the two is pending.
  const pending = new WeakMap<HTMLFormElement, AbortController>();

  // The abortable queue key of inline validation, shared by sender and canceller.
  function validateQueue(uid: string | null): string {
    return `validate:${uid ?? ""}`;
  }

  // Drop the form's pending send, timer and in-flight request alike.
  function cancel(form: HTMLFormElement): void {
    pending.get(form)?.abort();
    pending.delete(form);
  }

  // Arm the next send of a form past the debounce its trigger names, superseding the
  // one before it. A form that left the page while it waited sends nothing.
  function defer(
    form: HTMLFormElement,
    trigger: Element,
    send: () => void,
    queue?: string,
  ): void {
    cancel(form);
    const controller = new AbortController();
    const { signal } = controller;
    pending.set(form, controller);
    if (queue)
      signal.addEventListener("abort", () => deps.abort(queue), { once: true });
    const raw = trigger.closest(`[${ATTR_DEBOUNCE}]`)?.getAttribute(ATTR_DEBOUNCE);
    const ms = Number.parseInt(raw ?? "", 10);
    const run = (): void => {
      if (form.isConnected) send();
    };
    if (!(ms > 0)) return run();
    const handle = clock.setTimeout(run, ms);
    signal.addEventListener("abort", () => clock.clearTimeout(handle), { once: true });
  }

  // A filter form auto-submits as a zone GET, replaceState syncs the bar, not a visit.
  // URL owns the join, so an action carrying its own query never grows a second one.
  function submitFilter(form: HTMLFormElement, zone: string): void {
    // URLSearchParams takes string pairs, so file fields are walked out.
    const pairs: [string, string][] = [];
    for (const [name, value] of new FormData(form)) {
      if (typeof value === "string") pairs.push([name, value]);
    }
    // An absent or empty action resolves to the page itself, query included, and
    // assigning the search then drops whatever the old query held.
    const action = actionUrl(form.getAttribute("action") ?? "", doc);
    if (action === undefined) return;
    const target = new URL(action);
    target.search = new URLSearchParams(pairs).toString();
    const url = absolute(target);
    // A form that outlived its page, as a persisted one does, filters a page that is
    // no longer on screen, so the address of the one that is stays as it is.
    const shown = sameOrigin(pageUrl(form), doc)?.replace(/[?#].*/s, "");
    if (shown === target.origin + target.pathname && rewrite(form, url))
      history.replace(url);
    // The wire stamps X-Next-Zone from request.zone, triggers pass intent, not headers.
    void deps.fetch({ url, zone, turn: "zone" });
  }

  // Inline validation on blur. The FormData drops file fields so a multipart form
  // does not re-upload on every blur, and the abortable queue collapses a burst.
  function validateField(form: HTMLFormElement, field: string): void {
    const url = actionUrl(form.getAttribute("action") ?? "", doc);
    if (url === undefined) return;
    const uid = form.getAttribute(ATTR_ACTION);
    const zone = targetZone(form);
    const data = new FormData();
    for (const [name, value] of new FormData(form)) {
      if (value instanceof File) continue;
      data.append(name, value);
    }
    void deps.fetch({
      url,
      method: "POST",
      // The validate POST carries a body but mutates nothing. It uses an abortable
      // queue of its own, never the uid lock, so a new blur or submit aborts it.
      queue: validateQueue(uid),
      // The declared zone, so the server can answer a validation with a zone morph.
      ...(zone !== null ? { zone } : {}),
      abortable: true,
      headers: { [HEADER_VALIDATE]: field },
      body: data,
      transport: transportOf(form),
    });
  }

  function onInput(event: Event): void {
    const el = event.target;
    if (!(el instanceof Element)) return;
    const trigger = el.closest(`[${ATTR_TRIGGER}]`);
    if (!(trigger instanceof HTMLElement)) return;
    const want = trigger.getAttribute(ATTR_TRIGGER);
    if (want !== event.type) return;
    const zone = targetZone(trigger);
    if (zone === null) return;
    const form = trigger.closest("form");
    if (!(form instanceof HTMLFormElement)) return;
    defer(form, trigger, () => submitFilter(form, zone));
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
    defer(
      form,
      form,
      () => validateField(form, name),
      validateQueue(form.getAttribute(ATTR_ACTION)),
    );
  }

  return {
    install(target) {
      // One controller owns every listener of this install, so no teardown can drift
      // from the capture flag its addEventListener used.
      const controller = new AbortController();
      const signal = controller.signal;
      target.addEventListener("input", onInput, { signal });
      target.addEventListener("change", onInput, { signal });
      // Capture for blur, which does not bubble.
      target.addEventListener("blur", onBlur, { capture: true, signal });
      return () => controller.abort();
    },
    cancel,
  };
}
