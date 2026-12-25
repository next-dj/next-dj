import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { MockInstance } from "vitest";
import type { Handlers } from "./kernel";
import type { LayerStack } from "./layers";
import { createMore } from "./more";
import type { MoreHost } from "./more";
import { createPartial } from "./partial";
import type { Runtime } from "./partial";
import { CONTENT_TYPE, matching, pageOf } from "./protocol";
import type { PageRequest } from "./triggers";
import { PlainWire, basePageOnly, chunkModules, resolved } from "./test-doubles";
import { none } from "./wire";
import type { Outcome } from "./wire";

const PAGE_TWO = "/list/?q=1&page=2";

let controller: AbortController;
let scroll: MockInstance<typeof scrollBy>;

beforeEach(() => {
  controller = new AbortController();
  scroll = vi.spyOn(window, "scrollBy").mockImplementation(() => undefined);
  vi.useFakeTimers();
  history.replaceState(null, "", "/list/?q=1");
  document.body.innerHTML = "";
});

afterEach(() => {
  controller.abort();
  vi.useRealTimers();
});

function rect(height: number, bottom = 0): DOMRect {
  return { height, bottom } as DOMRect;
}

type Send = () => Outcome | Promise<Outcome>;

// The overload window the wire reports open, and the doubling backoff of its retries.
let overload = 0;
const backoff = (_url: string, attempt = 0): number =>
  Math.max(overload, 500 * 2 ** attempt);

function harness() {
  const amended: [string, string][] = [];
  const mounts: [string, (el: Element) => void][] = [];
  const sends: Send[] = [];
  const fetched: PageRequest[] = [];
  let served: Handlers["page"] | undefined;
  const layers = {
    resolveZone: (name: string, root: ParentNode, page?: Element) =>
      matching(root, `[data-next-zone="${name}"]`).find(
        (el) => page === undefined || pageOf(el) === page,
      ) ?? null,
  } as unknown as LayerStack;
  const partial = {
    fetch: async (request: PageRequest) => {
      fetched.push(request);
      return (sends.shift() ?? (() => none("ok")))();
    },
    layers,
    onMount: (selector: string, callback: (el: Element) => void) => {
      mounts.push([selector, callback]);
      return () => undefined;
    },
  };
  createMore(
    {
      partial: partial as unknown as MoreHost["partial"],
      serve: ((_name: string, handler: Handlers["page"]) => {
        served = handler;
      }) as MoreHost["serve"],
      amend: (href, action) => void amended.push([href, action]),
      backoff,
    },
    { signal: controller.signal },
  );
  return {
    amended,
    fetched,
    scan: () => {
      for (const [selector, callback] of mounts)
        for (const el of document.querySelectorAll(selector)) callback(el);
    },
    // Press a pagination link as the triggers do, each answer taken from the sends.
    page(link: Element, ...answers: Send[]): Promise<Outcome> {
      sends.push(...answers);
      return served!(link, {
        url: resolved(link.getAttribute("href") ?? ""),
        zone: link.getAttribute("data-next-target") ?? "",
        from: link,
      });
    },
  };
}

type Harness = ReturnType<typeof harness>;

