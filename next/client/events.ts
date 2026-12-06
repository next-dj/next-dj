// DOM event predicates shared by the link and form triggers and the layer openers.

/**
 * Whether a click on a link is the plain activation the runtime may take over.
 *
 * A modifier, a middle click, a handler that cancelled it, a foreign target and a
 * download all ask the browser for its own behaviour, so the link stays a link.
 */
export function isPlainActivation(event: Event, link: Element): boolean {
  if (event.defaultPrevented) return false;
  if (
    event instanceof MouseEvent &&
    (event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey)
  )
    return false;
  return inPlace(link.getAttribute("target")) && !link.hasAttribute("download");
}

/** Whether a browsing-context name keeps the navigation in the current page. */
export function inPlace(target: string | null): boolean {
  const name = target?.toLowerCase() ?? "";
  return name === "" || name === "_self";
}

/** Let an element take focus, a tabindex it lacked removed again once it loses focus. */
export function focusable(el: HTMLElement): HTMLElement {
  if (!el.hasAttribute("tabindex")) {
    el.tabIndex = -1;
    el.addEventListener("blur", () => el.removeAttribute("tabindex"), { once: true });
  }
  return el;
}

// The Tab stops, skipping a negative tabindex and an SVG href, which take no Tab.
export const FOCUSABLE =
  ':is(a,area)[href],[tabindex]:not([tabindex^="-"]),:is(button,select,textarea,input:not([type=hidden])):enabled';

/** Focus an element from script, without a ring unless a keyboard user can Tab to it. */
export function focusQuietly(el: HTMLElement, preventScroll = false): void {
  // A Tab stop keeps the browser's own :focus-visible guess, so its ring is never lost.
  el.focus(
    el.matches(FOCUSABLE) ? { preventScroll } : { focusVisible: false, preventScroll },
  );
}
