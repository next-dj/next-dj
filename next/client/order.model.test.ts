import { afterEach, expect, it, vi } from "vitest";
import { createDefer } from "./defer";
import { createReader } from "./reader";
import { createReload } from "./reload";
import { createRouter } from "./router";
import type { Router } from "./router";
import { HELLO, HTML, fill, flush, livePage, sse, unloaded } from "./test-doubles";
import type { HeldRequest, LivePage } from "./test-doubles";
import { diceOf, playSeeds } from "./testing/random";
import type { Dice, Played } from "./testing/random";
import { LAST, NAMES, Site, WAIT, marksOf } from "./testing/site";
import type { Render, Shown } from "./testing/site";
import { createZones } from "./zones";
import type { ZonesFactory } from "./zones";

type Event =
  | "message"
  | "act"
  | "filter"
  | "find"
  | "tick"
  | "more"
  | "visit"
  | "pop"
  | "press"
  | "push"
  | "layer"
  | "hide"
  | "chunk"
  | "render"
  | "land"
  | "fill"
  | "wait";

// How often each event comes, a mix of everything and four that crowd one place.
const PROFILES: Record<string, Partial<Record<Event, number>>> = {
  even: {
    message: 15,
    act: 10,
    filter: 9,
    find: 3,
    tick: 6,
    more: 8,
    visit: 5,
    pop: 6,
    press: 4,
    push: 3,
    layer: 3,
    hide: 3,
    chunk: 2,
    render: 8,
    land: 15,
    fill: 4,
    wait: 3,
  },
  moves: {
    message: 6,
    press: 16,
    visit: 12,
    pop: 20,
    land: 26,
    fill: 6,
    render: 6,
    tick: 4,
  },
  pages: {
    message: 14,
    find: 8,
    filter: 10,
    visit: 14,
    pop: 18,
    land: 26,
    fill: 6,
    render: 6,
    tick: 4,
  },
  list: {
    more: 26,
    tick: 14,
    message: 6,
    filter: 4,
    act: 8,
    layer: 10,
    land: 28,
    render: 8,
  },
  parts: {
    press: 14,
    tick: 18,
    message: 14,
    filter: 6,
    act: 10,
    find: 6,
    land: 28,
    render: 8,
  },
};

const ROUTER = {
  scope: "all",
  snapshots: 10,
  progress_delay: 0.15,
  intercept: "opt_in",
  links: [],
  homes: ["/"],
};
const HOST = {
  grown: () => undefined,
  listen: () => () => undefined,
  state: () => history.state as unknown,
  replace: (state: unknown, href: string) => history.replaceState(state, "", href),
  jump: () => undefined,
};
// The zones a visit may leave as they were, their element going with the visitor.
const CARRIED: readonly string[] = ["cart", "kept"];
const FILTERED = "list,list-more,wall";

// One request of the page, answered as the server rendered it at some moment meanwhile.
interface Sent extends Render {
  held: HeldRequest;
  names: string[];
  write?: (of: Render) => unknown[];
  body?: Record<string, unknown>;
  over?: boolean;
}

// The component of the page itself, which it asks for on its own.
const COMPONENT = "[data-next-boundary][data-next-token]";
// The rows actions added, each by the number of its action. Those in the component go with
// the zone in it as a render of the wall brings the component anew.
const added = (): Set<string> =>
  new Set(
    Array.from(
      document.querySelectorAll(`u:not(${COMPONENT} u)`),
      (row) => row.textContent,
    ),
  );
// The page on screen without the layers over it, where the zones of a visit are.
const onPage = (name: string): Shown | undefined =>
  [...marksOf(name, "body>"), ...marksOf(name, "main ")][0];
// A render the server made for no address, which tells nothing about the one on screen.
const own = ({ kind }: Shown): boolean => kind !== "act" && kind !== "push";

class Sequence {
  readonly log: string[];
  readonly wrong = new Set<string>();
  readonly #dice: Dice;
  readonly #site: Site;
  readonly #mode: "load" | "manual";
  readonly #page: LivePage;
  readonly #router: Router;
  readonly #zones = unloaded<ZonesFactory>("zones");
  readonly #stop = new AbortController();
  readonly #sent = new Map<HeldRequest, Sent>();
  readonly #entries: [state: unknown, href: string][] = [];
  // The number of the last refresh told of each zone, and those the server refused.
  readonly #told = new Map<string, number>();
  readonly #refused = new Set<string>();
  // How many requests had left as each row of an action landed.
  readonly #rows = new Map<string, number>();
  // What the pages that stream have still to send, one step after another.
  readonly #streams: (() => Promise<boolean>)[] = [];
  // What the visitor asked for last, on the page, in the carried zone and in the kept one.
  #wanted: string | undefined;
  #found: string | undefined;
  #kept: string | undefined;
  #pressed = false;
  // Whether the page on its way stands behind a snapshot the visitor sees already.
  #behind = false;
  // Whether Back went between two entries of one address, which loads the page.
  #same = false;
  #messages = 0;
  #visits = 0;
  #ticks = 0;
  #step = 0;
  #date = 1_000_000;