describe("{% more %} extras", () => {
  function feed(more: string, after = ""): HTMLElement {
    document.body.innerHTML =
      '<ul data-next-zone="list"><li>a</li><li>b</li></ul>' +
      '<div data-next-zone="list-more"><a href="/list/?q=1&page=2" ' +
      `data-next-target="list,list-more" data-next-merge="append" ${more}>More</a></div>` +
      after;
    return document.querySelector("ul")!;
  }

  function rows(): (string | null)[][] {
    return Array.from(document.querySelectorAll("li")).map((li) => [
      li.textContent,
      li.getAttribute("data-next-batch"),
    ]);
  }

  function append(...names: string[]): void {
    const html = names.map((name) => `<li>${name}</li>`).join("");
    document.querySelector("ul")!.insertAdjacentHTML("beforeend", html);
  }

  function prepend(...names: string[]): void {
    const html = names.map((name) => `<li>${name}</li>`).join("");
    document.querySelector("ul")!.insertAdjacentHTML("afterbegin", html);
  }

  const more = (): Element => document.querySelector('[data-next-zone="list-more"] a')!;
  const less = (): Element => document.querySelector('[data-next-zone="list-less"] a')!;

  const answering =
    (status: Outcome["status"], ...names: string[]): Send =>
    () => {
      append(...names);
      return none(status);
    };

  function landed(h: Harness, status: Outcome["status"] = "ok"): Promise<Outcome> {
    return h.page(more(), answering(status, ...(status === "ok" ? ["c", "d"] : [])));
  }

  const LESS =
    '<div data-next-zone="list-less"><a href="/list/?q=1&page=1&_restore=page" ' +
    'data-next-target="list,list-less" data-next-merge="prepend">Less</a></div>';

  it("stamps the rows a list starts with as one batch", () => {
    feed('data-next-url="replace"');
    harness().scan();
    expect(rows()).toEqual([
      ["a", "1"],
      ["b", "1"],
    ]);
  });

  it("splits a restored window by its back tokens and prunes the oldest batch", async () => {
    document.body.innerHTML =
      '<ul data-next-zone="list"><li>a</li><li>b</li><li>c</li><li>d</li><li>e</li>' +
      '<li>f</li></ul><div data-next-zone="list-more"><a href="/list/?cursor=WzAsNl0" ' +
      'data-next-param="cursor" data-next-target="list,list-more" ' +
      'data-next-back="WzEsNV0" data-next-backs="WzEsMl0 WzEsNF0" data-next-prune="7">' +
      'More</a></div><div data-next-zone="list-less"><a href="/list/?cursor=WzEsMF0" ' +
      'data-next-target="list,list-less">Less</a></div>';
    const h = harness();
    h.scan();
    expect(rows().map(([, batch]) => batch)).toEqual(["1", "1", "2", "2", "3", "3"]);
    await h.page(more(), answering("ok", "g", "h"));
    expect(rows()).toEqual([
      ["c", "2"],
      ["d", "2"],
      ["e", "3"],
      ["f", "3"],
      ["g", "4"],
      ["h", "4"],
    ]);
    expect(less().getAttribute("href")).toBe(`${location.origin}/list/?cursor=WzEsMl0`);
  });

  it("stamps the rows of a single window as one batch whatever its token", () => {
    document.body.innerHTML =
      '<ul data-next-zone="list"><li>a</li><li>b</li></ul>' +
      '<div data-next-zone="list-more"><a href="/list/?p=WzAsMl0" data-next-param="p" ' +
      'data-next-target="list,list-more" data-next-prune="9">More</a></div>';
    harness().scan();
    expect(rows()).toEqual([
      ["a", "1"],
      ["b", "1"],
    ]);
  });

  it("stamps nothing for a link that is not the more link of a present list", () => {
    document.body.innerHTML =
      '<ul data-next-zone="list"><li>a</li></ul>' +
      '<a href="/list/?page=1" data-next-target="list,list-less" data-next-url="push">x</a>' +
      '<a href="/list/?page=2" data-next-prune="5">x</a>' +
      '<a href="/list/?page=2" data-next-target="gone,gone-more" data-next-url="push">x</a>';
    harness().scan();
    expect(rows()).toEqual([["a", null]]);
  });

  it("sends the request of its link and answers with the outcome", async () => {
    feed('data-next-url="replace"');
    const h = harness();
    const outcome = await landed(h);
    expect(outcome.status).toBe("ok");
    expect(h.fetched).toEqual([
      { url: resolved(PAGE_TWO), zone: "list,list-more", from: more() },
    ]);
  });

  it("stamps a landed batch and writes its token into the address", async () => {
    feed('data-next-url="replace"');
    const h = harness();
    h.scan();
    await landed(h);
    expect(rows()).toEqual([
      ["a", "1"],
      ["b", "1"],
      ["c", "2"],
      ["d", "2"],
    ]);
    expect(h.amended).toEqual([
      [resolved("/list/?q=1&page=2&_restore=page"), "replace"],
    ]);
  });

  it("pushes the opaque token under the parameter the link names", async () => {
    history.replaceState(null, "", "/list/?q=1&p=WzAsMV0#top");
    document.body.innerHTML =
      '<ul data-next-zone="list"><li>a</li></ul>' +
      '<div data-next-zone="list-more"><a href="/list/?q=1&p=WzAsIjIwMjYtMTEiLDJd" ' +
      'data-next-param="p" data-next-target="list,list-more" data-next-url="push">' +
      "More</a></div>";
    const h = harness();
    h.scan();
    await h.page(more());
    expect(h.amended).toEqual([
      [resolved("/list/?q=1&p=WzAsIjIwMjYtMTEiLDJd&_restore=p#top"), "push"],
    ]);
  });

  it("sends a link whose address carries no token and settles no list for it", async () => {
    document.body.innerHTML =
      '<ul data-next-zone="list"><li>a</li></ul>' +
      '<div data-next-zone="list-more"><a href="/list/?q=1" ' +
      'data-next-target="list,list-more" data-next-url="replace">More</a></div>';
    const errors = vi.fn();
    window.addEventListener("error", errors, { signal: controller.signal });
    const h = harness();
    h.scan();
    const outcome = await h.page(more(), answering("ok", "b"));
    expect(outcome.status).toBe("ok");
    expect(errors).not.toHaveBeenCalled();
    expect(rows()).toEqual([
      ["a", "1"],
      ["b", null],
    ]);
    expect(h.amended).toEqual([]);
  });

  it.each(["list,other", "list", "list,list-more,count", "other,list-more"])(
    "sends a link targeting %s, the pager of no list, and settles nothing",
    async (target) => {
      document.body.innerHTML =
        '<ul data-next-zone="list"><li>a</li></ul>' +
        `<div data-next-zone="other"><a href="/list/?page=2" data-next-target="${target}" ` +
        'data-next-defer="visible" data-next-prune="1" data-next-url="replace">x</a></div>';
      const h = harness();
      const link = document.querySelector("a")!;
      const outcome = await h.page(link, answering("error", "b"));
      await vi.advanceTimersByTimeAsync(60_000);
      expect(outcome.status).toBe("error");
      expect(h.fetched).toHaveLength(1);
      expect(h.amended).toEqual([]);
      expect(rows()).toEqual([
        ["a", null],
        ["b", null],
      ]);
      expect(scroll).not.toHaveBeenCalled();
    },
  );

  it("prunes and leaves a top link with a malformed href as it is", async () => {
    feed(
      'data-next-prune="3" data-next-back="1"',
      '<div data-next-zone="list-less"><a href="https://[::1" ' +
        'data-next-target="list,list-less" data-next-merge="prepend">Less</a></div>',
    );
    const errors = vi.fn();
    window.addEventListener("error", errors, { signal: controller.signal });
    const h = harness();
    h.scan();
    await landed(h);
    expect(errors).not.toHaveBeenCalled();
    expect(rows()).toEqual([
      ["c", "2"],
      ["d", "2"],
    ]);
    expect(less().getAttribute("href")).toBe("https://[::1");
  });

  it("prunes whole batches from the top, keeps the viewport, and re-arms the top link", async () => {
    const list = feed('data-next-prune="3" data-next-back="1"', LESS);
    const h = harness();
    h.scan();
    vi.spyOn(list, "getBoundingClientRect")
      .mockReturnValueOnce(rect(0, 500))
      .mockReturnValueOnce(rect(0, 440));
    const removed = vi.fn();
    list.firstElementChild!.addEventListener("next:removed", removed);
    await landed(h);
    expect(rows()).toEqual([
      ["c", "2"],
      ["d", "2"],
    ]);
    expect(scroll).toHaveBeenCalledWith(0, -60);
    expect(removed).toHaveBeenCalledTimes(1);
    expect(h.amended).toEqual([]);
    expect(less().getAttribute("href")).toBe(`${location.origin}/list/?q=1&page=1`);
  });

  it("shows the hidden top link of a list that started at its first window", async () => {
    feed(
      'data-next-prune="3" data-next-back="1"',
      '<div data-next-zone="list-less"><div data-next-key="list-less">Start' +
        '<a href="/list/?q=1&page=1" data-next-key="list-less" ' +
        'data-next-target="list,list-less" data-next-merge="prepend" hidden>Less</a>' +
        "</div></div>",
    );
    const h = harness();
    h.scan();
    await landed(h);
    const top = document.querySelector('[data-next-zone="list-less"]')!;
    const link = top.querySelector("a")!;
    expect(top.children).toHaveLength(1);
    expect(top.firstElementChild).toBe(link);
    expect(link.hidden).toBe(false);
    expect(link.getAttribute("href")).toBe(`${location.origin}/list/?q=1&page=1`);
  });

  it.each([
    ["no top link", 'data-next-prune="3"', "", null],
    [
      "a top link and no back token",
      'data-next-prune="3"',
      LESS,
      "/list/?q=1&page=1&_restore=page",
    ],
    [
      "a top link and a back token",
      'data-next-prune="3" data-next-back="1"',
      LESS,
      `${location.origin}/list/?q=1&page=1`,
    ],
  ])("prunes the oldest batch of a list with %s", async (_name, attrs, after, href) => {
    feed(attrs, after);
    const h = harness();
    h.scan();
    await landed(h);
    expect(rows()).toEqual([
      ["c", "2"],
      ["d", "2"],
    ]);
    expect(scroll).toHaveBeenCalledTimes(1);
    const top = document.querySelector('[data-next-zone="list-less"] a');
    expect(top?.getAttribute("href") ?? null).toBe(href);
  });

  it("gives a landed batch its back token, not the one of the link it mounts", async () => {
    feed('data-next-prune="3" data-next-back="1"', LESS);
    const h = harness();
    h.scan();
    await h.page(more(), () => {
      append("c", "d");
      document.querySelector('[data-next-zone="list-more"]')!.innerHTML =
        '<a href="/list/?q=1&page=3" data-next-target="list,list-more" ' +
        'data-next-back="2" data-next-prune="3">More</a>';
      h.scan();
      return none("ok");
    });
    expect(rows()).toEqual([
      ["c", "2"],
      ["d", "2"],
    ]);
    expect(less().getAttribute("href")).toBe(`${location.origin}/list/?q=1&page=1`);
  });

  it("settles a batch by the link as pressed when the answer morphs it in place", async () => {
    feed('data-next-prune="3" data-next-back="1" data-next-url="replace"', LESS);
    const h = harness();
    h.scan();
    const link = more();
    await h.page(link, () => {
      append("c", "d");
      link.setAttribute("href", "/list/?q=1&page=3");
      link.setAttribute("data-next-back", "2");
      link.setAttribute("data-next-prune", "9");
      link.removeAttribute("data-next-url");
      h.scan();
      return none("ok");
    });
    expect(rows()).toEqual([
      ["c", "2"],
      ["d", "2"],
    ]);
    expect(h.amended).toEqual([
      [resolved("/list/?q=1&page=2&_restore=page"), "replace"],
    ]);
    expect(less().getAttribute("href")).toBe(`${location.origin}/list/?q=1&page=1`);
  });

  it("re-arms the top link with the token that prepended the first kept batch", async () => {
    document.body.innerHTML =
      '<div data-next-zone="list-less"><a href="/list/?cursor=up" ' +
      'data-next-param="cursor" data-next-target="list,list-less">Less</a></div>' +
      '<ul data-next-zone="list"><li>c</li><li>d</li></ul>' +
      '<div data-next-zone="list-more"><a href="/list/?cursor=down" ' +
      'data-next-param="cursor" data-next-target="list,list-more" ' +
      'data-next-back="mid" data-next-prune="4">More</a></div>';
    const h = harness();
    h.scan();
    await h.page(less(), () => {
      prepend("a", "b");
      return none("ok");
    });
    less().setAttribute("href", "/list/?cursor=upper");
    await h.page(more(), answering("ok", "e", "f"));
    expect(rows()).toEqual([
      ["c", "1"],
      ["d", "1"],
      ["e", "3"],
      ["f", "3"],
    ]);
    expect(less().getAttribute("href")).toBe(`${location.origin}/list/?cursor=up`);
  });

  it("prunes nothing within the limit or when one batch holds every row", async () => {
    feed('data-next-prune="10"');
    const first = harness();
    first.scan();
    await landed(first);
    expect(rows()).toHaveLength(4);
    document.body.innerHTML =
      '<ul data-next-zone="list"><li data-next-batch="2">a</li>' +
      '<li data-next-batch="2">b</li><li data-next-batch="2">c</li></ul>' +
      '<div data-next-zone="list-more">' +
      '<a href="/list/?page=3" data-next-target="list,list-more" data-next-prune="1">x</a>' +
      "</div>";
    const second = harness();
    second.scan();
    await second.page(more());
    expect(rows()).toHaveLength(3);
    expect(scroll).not.toHaveBeenCalled();
  });

  it("loads a failed sentinel again after one, two and four seconds, then gives up", async () => {
    feed('data-next-defer="visible" data-next-url="replace"');
    const h = harness();
    h.scan();
    const clicks = vi.fn();
    more().addEventListener("click", clicks);
    const failing = answering("error");
    const done = h.page(more(), failing, failing, failing, failing);
    await vi.advanceTimersByTimeAsync(999);
    expect(h.fetched).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(h.fetched).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.fetched).toHaveLength(3);
    await vi.advanceTimersByTimeAsync(3999);
    expect(h.fetched).toHaveLength(3);
    await vi.advanceTimersByTimeAsync(1);
    expect(h.fetched).toHaveLength(4);
    expect((await done).status).toBe("error");
    await vi.advanceTimersByTimeAsync(60_000);
    expect(h.fetched).toHaveLength(4);
    expect(new Set(h.fetched).size).toBe(1);
    expect(clicks).not.toHaveBeenCalled();
    expect(h.amended).toEqual([]);
  });

  it("loads a failed sentinel again only once the overload window closes", async () => {
    feed('data-next-defer="visible" data-next-url="replace"');
    const h = harness();
    h.scan();
    overload = 10_000;
    try {
      const done = h.page(more(), answering("error"), answering("ok", "c", "d"));
      await vi.advanceTimersByTimeAsync(9_999);
      expect(h.fetched).toHaveLength(1);
      await vi.advanceTimersByTimeAsync(1);
      expect((await done).status).toBe("ok");
      expect(h.fetched).toHaveLength(2);
    } finally {
      overload = 0;
    }
  });

  it("settles the batch a retry lands and retries no further", async () => {
    feed('data-next-defer="visible" data-next-url="replace"');
    const h = harness();
    h.scan();
    const done = h.page(more(), answering("error"), answering("ok", "c", "d"));
    await vi.advanceTimersByTimeAsync(1000);
    expect((await done).status).toBe("ok");
    expect(rows()[3]).toEqual(["d", "2"]);
    expect(h.amended).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(h.fetched).toHaveLength(2);
  });

  it("loads again neither a manual link nor a sentinel that left the page", async () => {
    feed('data-next-url="replace"');
    const h = harness();
    h.scan();
    const link = more();
    expect((await landed(h, "error")).status).toBe("error");
    await vi.advanceTimersByTimeAsync(60_000);
    expect(h.fetched).toHaveLength(1);
    link.setAttribute("data-next-defer", "visible");
    const done = h.page(link, answering("error"));
    await vi.advanceTimersByTimeAsync(0);
    link.remove();
    await vi.advanceTimersByTimeAsync(60_000);
    expect((await done).status).toBe("error");
    expect(h.fetched).toHaveLength(2);
  });

  it("leaves a pending retry to the newer load of the same link", async () => {
    feed('data-next-defer="visible" data-next-url="replace"');
    const h = harness();
    h.scan();
    const first = h.page(more(), answering("error"));
    await vi.advanceTimersByTimeAsync(500);
    expect((await landed(h)).status).toBe("ok");
    await vi.advanceTimersByTimeAsync(60_000);
    expect((await first).status).toBe("error");
    expect(h.fetched).toHaveLength(2);
    expect(rows().map(([name]) => name)).toEqual(["a", "b", "c", "d"]);
  });

  it("retries a sentinel of the page while a layer loads a list of that name", async () => {
    feed('data-next-defer="visible" data-next-url="replace"');
    document.body.insertAdjacentHTML(
      "beforeend",
      `<dialog data-next-dialog="layer:1">${document.body.innerHTML}</dialog>`,
    );
    const h = harness();
    h.scan();
    const [page, layer] = document.querySelectorAll('[data-next-zone="list-more"] a');
    const failed = h.page(page!, answering("error"));
    await vi.advanceTimersByTimeAsync(0);
    await h.page(layer!, () => none("ok"));
    await vi.advanceTimersByTimeAsync(60_000);
    expect((await failed).status).toBe("ok");
    const senders = h.fetched.map(({ from }) => (from === page ? "page" : "layer"));
    expect(senders).toEqual(["page", "layer", "page"]);
  });

  it("stamps the rows a top link prepends without touching the address", async () => {
    document.body.innerHTML =
      '<ul data-next-zone="list"><li data-next-batch="7">c</li></ul>' +
      '<div data-next-zone="list-less"><a href="/list/?page=2" ' +
      'data-next-target="list,list-less" data-next-url="replace" data-next-prune="1">' +
      "Less</a></div>";
    const h = harness();
    h.scan();
    await h.page(less(), () => {
      prepend("b");
      return none("ok");
    });
    expect(rows()).toEqual([
      ["b", "1"],
      ["c", "7"],
    ]);
    expect(h.amended).toEqual([]);
  });

  it("stamps the rows a top link prepends into a list that holds no batch", async () => {
    document.body.innerHTML =
      '<ul data-next-zone="list"></ul><div data-next-zone="list-less">' +
      '<a href="/list/?page=2" data-next-target="list,list-less">Less</a></div>';
    const h = harness();
    await h.page(less(), () => {
      prepend("b");
      return none("ok");
    });
    expect(rows()).toEqual([["b", "1"]]);
  });

  it("leaves a dropped request and one for a list that is gone alone", async () => {
    feed('data-next-url="replace"');
    const h = harness();
    h.scan();
    await h.page(more(), answering("dropped", "c"));
    expect(rows()[2]).toEqual(["c", null]);
    const link = more();
    document.querySelector("ul")!.remove();
    expect((await h.page(link)).status).toBe("ok");
    expect(h.amended).toEqual([]);
  });

  it("stamps and prunes for a link that prunes without writing the address", async () => {
    feed('data-next-prune="2"');
    const h = harness();
    h.scan();
    expect(rows()[0]).toEqual(["a", "1"]);
    await landed(h);
    expect(rows()).toEqual([
      ["c", "2"],
      ["d", "2"],
    ]);
    expect(h.amended).toEqual([]);
  });

  it("stops a pending retry when the runtime resets", async () => {
    feed('data-next-defer="visible" data-next-url="replace"');
    const h = harness();
    h.scan();
    const done = h.page(more(), answering("error"));
    await vi.advanceTimersByTimeAsync(0);
    controller.abort();
    await vi.advanceTimersByTimeAsync(60_000);
    expect((await done).status).toBe("error");
    expect(h.fetched).toHaveLength(1);
  });

  it("settles the winning load when a second press supersedes the first", async () => {
    history.replaceState(null, "", "/list/");
    feed('data-next-url="replace"');
    const amended: [string, string][] = [];
    const answers: ((response: Response) => void)[] = [];
    const resolveZone = (name: string, root: ParentNode): Element | null =>
      root.querySelector(`[data-next-zone="${name}"]`);
    const wire = new PlainWire({
      fetch: (_url, init) =>
        new Promise((resolve, reject) => {
          answers.push(resolve);
          init.signal?.addEventListener("abort", () =>
            reject(new DOMException("aborted", "AbortError")),
          );
        }),
      dispatch: () => undefined,
      onEnvelope: (raw) => {
        append("c", "d");
        return Promise.resolve({
          envelope: { ...(raw as object), assets: [], form: null } as never,
          ok: true,
          nodes: [],
        });
      },
      csrf: { current: () => undefined, ensure: () => Promise.resolve(undefined) },
      layers: () => basePageOnly({ resolveZone }),
    });
    let served: Handlers["page"] | undefined;
    createMore(
      {
        partial: {
          fetch: (request: PageRequest) => wire.fetch(request),
          layers: { resolveZone },
          onMount: () => () => undefined,
        } as unknown as MoreHost["partial"],
        serve: ((_name: string, handler: Handlers["page"]) => {
          served = handler;
        }) as MoreHost["serve"],
        amend: (href, action) => void amended.push([href, action]),
        backoff: (url, attempt) => wire.backoff(url, attempt),
      },
      { signal: controller.signal },
    );
    const request = {
      url: resolved("/list/?page=2"),
      zone: "list,list-more",
      from: more(),
    };
    const first = served!(more(), request);
    const second = served!(more(), request);
    await vi.advanceTimersByTimeAsync(0);
    answers.at(-1)?.(
      new Response('{"version":"","ops":[]}', {
        headers: { "content-type": CONTENT_TYPE },
      }),
    );
    const outcomes = await Promise.all([first, second]);
    wire._reset();
    expect(outcomes.map((outcome) => outcome.status)).toEqual(["dropped", "ok"]);
    expect(amended).toEqual([[resolved("/list/?page=2&_restore=page"), "replace"]]);
    expect(rows().map(([, batch]) => batch)).toEqual(["1", "1", "1", "1"]);
  });
});

