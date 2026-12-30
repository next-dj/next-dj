import { afterEach, expect, it, vi } from "vitest";
import { createDefer } from "./defer";
import { createReader } from "./reader";
import { HELLO, HTML, closePage, feedPage, flush, sse, zoneHtml } from "./test-doubles";
import type { HeldRequest, LivePage } from "./test-doubles";
import { diceOf, playSeeds } from "./testing/random";
import type { Dice, Played } from "./testing/random";

type Event = "refresh" | "act" | "ask" | "hide" | "render" | "land" | "end" | "wait";

const WEIGHTS: Record<Event, number> = {
  refresh: 20,
  act: 22,
  ask: 8,
  hide: 4,
  render: 14,
  land: 20,
  end: 6,
  wait: 6,
};
const ZONES = ["outer", "inner", "side"];

interface Sent {
  held: HeldRequest;
  write: () => unknown[];
  ops?: unknown[];
}

// Each zone shows the number of the version it was rendered from, and an answer may stream,
// its first envelope on the page while the rest of it is still to come.
class Streams {
  readonly log: string[] = [];
  readonly #dice: Dice;
  readonly #page: LivePage;
  readonly #stop = new AbortController();
  readonly #acts = new Map<HeldRequest, () => unknown[]>();
  readonly #sent = new Map<HeldRequest, Sent>();
  readonly #over = new Set<HeldRequest>();
  readonly #ends: (() => Promise<void>)[] = [];
  readonly #told = new Map<string, number>();
  #version = 0;
  #step = 0;

