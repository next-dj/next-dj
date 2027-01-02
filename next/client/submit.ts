// What a submit asks for, read as the browser reads it. The router and the forms learn
// from getUrl alone which GET is whose, so neither ever takes what the other does.

import type { Kernel } from "./kernel";
import type { Pages } from "./pages";
import { ATTR_ACTION, ATTR_TARGET } from "./protocol";

/** The zone an interactive element targets, named on itself or an ancestor. */
export function targetZone(el: Element): string | undefined {
  return el.closest(`[${ATTR_TARGET}]`)?.getAttribute(ATTR_TARGET) ?? undefined;
}

/**
 * The zones a submit fills, those its form names or else all that are named inside it.
 *
 * A submit sends every field, so each zone one of them names shows its answer. A link
 * inside the form names the zones of its own request.
 */
export function submitZones(form: Element): string {
  const zone = targetZone(form);
  if (zone) return zone;
  return Array.from(form.querySelectorAll(`[${ATTR_TARGET}]:not(a)`), targetZone)
    .filter(Boolean)
    .join();
}

/** What a submit asks for under a name, an attribute of its button first, even empty. */
export const asked = (
  form: Element,
  submitter: Element | null | undefined,
  name: "action" | "method" | "target",
): string => submitter?.getAttribute(`form${name}`) ?? form.getAttribute(name) ?? "";

/** The action of a submit, an empty one naming the page of its form. */
export function actionOf(
  pages: Pick<Pages, "link">,
  form: Element,
  submitter?: Element | null,
): URL | undefined {
  const href = pages.link(form, asked(form, submitter, "action"));
  return href && new URL(href);
}

/** Whether a URL leads to the page at a path of this origin, whatever their queries. */
export const samePage = (url: URL, path: string): boolean =>
  url.origin === location.origin && url.pathname === path.split("?")[0];

/** Put the fields a GET sends in place of the query of its URL, the files left out. */
export function withFields(
  url: URL,
  form: HTMLFormElement,
  submitter?: HTMLElement | null,
): URL {
  url.search = "";
  for (const [name, value] of new FormData(form, submitter))
    if (typeof value === "string") url.searchParams.append(name, value);
  return url;
}

/**
 * The URL of a GET submit that stays in the page, undefined for one of another owner.
 *
 * With `zoned` it is one that fills zones of its own page, without it any other.
 */
export function getUrl(
  event: Event,
  kernel: Pick<Kernel, "inPlace" | "submitZones"> & {
    pages: Pick<Pages, "link" | "pathFor">;
  },
  zoned: boolean,
): URL | undefined {
  const form = event.target;
  // The form of an action posts, so a button of it that asks for a GET asks the browser.
  if (
    !(form instanceof HTMLFormElement) ||
    form.hasAttribute(ATTR_ACTION) ||
    event.defaultPrevented
  )
    return undefined;
  const { submitter } = event as SubmitEvent;
  const url = actionOf(kernel.pages, form, submitter);
  // Any method but the two others is a GET, as in the browser.
  if (
    !url ||
    /^(post|dialog)$/i.test(asked(form, submitter, "method")) ||
    !kernel.inPlace(asked(form, submitter, "target")) ||
    zoned !== !!(samePage(url, kernel.pages.pathFor(form)) && kernel.submitZones(form))
  )
    return undefined;
  return withFields(url, form, submitter);
}
