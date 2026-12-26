// The URL a plain GET form navigates to, what the router follows instead of the submit.

import type { Kernel } from "./kernel";
import {
  ATTR_ACTION,
  ATTR_TARGET,
  ATTR_TRIGGER,
  ATTR_VALIDATE,
  asUrl,
} from "./protocol";

// The marks of a form another part of the runtime submits, an action or a filter.
const OWNED = `[${ATTR_ACTION}],[${ATTR_TARGET}],[${ATTR_TRIGGER}],[${ATTR_VALIDATE}]`;

export function submitUrl(event: Event, inPlace: Kernel["inPlace"]): URL | undefined {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || event.defaultPrevented) return undefined;
  const { submitter } = event as SubmitEvent;
  // An attribute of the button counts even when it is empty, as in the browser, where any
  // method but the two others is a GET and an empty action names the page itself.
  const pick = (name: string): string =>
    submitter?.getAttribute(`form${name}`) ?? form.getAttribute(name) ?? "";
  if (
    /^(post|dialog)$/i.test(pick("method")) ||
    !inPlace(pick("target")) ||
    form.matches(OWNED)
  )
    return undefined;
  const url = asUrl(pick("action") || location.href, document.baseURI);
  if (url === undefined) return undefined;
  const query = new URLSearchParams();
  for (const [name, value] of new FormData(form, submitter))
    if (typeof value === "string") query.append(name, value);
  url.search = query.toString();
  return url;
}
