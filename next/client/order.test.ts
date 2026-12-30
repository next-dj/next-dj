import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Kind, Order, Place, Standing, Ticket, Wanted } from "./order";
import { NEVER } from "./protocol";
import type { Moment } from "./protocol";
import { now, step } from "./state";
import { orderOf, zoneHtml, zoneIn } from "./test-doubles";

let order: Order;
let look: ReturnType<typeof vi.fn<(zone?: Element) => void>>;

beforeEach(() => {
  look = vi.fn<(zone?: Element) => void>();
  order = orderOf(look);
  document.body.innerHTML = zoneHtml("a", "") + zoneHtml("b", "");
});

afterEach(() => {
  order._reset();
  document.body.innerHTML = "";
});

const zone = (name = "a"): Element => zoneIn(name)!;

// A request of a kind for zones, which has left unless it still waits.
function open(kind: Kind, wanted: Partial<Wanted> = {}): Ticket | undefined {
  const pageFor = (): undefined => undefined;
  const ticket = order.open({ kind, zones: ["a"], pageFor, ...wanted });
  if (ticket) ticket.at = step();
  return ticket;
}

const placed = (standing: Omit<Standing, "live">): Place =>
  order.place({ live: () => true, ...standing });

describe("a request beside one in flight for its zone", () => {
  it.each<[newer: Kind, older: Kind, turn: Wanted["turn"], goes: string]>([
    ["quiet", "quiet", undefined, "yields"],
    ["quiet", "rows", undefined, "yields"],
    ["quiet", "ask", undefined, "yields"],
    ["rows", "quiet", undefined, "takes it"],
    ["rows", "rows", undefined, "yields"],
    ["rows", "rows", "zone", "takes it"],
    ["rows", "ask", "zone", "yields"],
    ["ask", "quiet", undefined, "takes it"],
    ["ask", "rows", undefined, "takes it"],
    ["ask", "ask", undefined, "takes it"],
    ["act", "ask", undefined, "goes beside it"],
    ["part", "ask", undefined, "goes beside it"],
    ["check", "ask", undefined, "goes beside it"],
    ["quiet", "act", undefined, "goes beside it"],
  ])("%s past %s of turn %s %s", (newer, older, turn, goes) => {
    const first = open(older)!;
    const second = open(newer, { turn });
    const seen = !second ? "yields" : first.live() ? "goes beside it" : "takes it";
    expect(seen).toBe(goes);
  });

  it("leaves a sentinel its pressed batch", () => {
    const pressed = open("rows", { turn: "zone" })!;
    expect(open("rows")).toBeUndefined();
    expect(pressed.live()).toBe(true);
  });

  it("goes for the zones nothing holds, but a batch for all or none", () => {
    open("ask");
    expect(open("quiet", { zones: ["a", "b"] })!.zones()).toEqual(["b"]);
    open("ask", { zones: ["b"] });
    expect(open("rows", { zones: ["b", "c"], turn: "zone" })).toBeUndefined();
  });

  it("waits for a stream that fills the zone, unless it is told to go past", () => {
    open("ask")!.show();
    expect(open("quiet")).toBeUndefined();
    expect(open("quiet", { past: true })).toBeDefined();
  });

  it("leaves a stream its zone until that shows a newer answer", () => {
    const stream = open("ask")!;
    stream.show();
    placed({ kind: "ask", at: step() }).landed([zone("b")], []);
    expect(stream.live()).toBe(true);
    placed({ kind: "quiet", at: step() }).landed([zone()], []);
    expect(stream.live()).toBe(false);
  });

  it("leaves a stream its zone as an action writes a part or the page is left", () => {
    zone().innerHTML = "<p></p>";
    const stream = open("quiet")!;
    stream.show();
    placed({ kind: "act", at: step() }).landed([zone().firstElementChild!], []);
    order.close([zone()]);
    expect(stream.live()).toBe(true);
  });
});

