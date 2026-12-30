import { afterEach, describe, expect, it } from "vitest";
import { createClaims } from "./claims";
import { step } from "./protocol";
import { basePageOnly, zoneHtml } from "./test-doubles";

// The dialog of a layer as the stack marks it.
function layer(serial: number): HTMLElement {
  const dialog = document.createElement("dialog");
  dialog.setAttribute("data-next-dialog", `layer:${serial}`);
  dialog.innerHTML = zoneHtml("photo", "");
  document.body.append(dialog);
  return dialog;
}

describe("what the zones of a page show", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("goes with the layer that held them, whatever mark the next one takes", () => {
    const claims = createClaims({
      layers: () => basePageOnly(),
      look: () => undefined,
    });
    document.body.innerHTML = zoneHtml("photo", "");
    const closed = layer(1);
    const zone = closed.firstElementChild!;
    const at = step();
    claims.landed({ kind: "page", at })([zone], []);
    expect(claims.shows(zone)).toBe(at);
    closed.remove();
    expect(claims.shows(layer(1).firstElementChild!)).toBe(0);
    expect(claims.shows(document.body.firstElementChild!)).toBe(0);
  });
});
