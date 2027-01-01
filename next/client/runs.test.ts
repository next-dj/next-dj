import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPartial } from "./partial";
import type { PartialSurface } from "./partial";
import { REQUEST_TIMEOUT_MS } from "./protocol";
import type { Stack } from "./stack";
import {
  HTML,
  chunkModules,
  flush,
  heldFetch,
  manualPollClock,
  manualVisibility,
  markingDialog,
  submit as press,
} from "./test-doubles";
import type { HeldRequest } from "./test-doubles";

const RUN = "_next_form_number";
const PASS = "_next_form_pass";
const ORIGIN = "_next_form_origin";
const ACTION = "/_next/form/u/";
const RUNNING = { "X-Next-Form": "running" };
const SHOWN = "shown-by-the-server-1";
const FRESH = "shown-by-the-server-2";
const SHAPE = /^[A-Za-z0-9-]{16,128}$/;
// A thousand sends take seconds, and more on a busy machine.
const LONG = 30_000;

interface Markup {
  run?: string | null;
  origin?: string;
  id?: string;
  uid?: string;
  fields?: string;
  attrs?: string;
}

const hidden = (name: string, value: string): string =>
  `<input type="hidden" name="${name}" value="${value}">`;

// A form as the tag writes it, without a number when run is null.
const form = ({
  run = SHOWN,
  origin = "/feed/",
  id = "f",
  uid = "u",
  fields = '<input name="t" value="v">',
  attrs = "",
}: Markup = {}): string =>
  `<form id="${id}" data-next-action="${uid}" action="/_next/form/${uid}/" ` +
  `method="post" ${attrs}>` +
  hidden(ORIGIN, origin) +
  (run === null ? "" : hidden(RUN, run)) +
  `${fields}</form>`;

const formed = (id = "f"): HTMLFormElement =>
  document.querySelector<HTMLFormElement>(`#${id}`)!;
const valueOf = (name: string): string =>
  document.querySelector<HTMLInputElement>(`[name="${name}"]`)!.value;

const fieldsOf = ({ body }: HeldRequest): FormData => body as FormData;