  constructor(seed: number) {
    const dice = (this.#dice = diceOf(seed));
    history.replaceState(null, "", "/a/");
    sessionStorage.clear();
    vi.stubGlobal("scrollTo", vi.fn());
    vi.stubGlobal("scheduler", { yield: () => Promise.resolve() });
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    vi.spyOn(Date, "now").mockImplementation(() => this.#date);
    document.head.innerHTML =
      '<script type="application/json" data-next-layouts>[["L1","D1","S1"]]</script>';
    const late = dice.chance(0.25);
    if (!late) this.#zones.land(createZones);
    const context = { $version: "v1", $stream: true, $router: ROUTER };
    this.#page = livePage({}, { zones: this.#zones, context: () => context });
    createReader(
      this.#page.kernel,
      this.#stop,
      createDefer(this.#page.kernel, this.#stop),
    );
    createReload(this.#page.kernel, this.#stop);
    this.#router = createRouter(this.#page.kernel, HOST, this.#stop);
    this.#mode = dice.pick(["load", "manual"]);
    const component = dice.pick(["", 'data-next-carrier="body"']);
    const list = dice.chance(0.3)
      ? 'data-next-reload="loading" data-next-delay="0"'
      : "";
    this.#site = new Site({ mode: this.#mode, component, list });
    this.log = [`${this.#mode} ${component} ${list} ${late ? "late chunk" : ""}`];
  }

  // The page under every layer, whose address the bar may not show.
  get #here(): URL {
    const { layers } = this.#page.partial;
    return new URL(layers.urlFor(document.body), location.origin);
  }

  get #query(): string {
    return this.#here.searchParams.get("q") ?? "";
  }

  // Whether a layer shows its own address in the bar.
  get #covered(): boolean {
    return location.pathname !== this.#here.pathname;
  }

  async play(): Promise<Played> {
    const dice = this.#dice;
    const first: Render = { kind: "page", serial: 0, path: "/a/", q: "" };
    this.#page.show(
      this.#site.zone("side", first) +
        `<!--nx:s L1 S1--><main>${this.#site.main(first)}</main><!--/nx:s L1 S1-->` +
        '<template data-next-loading="list">SKELETON</template>',
    );
    await flush();
    this.#entries.push([history.state, "/a/"]);
    const profile = dice.pick(Object.keys(PROFILES));
    this.log.push(profile);
    const count = 8 + dice.below(20);
    // A document on its way ends the page, and what the runtime does past it is no matter.
    for (; this.#step < count && !this.#page.loads.length; this.#step += 1) {
      await this.#events[dice.draw(PROFILES[profile]!)]();
      this.#note();
    }
    if (!this.#page.loads.length) {
      await this.#drain();
      this.#check();
    } else if (!this.#same) this.wrong.add(`loads ${this.#page.loads.join()}`);
    this.#stop.abort();
    this.#page.partial._reset();
    // The progress marks of a page left come on a timer of their own.
    if (this.#page.loads.length) await new Promise((done) => setTimeout(done, 200));
    return { wrong: [...this.wrong], log: this.log };
  }

  readonly #events: Record<Event, () => Promise<void> | void> = {
    message: async () => {
      const names = this.#dice.pick([...NAMES, "side,inner"]);
      const tick = (this.#site.tick += 1);
      for (const name of names.split(",")) this.#tell(name, tick);
      this.#messages += 1;
      const within = this.#dice.chance(0.2) ? 2000 : undefined;
      this.log.push(`message ${names} t${tick} ${within ?? ""}`);
      await this.#page.refresh(names, within);
    },
    act: async () => {
      const name = this.#dice.pick(NAMES);
      const url = `/act${this.#step}/`;
      const row = `<u>${this.#step}</u>`;
      const part = [{ op: "append", target: { zone: name }, html: row }];
      const whole = this.#dice.chance(0.5);
      this.log.push(`act ${name} ${whole ? "whole" : "part"}`);
      const sent = await this.#send({ url, method: "POST", uid: url, zone: name });
      const [path, q] = [this.#here.pathname, this.#query];
      const write = (of: Render) => (whole ? this.#site.ops([name], of) : part);
      Object.assign(sent, { kind: "act", path, q, write });
      // Half of the replies are written at once, and only their way back is long.
      if (this.#dice.chance(0.5)) this.#render(sent);
    },
    find: async () => {
      // A filter of a zone the visitor carries along, whose address the bar does not take.
      const [zone, q] = [this.#dice.pick(["cart", "kept"]), `f${this.#step}`];
      this.log.push(`find ${zone} ${q}`);
      const url = `${this.#here.pathname}?q=${q}`;
      (await this.#send({ url, zone, turn: "zone" })).kind = "ask";
      if (zone === "cart") this.#found = q;
      else this.#kept = q;
    },
    filter: async () => {
      if (this.#covered) return;
      const q = `q${this.#step}`;
      const url = `${location.pathname}?q=${q}`;
      history.replaceState(history.state, "", url);
      this.log.push(`filter ${url}`);
      (await this.#send({ url, zone: FILTERED, turn: "zone" })).kind = "ask";
      this.#wanted = q;
    },
    tick: async () => {
      const zone = this.#dice.pick(["wall", "inner", "list", "side,list"]);
      this.log.push(`tick ${zone}`);
      this.#ticks += 1;
      const url = this.#here.pathname + this.#here.search;
      void this.#page.partial.fetch({ url, zone, background: true });
      await flush();
    },
    more: async () => {
      const link = document.querySelector<HTMLElement>("[data-next-zone=list-more] a");
      if (!link) return;
      this.log.push(`more ${link.getAttribute("href")}`);
      const { length } = this.#page.sent;
      link.click();
      await flush();
      for (const held of this.#page.sent.slice(length)) this.#file(held).kind = "rows";
    },
    visit: async () => {
      if (this.#covered) return;
      const href = this.#dice.pick(["/a/", "/b/"]);
      this.#visits += 1;
      this.log.push(`visit ${href}`);
      this.#behind = false;
      void this.#router.visit(href);
      await flush();
    },
    pop: async () => {
      const [state, href] = this.#dice.pick(this.#entries);
      // Back over a layer is the browser's to close, which this page of doubles does not
      // model.
      if (this.#page.partial.layers.size()) return;
      if (href === location.pathname + location.search) return;
      if (this.#dice.chance(0.4)) this.#date += 60_000;
      this.#visits += 1;
      this.log.push(`pop ${href}`);
      const left = document.querySelector("main [data-next-zone=wall]>.mark");
      left?.setAttribute("data-left", "");
      this.#same ||= href.split("?")[0] === location.pathname;
      history.replaceState(state, "", href);
      window.dispatchEvent(new PopStateEvent("popstate", { state }));
      await flush();
      await this.#page.clock.advance(1);
      const here = document.querySelector("main [data-next-zone=wall]>.mark");
      this.#behind =
        here?.hasAttribute("data-left") === false &&
        onPage("wall")!.path === location.pathname;
      this.#moved();
      if (this.#behind) this.#wanted = this.#query || undefined;
    },
    press: async () => {
      const button = document.querySelector<HTMLElement>("[data-next-fetch]");
      if (!button || this.#mode === "load") return;
      this.log.push("press");
      this.#pressed = true;
      button.click();
      await flush();
    },
    push: async () => {
      const name = this.#dice.pick(["side", "inner", "cart", "wall"]);
      const op = this.#dice.pick(["morph", "replace"]);
      this.#site.tick += 1;
      this.log.push(`push ${op} ${name} t${this.#site.tick}`);
      this.#push(this.#site.op(name, this.#pushed(), op));
      await flush();
    },
    layer: async () => {
      const { layers } = this.#page.partial;
      if (layers.size()) {
        this.log.push("close layer");
        layers.close({ dismiss: true });
      } else {
        // The page answers its layout zone by name, which a layer over it would take.
        if (this.#waiting().some(({ kind }) => kind === "page")) return;
        const zone = this.#dice.pick(["side", "note", "body"]);
        if (zone === "body") {
          this.log.push("layer at /item/");
          void layers.open(null, "/item/", zone);
          await flush();
          this.#file(this.#page.last()).kind = "ask";
          return;
        }
        this.#site.tick += 1;
        this.log.push(`layer ${zone} t${this.#site.tick}`);
        this.#push({ op: "layer.open", zone }, this.#site.op(zone, this.#pushed()));
      }
      await flush();
    },
    hide: async () => {
      const hidden = this.#dice.chance(0.5);
      this.log.push(hidden ? "hide" : "show");
      this.#page.visibility.setHidden(hidden);
      await flush();
    },
    chunk: async () => {
      this.log.push("chunk lands");
      this.#zones.land(createZones);
      await flush();
    },
    render: () => {
      const sent = this.#dice.take(this.#waiting().filter(({ body }) => !body));
      if (sent) this.#render(sent);
    },
    land: async () => {
      const sent = this.#dice.take(this.#waiting());
      if (sent) await this.#deliver(sent, true);
    },
    fill: async () => {
      const stream = this.#dice.take(this.#streams);
      if (stream && (await stream())) this.#streams.push(stream);
    },
    wait: () => this.#page.clock.advance(this.#dice.pick([1, 700, 3000])),
  };

  // A render of the wall brings the zone inside it and its component anew.
  #tell(name: string, tick: number): void {
    const names = name === "wall" ? [name, "inner", "deep"] : [name];
    for (const one of names) this.#told.set(one, tick);
  }

  async #send(
    request: Parameters<LivePage["partial"]["fetch"]>[0] & { url: string },
  ): Promise<Sent> {
    void this.#page.partial.fetch(request);
    await flush();
    return this.#file(this.#page.last());
  }

  // What a request asks for, by the page that sent it, a GET nobody waits for unless the
  // event that sent it says more.
  #file(held: HeldRequest): Sent {
    const known = this.#sent.get(held);
    if (known) return known;
    const [, address = "", names = ""] = held.get.split(" ");
    const { pathname: path, searchParams } = new URL(address, location.origin);
    const part = /^c\d/.test(names);
    const page = held.headers.has("X-Next-Navigate");
    const sent: Sent = {
      held,
      kind: part ? "part" : page ? "page" : "quiet",
      serial: this.#sent.size + 1,
      path,
      q: searchParams.get("q") ?? "",
      names: names.split(",").filter(Boolean),
    };
    this.#sent.set(held, sent);
    this.log.push(`  sent ${sent.serial} ${held.get}`);
    return sent;
  }

  #waiting(): Sent[] {
    return this.#page.sent
      .map((held) => this.#file(held))
      .filter(({ held, over }) => !over && !held.signal.aborted);
  }

  #pushed(): Render {
    return { kind: "push", serial: 0, path: this.#here.pathname, q: this.#query };
  }

  #push(...ops: unknown[]): void {
    this.#page.partial.apply({ version: "", ops });
  }

  #render(sent: Sent): void {
    if (sent.body) return;
    this.#site.tick += 1;
    this.log.push(`render ${sent.serial} t${this.#site.tick}`);
    const boundary = sent.names[0];
    const inner = { op: "inner", target: { boundary }, s: "ready" };
    if (sent.write) sent.body = { ops: sent.write(sent), rendered: this.#site.tick };
    else if (sent.kind === "page") {
      const zones = this.#dice.pick([[], [], ["side"], ["wall"], ["side", "wall"]]);
      if (zones.length)
        sent.loading = Object.fromEntries(
          zones.map((zone) => [zone, `s${sent.serial}-${zone}`]),
        );
      sent.body = this.#site.page(sent);
    } else if (sent.kind === "part")
      sent.body = { ops: [{ ...inner, html: this.#site.zone("deep", sent) }] };
    else if (sent.kind === "rows")
      sent.body = {
        ops: this.#site.rows(Number(/page=(\d+)/.exec(sent.held.get)![1]), sent),
      };
    else sent.body = { ops: this.#site.ops(sent.names, sent) };
  }

  async #deliver(sent: Sent, mayFail: boolean): Promise<void> {
    this.#render(sent);
    sent.over = true;
    const { held, kind, serial, path } = sent;
    if (mayFail && kind === "quiet" && this.#dice.chance(0.15)) await this.#fail(sent);
    else {
      this.log.push(`land ${serial} ${kind} ${path} ${sent.q} ${sent.names.join()}`);
      const before = new Map(NAMES.map((name) => [name, onPage(name)]));
      const asked = document.querySelector(COMPONENT) !== null;
      const batch = kind === "rows" && this.#link()?.href === this.#hrefOf(sent);
      const rows = added();
      const { length } = this.#page.sent;
      if (sent.loading) await this.#stream(sent);
      else await held.reply(200, sent.body);
      if (kind !== "page") this.#compare(before);
      if (kind === "quiet") this.#compareRows(sent, rows);
      for (const row of added()) if (!this.#rows.has(row)) this.#rows.set(row, length);
      if (batch && this.#link()?.href === this.#hrefOf(sent))
        this.wrong.add(`batch: answer ${serial} added no rows`);
      if (kind === "part" && asked && path === this.#here.pathname && !this.#filled())
        this.wrong.add(`component: answer ${serial} filled nothing`);
      const looked = kind === "ask" && sent.names[0] === "cart";
      if (looked && sent.q === this.#found && onPage("cart")!.q !== this.#found)
        this.wrong.add(`find: answer ${serial} is not in the carried zone`);
    }
    if (kind === "page" && !this.#behind) this.#moved();
    await this.#page.clock.advance(1);
  }

  // The link of the list, its address as the page it is on reads it.
  #link(): { href: string } | undefined {
    const link = document.querySelector("[data-next-zone=list-more] a");
    return link ? new URL(link.getAttribute("href")!, this.#here) : undefined;
  }

  #hrefOf({ held }: Sent): string {
    return new URL(held.get.split(" ")[1]!, location.origin).href;
  }

  // Land a page whose components are still to come, and keep what fills them for later.
  async #stream({ held, serial, body, loading = {} }: Sent): Promise<void> {
    const encoder = new TextEncoder();
    let source!: ReadableStreamDefaultController<Uint8Array>;
    let open = true;
    const answer = new ReadableStream<Uint8Array>({
      start: (control) => void (source = control),
      cancel: () => void (open = false),
    });
    const send = async (text: string): Promise<void> => {
      if (open) source.enqueue(encoder.encode(text));
      await flush();
    };
    void send(HELLO + sse("patch", { e: { version: "v1", ...body } }));
    await held.reply(200, answer, { "content-type": "text/event-stream" });
    await flush();
    const ids = Object.values(loading);
    this.#streams.push(async () => {
      const id = ids.shift();
      this.log.push(id ? `fill ${id} of ${serial}` : `end ${serial}`);
      if (id) await send(sse("patch", fill(id, "content")));
      else {
        await send(sse("end", {}));
        if (open) source.close();
        open = false;
        await flush();
      }
      return open;
    });
  }

  async #fail({ held, serial, names }: Sent): Promise<void> {
    const status = this.#dice.pick([0, 500, 503, 403]);
    this.log.push(`fail ${serial} ${status}`);
    if (!status) return held.fail(new TypeError("offline"));
    // A refusal is an answer, so nothing more is promised for its zones.
    if (status === 403)
      for (const name of names) {
        this.#refused.add(name);
        this.#tell(name, 0);
      }
    await held.reply(status, "no", { ...HTML, "Retry-After": "2" });
  }

  // No GET lands over one asked for later, but a filter, which brings its own address, and
  // no reply of an action over one the server rendered later.
  #compare(before: ReadonlyMap<string, Shown | undefined>): void {
    for (const name of NAMES) {
      const [was, is] = [before.get(name), onPage(name)];
      if (!was || !is || was.tick === is.tick || was.path !== is.path) continue;
      if (was.kind === "act" && is.kind === "act" && is.tick < was.tick)
        this.wrong.add(`reply: ${name} of t${is.tick} over t${was.tick}`);
      if (is.kind !== "quiet" && !(is.kind === "ask" && was.kind === "ask")) continue;
      if (was.kind !== "quiet" && was.kind !== "ask") continue;
      if (is.serial < was.serial)
        this.wrong.add(`order: ${name} of ${is.serial} over ${was.serial}`);
    }
    // A stale snapshot waits for its page as it was left, a skeleton included.
    if (this.#waiting().some(({ kind }) => kind === "page")) return;
    for (const list of document.querySelectorAll("[data-next-zone=list]"))
      if (list.textContent === "SKELETON" && !list.hasAttribute("data-next-busy"))
        this.wrong.add("skeleton: over an idle zone");
  }

  // No GET takes off a row an action added after it had left.
  #compareRows({ held, serial }: Sent, before: ReadonlySet<string>): void {
    const left = this.#page.sent.indexOf(held);
    const now = added();
    for (const row of before)
      if (!now.has(row) && left < (this.#rows.get(row) ?? 0))
        this.wrong.add(`row: ${row} is erased by ${serial}`);
  }

  #filled(): boolean {
    return !!document.querySelector(`${COMPONENT}[data-next-state=ready]`);
  }

  #moved(): void {
    this.#wanted = this.#kept = undefined;
    this.#pressed = false;
  }

  #note(): void {
    if (this.#covered) return;
    const href = location.pathname + location.search;
    const key = (state: unknown): unknown => (state as { key?: string } | null)?.key;
    const entry = this.#entries.find(([state]) => key(state) === key(history.state));
    if (entry) entry[1] = href;
    else this.#entries.push([history.state, href]);
  }

  // Answer everything until the page asks for nothing more over a few minutes.
  async #drain(): Promise<void> {
    this.log.push("-- drain");
    this.#page.visibility.setHidden(false);
    this.#zones.land(createZones);
    await flush();
    let rounds = 0;
    for (let quiet = 0; quiet < 12; rounds += 1) {
      if (rounds > 200) return void this.wrong.add("endless: requests");
      await this.#events.fill();
      const sent = this.#dice.take(this.#waiting());
      quiet = sent ? 0 : quiet + 1;
      if (sent) await this.#deliver(sent, false);
      // Short steps past the pause of a retry, whose GET an answer still waits for.
      else await this.#page.clock.advance([0, 5, 5, 5, 700, 700, 700][quiet] ?? 60_000);
    }
  }

  // What holds once everything is answered.
  #check(): void {
    const wrong = this.wrong;
    for (const name of [...NAMES, "note"])
      for (const is of marksOf(name)) {
        const told = this.#told.get(name) ?? 0;
        if (is.tick < told) wrong.add(`refresh: ${name} of t${is.tick}, told t${told}`);
        // No GET of a page left stays, but in an element the visitor carried along.
        const left = own(is) && is.path !== this.#here.pathname;
        if (left && !CARRIED.includes(name) && !this.#refused.has(name))
          wrong.add(`page: ${name} of ${is.path}`);
      }
    for (const name of ["list", "wall"]) {
      const is = onPage(name);
      if (this.#wanted && is && own(is) && is.q !== this.#wanted)
        wrong.add(`filter: ${name} shows ${is.q || "none"} of ${this.#wanted}`);
    }
    // A filter in the kept node stays through every render of the zone around it.
    const kept = onPage("kept");
    if (this.#kept && !this.#told.get("kept") && kept && kept.kind !== "act")
      if (kept.q !== this.#kept) wrong.add(`kept: shows ${kept.q || "none"}`);
    this.#checkRows();
    const opened = this.#mode === "load" || this.#pressed;
    const box = document.querySelector(COMPONENT);
    if (box && opened && !this.#filled()) wrong.add(`component: ${this.#mode}`);
    for (const el of document.querySelectorAll("[data-next-boundary]"))
      if (el.textContent === WAIT) wrong.add(`stream: ${el.outerHTML}`);
    const busy = document.querySelector("[data-next-busy],[aria-busy]");
    if (busy) wrong.add(`busy: ${busy.outerHTML.slice(0, 160)}`);
    if (this.#page.loads.length) wrong.add(`loads: ${this.#page.loads.join()}`);
    const quiet = [...this.#sent.values()].filter(({ kind }) => kind === "quiet");
    if (!this.#messages && !this.#visits && quiet.length > this.#ticks)
      wrong.add(`uncalled: ${quiet.length} GETs for ${this.#ticks} ticks`);
  }

  // The rows of the list have no gap, and its link names the next ones.
  #checkRows(): void {
    const rows = Array.from(
      document.querySelectorAll("[data-next-zone=list]>p"),
      (row) => Number(row.textContent),
    );
    const href = document
      .querySelector("[data-next-zone=list-more] a")
      ?.getAttribute("href");
    const next = href ? Number(/page=(\d+)/.exec(href)![1]) : LAST + 1;
    if ([...rows, next].some((page, index) => page !== index + 1))
      this.wrong.add(`rows: ${rows.join()}, then ${next}`);
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
  document.head.innerHTML = document.body.innerHTML = "";
  history.replaceState(null, "", "/");
});

async function play(seed: number): Promise<Played> {
  const played = await new Sequence(seed).play();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  for (const el of [document.body, document.documentElement])
    for (const name of ["aria-busy", "data-next-navigating"]) el.removeAttribute(name);
  return played;
}

it("holds over random sequences of all that writes a zone", async () => {
  expect(await playSeeds(180, play)).toBe("");
}, 600_000);