describe("the fills behind a page", () => {
  it("land whatever became of the page and of the zone around them", () => {
    zone().innerHTML = '<i data-next-boundary="b-1"></i>';
    const stream = open("quiet")!;
    const whole = stream.place(() => true);
    const fills = stream.place(() => true, true);
    placed({ kind: "act", at: step() }).landed([zone()], []);
    order.close([zone()]);
    const boundary = zone().firstElementChild;
    expect([whole.admits(boundary), fills.admits(boundary)]).toEqual([false, true]);
    expect(fills.pair(zone(), zone().cloneNode())).toBe(true);
  });

  it("hold for as long as their reader says", () => {
    const stream = open("quiet")!;
    expect(stream.place(() => false, true).live()).toBe(false);
    expect(stream.place(() => true, true).live()).toBe(true);
  });
});

describe("a queue", () => {
  it("holds one request, the newer one in place of the older", () => {
    const first = open("check", { queue: "q" })!;
    const second = open("check", { queue: "q" })!;
    expect([first.live(), second.live()]).toEqual([false, true]);
    expect(open("quiet", { queue: "q" })).toBeUndefined();
    order.abort("q");
    expect(second.live()).toBe(false);
  });

  it("holds no action, whose reply nothing on it ends", () => {
    const act = open("act", { queue: "q" })!;
    open("ask", { queue: "q", zones: ["b"] });
    order.abort("q");
    expect(act.live()).toBe(true);
    expect(act.signal).toBeUndefined();
  });
});

describe("an answer past a newer one", () => {
  // Whether an answer asked for ahead of the one that landed may still write the zone.
  function admits(landed: Kind, kind: Kind, valid = true): boolean {
    const at = step();
    const place = placed({ kind: landed, at: step() });
    place.read({ form: { uid: "f", valid, errors: {} } });
    place.landed([zone()], []);
    return placed({ kind, at }).admits(zone());
  }

  it.each<[landed: Kind, open: Kind[]]>([
    ["quiet", ["rows", "ask", "part", "act"]],
    ["ask", ["part", "act"]],
    ["part", ["part", "act"]],
    ["act", ["rows", "ask", "part", "act"]],
    ["check", ["quiet", "rows", "ask", "part", "act"]],
  ])("of %s writes the zone as %j", (landed, open) => {
    const kinds: Kind[] = ["quiet", "rows", "ask", "part", "act"];
    expect(kinds.filter((kind) => admits(landed, kind))).toEqual(open);
  });

  it("that shows an invalid form writes it all the same", () => {
    expect(admits("act", "quiet", false)).toBe(true);
  });

  it("writes a zone the element is of now, and what is in no zone", () => {
    const at = step();
    placed({ kind: "ask", at: step() }).landed([zone()], []);
    const late = placed({ kind: "quiet", at });
    expect([late.admits(zone()), late.admits(null)]).toEqual([false, true]);
    zone().setAttribute("data-next-zone", "c");
    expect(late.admits(zone("c"))).toBe(true);
  });
});

describe("a reply of an action past another one", () => {
  // The place of a reply the server began to render at a time.
  function reply(rendered: number | undefined, at: Moment, kind: Kind = "act"): Place {
    const place = placed({ kind, at });
    place.read({ form: null, rendered });
    return place;
  }

  it.each<[string, older: number | undefined, newer: number | undefined, boolean]>([
    ["rendered earlier leaves what that one wrote", 100, 200, false],
    ["rendered later writes over it", 200, 100, true],
    ["rendered in the same millisecond writes over it", 100, 100, true],
    ["of no time writes over it", undefined, 200, true],
    ["writes over one of no time", 100, undefined, true],
  ])("%s", (_name, rendered, other, writes) => {
    zone().innerHTML = "<p><i></i></p>";
    const at = step();
    reply(other, step()).landed([zone().firstElementChild!], []);
    const late = reply(rendered, at);
    const fresh = document.createElement("p");
    expect(late.admits(zone().querySelector("i"))).toBe(writes);
    expect(late.pair(zone().firstElementChild, fresh)).toBe(writes);
    expect(late.admits(zone())).toBe(true);
  });

  it("sent after that one landed is the younger, whatever the clock says", () => {
    reply(900, step()).landed([zone()], []);
    expect(reply(100, step()).admits(zone())).toBe(true);
  });

  it.each<Kind>(["ask", "part", "check"])("reads no time off a %s", (kind) => {
    zone().innerHTML = "<p></p>";
    const part = zone().firstElementChild!;
    const at = step();
    reply(200, step(), kind).landed([part], []);
    expect(reply(100, at).admits(part)).toBe(true);
  });
});