describe("the number of a form", () => {
  let sent: HeldRequest[];
  let loads: string[];
  let partial: PartialSurface;
  let clock: ReturnType<typeof manualPollClock>;

  beforeEach(() => {
    window.history.replaceState(null, "", "/feed/");
    sent = [];
    loads = [];
    clock = manualPollClock();
    partial = createPartial(
      {
        ...chunkModules,
        dispatch: () => undefined,
        mergeContext: () => undefined,
      },
      {
        document,
        clock,
        visibility: manualVisibility(),
        navigate: (href) => void loads.push(href),
        dialog: markingDialog,
        fetch: heldFetch(sent),
      },
    ).partial;
    partial.ready();
  });

  afterEach(() => {
    (partial.layers as Stack)._reset();
    partial._reset();
    window.history.replaceState(null, "", "/");
    document.body.innerHTML = "";
  });

  const show = (html: string): void => {
    document.body.innerHTML = html;
  };
  const apply = (...ops: unknown[]): void =>
    void partial.apply({ version: "", ops, form: null });
  const runs = (): unknown[] => sent.map((held) => fieldsOf(held).get(RUN));
  const last = (): HeldRequest => sent.at(-1)!;

  // A press of the form, sent at once unless a request of it is in flight.
  async function send(id = "f", submitter?: HTMLElement): Promise<void> {
    press(formed(id), submitter);
    await flush();
  }

  const LOST: [string, () => Promise<void>][] = [
    ["a network failure", () => last().fail(new TypeError("offline"))],
    [
      "a timeout",
      () => {
        clock.tick();
        return flush();
      },
    ],
    ["an abort", () => last().fail(new DOMException("aborted", "AbortError"))],
    ["a press still running", () => last().reply(409, {}, RUNNING)],
    ["a 500", () => last().reply(500, {}, HTML)],
    ["a 503 with an envelope", () => last().reply(503)],
    ["a body cut short", () => last().reply(200, '{"ops":')],
  ];

  describe.each(LOST)("past %s", (_name, lose) => {
    it("goes out again with the next press", async () => {
      show(form());
      await send();
      await lose();
      await send();
      expect(runs()).toEqual([SHOWN, SHOWN]);
    });

    it("outlives a refresh that morphs the form", async () => {
      show(form());
      const before = formed();
      await send();
      await lose();
      apply({ op: "morph", target: { form: "u" }, html: form({ run: FRESH }) });
      expect(formed()).toBe(before);
      expect(valueOf(RUN)).toBe(FRESH);
      await send();
      expect(runs()).toEqual([SHOWN, SHOWN]);
    });

    it("outlives a refresh that replaces the form", async () => {
      show(form());
      const before = formed();
      await send();
      await lose();
      apply({ op: "replace", target: { form: "u" }, html: form({ run: FRESH }) });
      expect(formed()).not.toBe(before);
      await send();
      expect(runs()).toEqual([SHOWN, SHOWN]);
    });

    it("is drawn once for a page that shows it empty", async () => {
      show(form({ run: "" }));
      await send();
      await lose();
      apply({ op: "morph", target: { form: "u" }, html: form({ run: "" }) });
      await send();
      expect(runs()).toEqual([expect.stringMatching(SHAPE), runs()[0]]);
    });
  });

  it.each<[string, () => Promise<void>]>([
    ["a success that leaves the form as it is", () => last().reply(200)],
    [
      "a success that morphs the form",
      () =>
        last().reply(200, {
          ops: [{ op: "morph", target: { form: "u" }, html: form({ run: FRESH }) }],
        }),
    ],
    [
      "an invalid form",
      () =>
        last().reply(200, {
          ops: [{ op: "morph", target: { form: "u" }, html: form({ run: FRESH }) }],
          form: { uid: "u", valid: false, errors: { t: ["no"] } },
        }),
    ],
    ["an envelope of a client error", () => last().reply(422)],
    ["a 409 of the action itself", () => last().reply(409)],
    ["a page of 409 the action made", () => last().reply(409, "taken", HTML)],
    ["an answer without a body", () => last().reply(204, {}, HTML)],
    ["a file", () => last().reply(200, {}, { "content-type": "text/csv" })],
  ])("is a new one past %s", async (_name, answer) => {
    show(form());
    await send();
    await answer();
    await send();
    expect(runs()[0]).toBe(SHOWN);
    expect(runs()[1]).not.toBe(SHOWN);
    expect(runs()[1]).toMatch(SHAPE);
  });

  it("is a new one past the answer to a repeat of a lost send", async () => {
    show(form());
    await send();
    await last().fail(new TypeError("offline"));
    await send();
    await last().reply(200);
    await send();
    expect(new Set(runs()).size).toBe(2);
    expect(runs()[2]).toMatch(SHAPE);
  });

  it("never comes back from a form no answer replaces", { timeout: LONG }, async () => {
    show(form() + form({ id: "g", uid: "w", run: FRESH }));
    await send("g");
    await last().reply(200);
    for (let sends = 0; sends < 1002; sends++) {
      await send();
      await last().reply(200);
    }
    await send("g");
    expect(new Set(runs()).size).toBe(1004);
  });

  it("never comes back from a form others outlast", { timeout: LONG }, async () => {
    const other = (run: number): string =>
      form({ id: "g", uid: "w", run: `shown-by-the-server-${run + 2}` });
    show(form() + other(0));
    await send();
    await last().reply(200);
    for (let sends = 0; sends < 1001; sends++) {
      show(form() + other(sends));
      await send("g");
      await last().reply(200);
    }
    await send();
    expect(new Set(runs()).size).toBe(1003);
  });

  describe.each(LOST)("of %s on a page that moves", (_name, lose) => {
    const move = (href: string): void => apply({ op: "url", action: "replace", href });

    it("goes out again while the markup shows it", async () => {
      show(form());
      await send();
      await lose();
      move("/feed/?tab=2");
      await send();
      expect(sent.map((held) => fieldsOf(held).get(ORIGIN))).toEqual([
        "/feed/",
        "/feed/?tab=2",
      ]);
      expect(runs()).toEqual([SHOWN, SHOWN]);
    });

    it("is spent by the answer there, back at the first address too", async () => {
      show(form());
      await send();
      await lose();
      move("/feed/?tab=2");
      await send();
      await last().reply(200);
      move("/feed/");
      await send();
      expect(runs().slice(0, 2)).toEqual([SHOWN, SHOWN]);
      expect(runs()[2]).not.toBe(SHOWN);
    });
  });

  describe("past an answer that holds a visit", () => {
    const VISIT = { ops: [{ op: "visit", href: "/thanks/" }] };
    const MOVE = { ops: [{ op: "url", action: "push", href: "/other/" }] };
    const later = (): string => form({ id: "g", uid: "w", run: null });

    it.each([
      ["the form as it is", SHOWN, SHOWN],
      ["a refreshed form", SHOWN, FRESH],
      ["the form of a shared page", "", ""],
    ])("repeats the send of %s while the page loads", async (_name, run, next) => {
      show(form({ run }));
      await send();
      await last().reply(200, VISIT);
      expect(loads).toHaveLength(1);
      apply({ op: "morph", target: { form: "u" }, html: form({ run: next }) });
      await send();
      expect(runs()[0]).toMatch(SHAPE);
      expect(runs()[1]).toBe(runs()[0]);
    });

    it("repeats the send while the leave waits for a later action", async () => {
      show(form() + later());
      await send();
      await send("g");
      await sent[0]!.reply(200, VISIT);
      expect(loads).toEqual([]);
      await send();
      expect([runs()[0], runs()[2]]).toEqual([SHOWN, SHOWN]);
    });

    it.each([
      ["before the answer", [1, 0]],
      ["while the leave waited", [0, 1]],
    ])("is spent once a later action moved the page %s", async (_name, order) => {
      show(form() + later());
      await send();
      await send("g");
      const answers = [VISIT, MOVE];
      for (const at of order) await sent[at]!.reply(200, answers[at]);
      expect(loads).toEqual([]);
      show(form({ run: FRESH }));
      await send();
      await last().reply(200, VISIT);
      expect(runs()[2]).toBe(FRESH);
    });

    it.each([
      ["in a layout", SHOWN],
      ["of a shared page", ""],
    ])("is drawn for a form %s the dropped leave left there", async (_name, run) => {
      show(form({ run }) + later());
      await send();
      await send("g");
      await sent[1]!.reply(200, MOVE);
      await sent[0]!.reply(200, VISIT);
      await send();
      expect(runs()[2]).toMatch(SHAPE);
      expect(runs()[2]).not.toBe(runs()[0]);
    });

    it("is spent once the load had its time, as a download leaves the page", async () => {
      show(form());
      await send();
      await last().reply(200, VISIT);
      clock.setNow(REQUEST_TIMEOUT_MS);
      await send();
      expect(runs()[1]).not.toBe(SHOWN);
      expect(runs()[1]).toMatch(SHAPE);
    });

    it("goes again from the page Back brings from the browser cache", async () => {
      show(form());
      await send();
      await last().reply(200, VISIT);
      const back = Object.assign(new Event("pageshow"), { persisted: true });
      window.dispatchEvent(back);
      await send();
      expect(runs()).toEqual([SHOWN, SHOWN]);
    });
  });

  describe("of a submit the browser takes to another window", () => {
    const BUTTON = '<button formtarget="_blank">Print</button>';

    it.each([
      ["the button", form({ fields: BUTTON })],
      ["the form", form({ attrs: 'target="report"' })],
    ])("stays behind when %s names it", async (_name, html) => {
      show(html);
      expect(press(formed(), document.querySelector("button"))).toBe(false);
      expect(new FormData(formed()).has(RUN)).toBe(false);
      clock.tick();
      expect(new FormData(formed()).get(RUN)).toBe(SHOWN);
      expect(sent).toEqual([]);
    });

    it("stays behind beside a button that opts out by the same name", () => {
      show(
        form({ fields: `${BUTTON}<button name="${RUN}" value="">Preview</button>` }),
      );
      press(formed(), document.querySelector("button"));
      expect(new FormData(formed()).has(RUN)).toBe(false);
      clock.tick();
      expect(new FormData(formed()).get(RUN)).toBe(SHOWN);
    });

    it("is missed in no form without one", () => {
      show(form({ run: null, fields: BUTTON }));
      expect(press(formed(), document.querySelector("button"))).toBe(false);
      expect(clock.pending()).toBe(0);
    });
  });

  it("is drawn on an origin without crypto.randomUUID", async () => {
    vi.stubGlobal("crypto", {
      getRandomValues: crypto.getRandomValues.bind(crypto),
    });
    show(form({ run: "" }));
    await send();
    vi.unstubAllGlobals();
    expect(runs()[0]).toMatch(SHAPE);
  });

  it("belongs to one action of a page of several", async () => {
    show(form({ id: "a" }) + form({ id: "b", uid: "w", run: FRESH }));
    await send("a");
    await last().fail(new TypeError("offline"));
    await send("b");
    expect(runs()).toEqual([SHOWN, FRESH]);
  });

  it("drops a second press while the first is in flight", async () => {
    show(form());
    await send();
    await send();
    expect(sent).toHaveLength(1);
    await last().fail(new TypeError("offline"));
    await send();
    expect(runs()).toEqual([SHOWN, SHOWN]);
  });

  it("shares its lock with a request of a script that names the action", async () => {
    show(form());
    await send();
    const post = { url: ACTION, method: "POST", uid: "u" };
    expect(await partial.fetch(post)).toMatchObject({ status: "dropped" });
    expect(sent).toHaveLength(1);
  });

  it("carries the ops of a repeat turned away and sends it again", async () => {
    show(form());
    await send();
    const html = form({ fields: "<i>wait</i>" });
    const ops = [{ op: "morph", target: { form: "u" }, html }];
    await last().reply(409, { ops }, RUNNING);
    expect(document.querySelector("i")!.textContent).toBe("wait");
    await send();
    expect(runs()).toEqual([SHOWN, SHOWN]);
  });

  it("is added to no form the server gave none", async () => {
    show(form({ run: null }));
    await send();
    await last().reply(200);
    await send();
    expect(sent.map((held) => fieldsOf(held).has(RUN))).toEqual([false, false]);
  });

  it("leaves the pass of a wizard as the server wrote it", async () => {
    const step = form({ run: null, fields: hidden(PASS, "pass:1") });
    show(form());
    await send();
    await last().reply(200, {
      ops: [{ op: "morph", target: { form: "u" }, html: step }],
    });
    expect(valueOf(PASS)).toBe("pass:1");
    await send();
    expect(fieldsOf(last()).get(PASS)).toBe("pass:1");
    expect(fieldsOf(last()).has(RUN)).toBe(false);
  });

  it("belongs to one form of a repeated action, told by its key", async () => {
    const row = (id: string, run: string): string =>
      form({ id, run, attrs: `data-next-key="${id}"` });
    show(row("a", SHOWN) + row("b", FRESH));
    await send("a");
    await last().fail(new TypeError("offline"));
    await send("b");
    await last().reply(200);
    await send("a");
    expect(runs()).toEqual([SHOWN, FRESH, SHOWN]);
  });

  it("belongs to the form of one record, which another one takes no part of", async () => {
    const of = (id: string, run: string): string =>
      form({ id, run, attrs: `data-next-record="${id}"` });
    show(of("a", SHOWN));
    await send("a");
    await last().reply(502, {}, HTML);
    show(of("b", FRESH));
    await send("b");
    expect(runs()).toEqual([SHOWN, FRESH]);
  });

  it("goes out for two records of one action side by side", async () => {
    const of = (id: string, run: string): string =>
      form({ id, run, attrs: `data-next-record="${id}"` });
    show(of("a", SHOWN) + of("b", FRESH));
    await send("a");
    await send("b");
    await send("a");
    expect(runs()).toEqual([SHOWN, FRESH]);
  });

  it("belongs to the key alone where the form has one, as its lock does", async () => {
    const key = 'data-next-key="mon"';
    show(form({ attrs: `${key} data-next-record="a"` }));
    await send();
    show(form({ run: FRESH, attrs: key }));
    await send();
    expect(sent).toHaveLength(1);
    await last().fail(new TypeError("offline"));
    await send();
    expect(runs()).toEqual([SHOWN, SHOWN]);
  });

  describe("of a form whose buttons name actions of their own", () => {
    const button = (id: string, action: string): string =>
      `<button id="${id}" formaction="${action}"></button>`;
    const fields = button("go", ACTION) + button("more", "/_next/form/other/");
    const pressed = (id: string): Promise<void> =>
      send("f", document.querySelector<HTMLElement>(`#${id}`)!);

    it("goes out once for a press of each", async () => {
      show(form({ fields }));
      await pressed("go");
      await pressed("more");
      expect(sent.map(({ get }) => get)).toEqual([`POST ${ACTION}`]);
    });

    it("goes out again with the other button after a lost send", async () => {
      show(form({ fields }));
      await pressed("go");
      await last().fail(new TypeError("offline"));
      await pressed("more");
      expect(sent[1]!.get).toBe("POST /_next/form/other/");
      expect(runs()).toEqual([SHOWN, SHOWN]);
    });
  });

  it("passes to the other of two forms without a key, as their lock does", async () => {
    show(form({ id: "a" }) + form({ id: "b", run: FRESH }));
    await send("a");
    await last().fail(new TypeError("offline"));
    await send("b");
    await last().reply(200);
    await send("a");
    expect(runs().slice(0, 2)).toEqual([SHOWN, SHOWN]);
    expect(runs()[2]).not.toBe(SHOWN);
  });

  it("is each form's own while every send of them is answered", async () => {
    show(form({ id: "a" }) + form({ id: "b", run: FRESH }));
    await send("a");
    await last().reply(200);
    await send("b");
    expect(runs()).toEqual([SHOWN, FRESH]);
  });

  it("is a new one past an answer that moves the address of the page", async () => {
    show(form());
    await send();
    await last().reply(200, {
      ops: [{ op: "url", action: "replace", href: "/feed/?tab=2" }],
    });
    expect(valueOf(ORIGIN)).toBe("/feed/?tab=2");
    await send();
    expect(runs()[1]).not.toBe(SHOWN);
    expect(runs()[1]).toMatch(SHAPE);
  });

  it("goes with another button of the form, whose name replaces the first", async () => {
    const buttons = '<button name="go" value="1"></button><button name="go" value="2">';
    show(form({ fields: buttons }));
    const [first, second] = document.querySelectorAll("button");
    await send("f", first);
    await last().fail(new TypeError("offline"));
    await send("f", second);
    expect(runs()).toEqual([SHOWN, SHOWN]);
    expect(sent.map((held) => fieldsOf(held).get("go"))).toEqual(["1", "2"]);
  });

  it("goes with every byte of an upload sent again", async () => {
    show(form({ fields: '<input type="file" name="doc">' }));
    const files = [new File(["bytes"], "a.txt")];
    Object.defineProperty(document.querySelector("[type=file]"), "files", {
      value: files,
    });
    await send();
    await last().fail(new TypeError("offline"));
    await send();
    expect(runs()).toEqual([SHOWN, SHOWN]);
    const [first, second] = sent.map((held) => [...fieldsOf(held).keys()]);
    expect(second).toEqual(first);
  });

  it("stays behind on the page of the lost send", async () => {
    show(form());
    await send();
    await last().fail(new TypeError("offline"));
    const other = form({ run: FRESH, origin: "/feed/?item=2" });
    apply({ op: "morph", target: { form: "u" }, html: other });
    await send();
    expect(runs()).toEqual([SHOWN, FRESH]);
  });

  describe("in a copy of the page put back", () => {
    const back = (): void => {
      const copy = document.body.innerHTML;
      show("<p>another page</p>");
      show(copy);
    };

    it("is the one of the send that was lost", async () => {
      show(form({ run: "" }));
      await send();
      await last().fail(new TypeError("offline"));
      back();
      await send();
      expect(runs()[1]).toBe(runs()[0]);
    });

    it("is not the one of the send that was answered", async () => {
      show(form());
      await send();
      await last().reply(200);
      back();
      await send();
      expect(runs()[1]).not.toBe(SHOWN);
      expect(runs()[1]).toMatch(SHAPE);
    });
  });

  it("outlives a layer closed on the lost send and opened again", async () => {
    async function open(run: string): Promise<void> {
      const opened = partial.layers.open(null, "/new/", "body");
      await flush();
      const html = form({ run, origin: "/new/" });
      await last().reply(200, {
        ops: [{ op: "inner", target: { zone: "body" }, html }],
      });
      await opened;
      sent.length = 0;
    }
    show("<p>page</p>");
    await open(SHOWN);
    await send();
    const lost = last();
    partial.layers.close({ dismiss: true, reason: "esc" });
    expect(lost.signal.aborted).toBe(false);
    await lost.fail(new TypeError("offline"));
    await open(FRESH);
    await send();
    expect(runs()).toEqual([SHOWN]);
  });

  it("is not spent by an inline validation that carries it", async () => {
    show(form({ attrs: 'data-next-validate="blur"' }));
    const blur = async (): Promise<void> => {
      formed().querySelector("[name=t]")!.dispatchEvent(new FocusEvent("blur"));
      await flush();
      await last().reply(200);
    };
    await blur();
    await send();
    await last().fail(new TypeError("offline"));
    await blur();
    await send();
    expect(runs()).toEqual([SHOWN, SHOWN, SHOWN, SHOWN]);
  });

  it("is new for each submit of a script that waits its turn", async () => {
    show(form());
    const text = formed().querySelector<HTMLInputElement>("[name=t]")!;
    void partial.submit(formed());
    text.value = "second";
    void partial.submit(formed());
    await flush();
    await last().reply(200);
    expect(sent.map((held) => fieldsOf(held).get("t"))).toEqual(["v", "second"]);
    expect(runs()[0]).toBe(SHOWN);
    expect(runs()[1]).not.toBe(SHOWN);
    expect(runs()[1]).toMatch(SHAPE);
  });

  it.each<[string, () => Promise<void>, () => Promise<void>]>([
    [
      "an answer that leaves the page",
      () => sent[0]!.reply(200, { ops: [{ op: "visit", href: "/feed/" }] }),
      () => sent[1]!.reply(200, { ops: [{ op: "visit", href: "/feed/" }] }),
    ],
    [
      "a lost send",
      () => sent[0]!.fail(new TypeError("offline")),
      () => sent[1]!.fail(new TypeError("offline")),
    ],
  ])("is new for each submit that waited behind %s", async (_name, first, second) => {
    show(form());
    for (let submits = 0; submits < 3; submits++) void partial.submit(formed());
    await flush();
    await first();
    await second();
    expect(runs()[0]).toBe(SHOWN);
    expect(new Set(runs()).size).toBe(3);
  });

  it("comes back to no send past the one that waited behind a lost one", async () => {
    show(form());
    for (let submits = 0; submits < 2; submits++) void partial.submit(formed());
    await flush();
    await sent[0]!.fail(new TypeError("offline"));
    await sent[1]!.reply(200);
    await send();
    expect(new Set(runs()).size).toBe(3);
  });

  it("comes back to no lost send once a refresh and a later one passed it", async () => {
    show(form());
    void partial.submit(formed());
    await flush();
    show(form({ run: FRESH }));
    void partial.submit(formed());
    await flush();
    await sent[0]!.fail(new TypeError("offline"));
    await sent[1]!.reply(200);
    show(form());
    await send();
    expect(new Set(runs()).size).toBe(3);
  });

  it("is kept for a script that names it and waits its turn", async () => {
    show(form());
    void partial.submit({ action: ACTION, data: { t: 1 } });
    void partial.submit({ action: ACTION, data: { [RUN]: FRESH } });
    await flush();
    await last().reply(200);
    expect(runs()[1]).toBe(FRESH);
  });

  it("is not taken from a send in flight by the same form of a layer", async () => {
    show(form());
    const opened = partial.layers.open(null, "/feed/", "body");
    await flush();
    const html = form({ id: "g", run: FRESH });
    await last().reply(200, {
      ops: [{ op: "inner", target: { zone: "body" }, html }],
    });
    await opened;
    sent.length = 0;
    await send();
    await send("g");
    expect(runs()).toEqual([SHOWN, FRESH]);
    await sent[1]!.reply(200);
    await sent[0]!.fail(new TypeError("offline"));
    await send();
    expect(runs()[2]).toBe(SHOWN);
  });

  it("is drawn for the fields of a script that leave it empty", async () => {
    show(form({ run: "" }));
    void partial.submit({ action: ACTION, data: new FormData(formed()) });
    await flush();
    expect(runs().at(-1)).toMatch(SHAPE);
  });

  it("is kept in the fields of a script and added to no others", async () => {
    show(form());
    void partial.submit({ action: ACTION, data: { [RUN]: FRESH }, from: formed() });
    await flush();
    await last().reply(200);
    void partial.submit({ action: ACTION, data: { t: 1 } });
    await flush();
    expect(runs()[0]).toBe(FRESH);
    expect(fieldsOf(last()).has(RUN)).toBe(false);
  });
});
