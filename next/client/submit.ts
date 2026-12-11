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
  const pick = (name: string): string | null | undefined =>
    [submitter?.getAttribute(`form${name}`), form.getAttribute(name)].find(Boolean);
  if (
    (pick("method") ?? "get").toLowerCase() !== "get" ||
    !inPlace(pick("target") ?? null) ||
    form.matches(OWNED)
  )
    return undefined;
  const url = asUrl(pick("action") ?? location.href, document.baseURI);
  if (url === undefined) return undefined;
  const query = new URLSearchParams();
  for (const [name, value] of new FormData(form, submitter))
    if (typeof value === "string") query.append(name, value);
  url.search = query.toString();
  return url;
}