describe("a request that waits to leave", () => {
  it("is younger than every answer but the page in place of its own", () => {
    const waiting = open("quiet")!;
    waiting.at = NEVER;
    placed({ kind: "ask", at: step() }).landed([zone("b")], []);
    placed({ kind: "act", at: step() }).landed([zone()], []);
    expect(waiting.live()).toBe(true);
    placed({ kind: "page", at: now() }).landed([zone()], []);
    expect(waiting.live()).toBe(false);
  });
});

describe("the marks of a zone", () => {
  it("name the moment its answer was asked for and that it landed", () => {
    expect([order.shows(zone()), order.written(zone())]).toEqual([undefined, NEVER]);
    const at = step();
    placed({ kind: "ask", at }).landed([zone()], []);
    expect([order.shows(zone()), order.written(zone()) > at]).toEqual([at, true]);
  });

  it("are paid by a refusal, and by no older one", () => {
    const [older, newer] = [step(), step()];
    order.pay(zone(), newer);
    order.pay(zone(), older);
    expect(order.shows(zone())).toBe(newer);
    expect(order.written(zone())).toBe(NEVER);
  });

  it("go back to the moment of an older action that wrote a part of it", () => {
    zone().innerHTML = "<p></p>";
    const at = step();
    placed({ kind: "ask", at: step() }).landed([zone()], []);
    look.mockClear();
    placed({ kind: "act", at }).landed([], [zone().firstElementChild]);
    expect(order.shows(zone())).toBe(at);
    expect(look.mock.calls).toEqual([[zone()]]);
  });

  it("come with the copies of a snapshot, by the copy each element took", () => {
    const [old, fresh] = [step(), step()];
    const copy = zone("b").cloneNode(true);
    const shows = new Map<Node, Moment>([
      [zone(), old],
      [copy, fresh],
    ]);
    const place = placed({ kind: "page", at: step(), shows });
    expect(place.page).toBe(true);
    expect(place.pair(zone("b"), copy)).toBe(true);
    place.landed([zone(), zone("b")], []);
    expect([order.shows(zone()), order.shows(zone("b"))]).toEqual([old, fresh]);
  });
});

describe("what is on its way for a zone", () => {
  it.each<[Kind, quiet: boolean, ask: boolean]>([
    ["quiet", true, false],
    ["rows", true, false],
    ["ask", true, true],
    ["act", false, false],
  ])("of %s", (kind, quiet, ask) => {
    open(kind);
    expect([order.taken(zone()), order.taken(zone(), "ask")]).toEqual([quiet, ask]);
  });

  it("ends as the zone is closed to it", () => {
    const ticket = open("ask", { zones: ["a", "b"] })!;
    expect([order.close([zone()]), order.close([zone()])]).toEqual([[zone()], []]);
    expect([ticket.live(), ticket.zones()]).toEqual([true, ["b"]]);
    expect(ticket.targets()).toEqual([zone("b")]);
  });

  it("is named for every zone of a batch that ends as one", () => {
    document.body.insertAdjacentHTML("beforeend", zoneHtml("c", ""));
    const ticket = open("rows", { zones: ["a", "b"] })!;
    expect(order.close([zone(), zone("b"), zone("c")])).toEqual([zone(), zone("b")]);
    expect(ticket.live()).toBe(false);
  });
});

