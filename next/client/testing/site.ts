// The server of a small site for the random sequences. Every zone it renders carries a mark
// that tells when it was rendered and for which request, which a suite reads off the page.

import { zoneHtml } from "../test-doubles";

/** What a render answers, a request by its kind and number or a push. */
export interface Render {
  kind: "quiet" | "ask" | "rows" | "act" | "part" | "page" | "push";
  serial: number;
  path: string;
  q: string;
  // The zones whose component is still to come, by the id its content streams under.
  loading?: Readonly<Record<string, string>>;
}

/** The mark of a zone on the page. */
export interface Shown extends Render {
  tick: number;
}

/** The zones with a mark, one inside the wall and one in the node it keeps among them. */
export const NAMES = ["side", "list", "wall", "inner", "cart", "kept", "deep"] as const;

/** The last page of the list. */
export const LAST = 6;

/** What a component shows until its content has streamed in. */
export const WAIT = "wait";

/** How the site renders its component and its list. */
export interface Markup {
  mode: "load" | "manual";
  component: string;
  list: string;
}

export class Site {
  /** The number of the last thing that happened on the server. */
  tick = 1;
  readonly #markup: Markup;
  #ids = 0;

  constructor(markup: Markup) {
    this.#markup = markup;
  }

  zone(name: string, of: Render): string {
    const attrs = name === "list" ? this.#markup.list : "";
    const id = of.loading?.[name];
    const box =
      id === undefined
        ? ""
        : `<div id="${id}" data-next-boundary="${id}" data-next-state="loading">${WAIT}</div>`;
    return zoneHtml(name, this.#inside(name, of) + box, attrs);
  }

  op(name: string, of: Render, op = "morph") {
    return { op, target: { zone: name }, html: this.zone(name, of) };
  }

  /** The ops of an answer that names zones, a list going with its link and the wall alone. */
  ops(asked: readonly string[], of: Render): unknown[] {
    const inside = asked.includes("wall") ? ["inner", "kept"] : [];
    const names = asked.filter((name) => !inside.includes(name));
    return names.flatMap((name) => {
      const op = this.op(name, of);
      if (name !== "list" || names.includes("list-more")) return op;
      const target = { zone: "list-more", list: "list" };
      return [op, { ...this.op("list-more", of), target }];
    });
  }

  main(of: Render): string {
    const zones = ["list", "list-more", "wall"].map((name) => this.zone(name, of));
    return `${zones.join("")}<div data-next-persist="w">${this.zone("cart", of)}</div>`;
  }

  page(of: Render) {
    const html = `<main>${this.main(of)}</main>`;
    const href = of.path + (of.q && `?q=${of.q}`);
    return {
      layouts: [["L1", "D1", null]],
      ops: [
        { op: "morph", target: { slot: "L1" }, html },
        this.op("side", of),
        { op: "url", action: "push", href },
      ],
    };
  }

  /** One more page of the list, with the link to the page after it. */
  rows(page: number, of: Render): unknown[] {
    const append = { op: "append", dedupe: "key" };
    return [
      { ...append, target: { zone: "list" }, html: `<p>${page}</p>` },
      { ...append, target: { zone: "list-more" }, html: this.#more(page + 1, of) },
    ];
  }

  #inside(name: string, of: Render): string {
    if (name === "list-more") return this.#more(2, of);
    const mark =
      `<i class="mark" data-tick="${this.tick}" data-kind="${of.kind}" ` +
      `data-serial="${of.serial}" data-path="${of.path}" data-q="${of.q}"></i>`;
    if (name === "list") return `${mark}<p>1</p>`;
    if (name !== "wall") return mark;
    // Rows ahead of the zones inside come and go from one render to the next.
    const rows = "<div>row</div>".repeat(this.tick % 3);
    const kept = `<div id="keep" data-next-keep>${this.zone("kept", of)}</div>`;
    return mark + rows + this.zone("inner", of) + this.#component(of) + kept;
  }

  #component({ path }: Render): string {
    const id = `c${(this.#ids += 1)}`;
    const { component, mode } = this.#markup;
    return (
      `<div id="${id}" data-next-boundary="${id}" data-next-asks="${path}" ` +
      `data-next-token="t${id}" data-next-defer="${mode}" data-next-state="idle" ` +
      `${component}><button data-next-fetch>Load</button></div>`
    );
  }

  // The link spells no path, so the page it is on tells where it goes.
  #more(page: number, { q }: Render): string {
    const key = 'data-next-key="list-more"';
    if (page > LAST) return `<div ${key}></div>`;
    const href = `?${q && `q=${q}&`}page=${page}`;
    return (
      `<a ${key} href="${href}" data-next-target="list,list-more" ` +
      'data-next-merge="append">More</a>'
    );
  }
}

/** The marks of a zone on the page, those of a layer included. */
export const marksOf = (name: string, within = ""): Shown[] =>
  Array.from(
    document.querySelectorAll<HTMLElement>(`${within}[data-next-zone="${name}"]>.mark`),
    ({ dataset }) => ({
      kind: dataset.kind as Render["kind"],
      serial: Number(dataset.serial),
      tick: Number(dataset.tick),
      path: dataset.path!,
      q: dataset.q!,
    }),
  );