describe("a list on the page and one of the same name in a layer", () => {
  let runtime: Runtime;
  let sheet: string;
  // Holds the next page of the base page back while it is pending.
  let gate: Promise<void> | undefined;

  const LESS =
    '<div data-next-zone="list-less"><a href="/list/?page=9" ' +
    'data-next-target="list,list-less">Less</a></div>';

  function pager(limit: number): string {
    return (
      '<ul data-next-zone="list"><li data-next-key="1">1</li></ul>' +
      '<div data-next-zone="list-more"><a href="/list/?page=2" data-next-back="1" ' +
      'data-next-target="list,list-more" data-next-merge="append" ' +
      `data-next-prune="${limit}">More</a></div>`
    );
  }

  beforeEach(() => {
    sheet = "";
    gate = undefined;
    runtime = createPartial({
      ...chunkModules,
      dispatch: () => undefined,
      mergeContext: () => undefined,
    });
    runtime.partial._configure({
      document,
      navigate: () => undefined,
      dialog: { open: () => () => undefined },
      fetch: async (url) => {
        const next = new URL(url).searchParams.has("page");
        const op = next
          ? {
              op: "append",
              target: { zone: "list" },
              html: '<li data-next-key="2">2</li>',
            }
          : {
              op: "morph",
              target: { zone: "sheet" },
              html: `<div data-next-zone="sheet">${sheet}</div>`,
            };
        if (next) await gate;
        const response = new Response(
          JSON.stringify({ version: "", ops: [op], assets: [], form: null }),
          { headers: { "content-type": CONTENT_TYPE } },
        );
        Object.defineProperty(response, "url", { value: url });
        return response;
      },
    });
    createMore(runtime.kernel, { signal: controller.signal });
  });

  afterEach(() => {
    runtime.partial._reset();
    history.replaceState(null, "", "/");
  });

  function show(page: string, layer: string): void {
    document.body.innerHTML = `<main>${page}</main>`;
    runtime.partial.ready();
    sheet = layer;
  }

  const open = () => runtime.partial.layers.open(null, "/item/1/", "sheet");
  const press = (root: string): void =>
    document
      .querySelector<HTMLElement>(`${root} [data-next-zone="list-more"] a`)!
      .click();
  const less = (root: string) =>
    document
      .querySelector(`${root} [data-next-zone="list-less"] a`)
      ?.getAttribute("href");

  it.each([
    ["without a top link", "", undefined],
    ["with a top link", LESS, `${location.origin}/list/?page=1`],
  ])(
    "leaves the top link of the page alone as a layer %s prunes",
    async (_name, own, href) => {
      show(LESS + pager(1), own + pager(1));
      await open();
      press("dialog");
      await vi.advanceTimersByTimeAsync(0);
      expect(document.querySelector("dialog ul")!.textContent).toBe("2");
      expect(less("dialog")).toBe(href);
      expect(less("main")).toBe("/list/?page=9");
    },
  );

  it("stamps the batch of the page that lands once the layer is open", async () => {
    show(pager(9), pager(9));
    let land!: () => void;
    gate = new Promise((resolve) => (land = resolve));
    press("main");
    await open();
    land();
    await vi.advanceTimersByTimeAsync(0);
    const rows = [...document.querySelectorAll("main li")];
    expect(rows.map((row) => row.textContent)).toEqual(["1", "2"]);
    expect(rows.map((row) => row.hasAttribute("data-next-batch"))).toEqual([
      true,
      true,
    ]);
    expect(document.querySelectorAll("dialog li")).toHaveLength(1);
  });
});