describe("a part an action writes", () => {
  const PART = "<p><i></i></p>";
  // The zones a quiet GET of each still goes on for once the action has landed.
  function kept(...told: Parameters<Place["landed"]>): string[] {
    const gets = ["a", "in"].map((name) => open("quiet", { zones: [name] })!);
    placed({ kind: "act", at: step() }).landed(...told);
    return gets.flatMap((get) => get.zones());
  }

  beforeEach(() => {
    zone().innerHTML = PART + zoneHtml("in", PART);
  });

  it.each<[string, () => Parameters<Place["landed"]>, string[]]>([
    ["the list its rows joined", () => [[], [zone("in")]], ["a"]],
    ["the zone a node is in", () => [[zone("in").querySelector("i")!], []], ["a"]],
    ["the outer zone alone", () => [[zone().firstElementChild!], []], ["in"]],
    ["a zone written whole and none around it", () => [[zone("in")], []], ["a"]],
  ])("closes %s to the quiet GETs that left before", (_name, told, gets) => {
    expect(kept(...told())).toEqual(gets);
  });

  it("leaves the zone to the visitor's own GET", () => {
    const ask = open("ask")!;
    placed({ kind: "act", at: step() }).landed([zone().firstElementChild!], []);
    expect(ask.live()).toBe(true);
  });

  it("leaves the zone a refresh has been paid for paid", () => {
    const paid = step();
    order.pay(zone(), paid);
    placed({ kind: "act", at: step() }).landed([zone().firstElementChild!], []);
    expect(order.shows(zone())).toBe(paid);
  });
});

it("leaves an action its zone once another element shows it", () => {
  const act = open("act")!;
  zone().outerHTML = zoneHtml("a", "");
  order.sweep();
  expect(act.place(() => true).admits(zone())).toBe(true);
});

describe("a zone an action wrote whole", () => {
  const written = (name = "a"): void =>
    placed({ kind: "act", at: step() }).landed([zone(name)], []);

  it("stays closed to an older poll past the answer to an older filter", () => {
    const [asked, tick] = [step(), step()];
    written();
    placed({ kind: "ask", at: asked }).landed([zone()], []);
    expect(placed({ kind: "quiet", at: tick }).admits(zone())).toBe(false);
  });

  it("closes a zone inside it to a GET that left while the action ran", () => {
    zone().innerHTML = zoneHtml("in", "");
    const at = step();
    const get = open("quiet", { zones: ["in"] })!;
    placed({ kind: "act", at }).landed([zone()], []);
    expect(get.live()).toBe(false);
  });

  it("closes nothing to a GET its element showed another zone for", () => {
    const get = open("quiet")!;
    zone().setAttribute("data-next-zone", "c");
    document.body.insertAdjacentHTML("beforeend", zoneHtml("a", ""));
    written("c");
    expect(get.live()).toBe(true);
  });
});

describe("a node whose content page code owns", () => {
  it.each([
    ["a kept node", "<div data-next-keep>", "</div>"],
    ["a custom element", "<x-box>", "</x-box>"],
  ])("hands %s no newer moment", (_name, start, end) => {
    zone().innerHTML = start + zoneHtml("in", "") + end;
    const place = placed({ kind: "quiet", at: step() });
    place.pair(zone(), zone().cloneNode(true));
    place.pair(zone().firstElementChild, zone().firstElementChild!.cloneNode(true));
    place.landed([zone()], []);
    expect(order.shows(zone())).toBeDefined();
    expect(order.shows(zone("in"))).toBeUndefined();
  });
});

describe("a request that fills a boundary", () => {
  let from: Element;
  let to: Element;

  beforeEach(() => {
    zone().innerHTML =
      '<i data-next-boundary="b-1"></i><i data-next-boundary="b-2"></i>';
    [from, to] = Array.from(zone().children) as [Element, Element];
  });

  const fill = (): Ticket =>
    open("part", { zones: [], boundaries: [from], queue: "q" })!;

  it("ends as another answer writes the boundary", () => {
    const ticket = fill();
    placed({ kind: "quiet", at: step() }).landed([to], []);
    expect(ticket.live()).toBe(true);
    placed({ kind: "quiet", at: step() }).landed([zone()], []);
    expect(ticket.live()).toBe(false);
  });

  it("is swept with the element it fills", () => {
    const ticket = fill();
    order.sweep();
    expect(ticket.live()).toBe(true);
    from.remove();
    order.sweep();
    expect(ticket.live()).toBe(false);
  });
});