  constructor(seed: number) {
    this.#dice = diceOf(seed);
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    this.#page = feedPage({}, { context: () => ({ $stream: true }) });
    createDefer(this.#page.kernel, this.#stop);
    createReader(this.#page.kernel, this.#stop);
  }

  async play(): Promise<Played> {
    const dice = this.#dice;
    this.#page.show(this.#html("outer") + this.#html("side"));
    const count = 8 + dice.below(18);
    for (; this.#step < count; this.#step += 1)
      await this.#events[dice.draw(WEIGHTS)]();
    this.log.push("-- drain");
    this.#page.visibility.setHidden(false);
    for (let round = 0; round < 14; round += 1) {
      for (const end of this.#ends.splice(0)) await end();
      for (const sent of this.#waiting()) await this.#land(sent);
      await this.#page.clock.advance(round < 4 ? 1 : 5_000);
    }
    const wrong = Array.from(document.querySelectorAll("b"), (el) => {
      const told = this.#told.get(el.title) ?? 0;
      const shown = Number(el.textContent);
      return shown < told ? [`${el.title} shows ${shown}, told ${told}`] : [];
    }).flat();
    if (this.#waiting().length) wrong.push("a request goes out after every answer");
    this.#stop.abort();
    closePage(this.#page);
    return { wrong, log: this.log };
  }

  readonly #events: Record<Event, () => Promise<void> | void> = {
    refresh: async () => {
      const zone = this.#dice.pick(ZONES);
      const told = (this.#version += 1);
      for (const name of zone === "outer" ? ["outer", "inner"] : [zone])
        this.#told.set(name, told);
      const within = this.#dice.chance(0.25) ? { within: "2s" } : {};
      this.log.push(`refresh ${zone} v${told} ${within.within ?? ""}`);
      this.#page.partial.refresh(zone, within);
      if (this.#dice.chance(0.7)) await flush();
    },
    act: async () => {
      const [zone, url] = [this.#dice.pick(ZONES), `/act${this.#step}/`];
      const how = this.#dice.pick(["whole", "part", "append", "remove", "mix"]);
      this.log.push(`act ${url} ${zone} ${how}`);
      this.#page.send(zone, url);
      await flush();
      const held = this.#page.last();
      this.#acts.set(held, () => this.#reply(zone, how, held.get));
      if (this.#dice.chance(0.5)) this.#render(this.#file(held));
    },
    ask: async () => {
      const zone = this.#dice.pick([...ZONES, "outer,side"]);
      const turn = this.#dice.pick([undefined, "zone"] as const);
      const background = this.#dice.chance(0.4);
      this.log.push(`ask ${zone} ${turn} ${background}`);
      void this.#page.partial.fetch({ url: "/feed/", zone, turn, background });
      await flush();
    },
    hide: async () => {
      const hidden = this.#dice.chance(0.5);
      this.log.push(hidden ? "hide" : "show");
      this.#page.visibility.setHidden(hidden);
      await flush();
    },
    render: () => {
      const sent = this.#dice.take(this.#waiting().filter(({ ops }) => !ops));
      if (sent) this.#render(sent);
    },
    land: async () => {
      const sent = this.#dice.take(this.#waiting());
      if (!sent) return;
      const { get } = sent.held;
      const roll = this.#dice.roll();
      if (roll < 0.15) await this.#fail(sent.held, roll < 0.1);
      else if (roll < 0.7 && get.startsWith("GET")) await this.#stream(sent);
      else await this.#land(sent);
    },
    end: async () => {
      const end = this.#dice.take(this.#ends);
      if (end) await end();
    },
    wait: () => this.#page.clock.advance(this.#dice.pick([1, 700, 3000])),
  };

  #html(name: string): string {
    const inner = name === "outer" ? this.#html("inner") : "";
    const number = `<b id="n-${name}" title="${name}">${this.#version}</b>`;
    return zoneHtml(name, `${number}<i id="x-${name}"></i>${inner}`);
  }

  // The reply of an action, which writes a zone whole or a part of it.
  #reply(zone: string, how: string, get: string): unknown[] {
    this.#version += 1;
    const op = this.#dice.pick(["morph", "replace"]);
    const whole = { op, target: { zone }, html: this.#html(zone) };
    const css = `#n-${zone}`;
    const part = { op: "inner", target: { css }, html: `${this.#version}` };
    const row = { op: "append", target: { zone }, html: `<u>${get}</u>` };
    const cut = { op: "remove", target: { css: `#x-${zone}` } };
    if (how === "whole") return [whole];
    if (how === "append") return [part, row];
    if (how === "remove") return [part, cut];
    return how === "part" ? [part] : [whole, row];
  }

  #file(held: HeldRequest): Sent {
    const known = this.#sent.get(held);
    if (known) return known;
    const zones = held.get.split(" ")[2]!.split(",");
    const read = (): unknown[] =>
      zones.map((zone) => ({ op: "morph", target: { zone }, html: this.#html(zone) }));
    const sent = { held, write: this.#acts.get(held) ?? read };
    this.#sent.set(held, sent);
    return sent;
  }

  #waiting(): Sent[] {
    return this.#page.sent
      .filter((held) => !this.#over.has(held) && !held.signal.aborted)
      .map((held) => this.#file(held));
  }

  #render(sent: Sent): unknown[] {
    if (!sent.ops) this.log.push(`render ${sent.held.get} v${this.#version}`);
    return (sent.ops ??= sent.write());
  }

  async #land(sent: Sent): Promise<void> {
    const ops = this.#render(sent);
    this.#over.add(sent.held);
    this.log.push(`land ${sent.held.get}`);
    await sent.held.answer(...ops);
  }

  async #fail(held: HeldRequest, lost: boolean): Promise<void> {
    this.#over.add(held);
    this.log.push(`${lost ? "lose" : "fail"} ${held.get}`);
    if (lost) await held.fail(new TypeError("offline"));
    else await held.reply(500, "no", HTML);
  }

  // Land the first envelope of an answer and keep its stream open.
  async #stream(sent: Sent): Promise<void> {
    const ops = this.#render(sent);
    this.#over.add(sent.held);
    this.log.push(`stream ${sent.held.get}`);
    const encoder = new TextEncoder();
    let source!: ReadableStreamDefaultController<Uint8Array>;
    let open = true;
    const body = new ReadableStream<Uint8Array>({
      start: (control) => void (source = control),
      cancel: () => void (open = false),
    });
    source.enqueue(encoder.encode(HELLO + sse("patch", { e: { version: "", ops } })));
    await sent.held.reply(200, body, { "content-type": "text/event-stream" });
    await flush();
    this.#ends.push(async () => {
      this.log.push(`end ${sent.held.get}`);
      if (!open) return;
      source.enqueue(encoder.encode(sse("end", {})));
      source.close();
      await flush();
    });
  }
}

afterEach(() => {
  document.body.innerHTML = "";
});

async function play(seed: number): Promise<Played> {
  const played = await new Streams(seed).play();
  vi.restoreAllMocks();
  return played;
}

it("keeps every refresh over random sequences of streamed answers", async () => {
  expect(await playSeeds(60, play)).toBe("");
}, 600_000);
