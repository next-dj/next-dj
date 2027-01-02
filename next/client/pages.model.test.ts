import { afterEach, expect, it } from "vitest";
import { defaultHistory } from "./adapters";
import type { Pages } from "./pages";
import type { PageUrl } from "./protocol";
import { entryOf } from "./protocol";
import { pagesOf, resolved } from "./test-doubles";
import { diceOf, playSeeds } from "./testing/random";
import type { Dice, Played } from "./testing/random";
import { jumpTo, traverse } from "./testing/session";

const { body } = document;

const WEIGHTS = {
  visit: 12,
  under: 3,
  filter: 10,
  batch: 6,
  script: 8,
  fragment: 6,
  open: 10,
  late: 5,
  step: 12,
  close: 8,
  go: 30,
  reload: 2,
  leave: 2,
  answer: 20,
};
type Event = keyof typeof WEIGHTS;

// What one page on screen shows.
interface Content {
  el?: Element;
  // The address it was rendered for, its title as well, none while its body is to come.
  title: string | undefined;
  // That address, and those its script has given it since, showing what belongs there.
  at: Set<string>;
  listed: boolean;
  // What a Back is bringing in its place.
  coming?: Pick<Content, "at"> & { title: string };
}

const addressOf = (url: string): string => {
  const { pathname, search } = new URL(url, location.href);
  return pathname + search;
};
const answerAt = (url: string) => {
  const title = addressOf(url);
  return { title, at: new Set([title]) };
};

// A visitor at random over a server that answers every address with what belongs there and
// nowhere else, titled by it. A script of a page shows what belongs to each address it
// writes by itself, until the next answer. An entry without a name changes nothing until
// the runtime has moved an address or brought another page, and then it is a fragment or
// loads its document.
class Visitor {
  readonly log: string[] = [];
  readonly wrong = new Set<string>();
  readonly #dice: Dice;
  readonly #screen: [Content, ...Content[]];
  #pages: Pages;
  #stop: () => void;
  #serial = 0;
  // The place of the entry under the bar among those this visitor made, and the first one
  // of the document, as the browser loads what is behind it without a popstate.
  #at = 0;
  #first = 0;
  #last = 0;
  // Whether the page has a router, without which a link loads its document.
  readonly #routed: boolean;
  // Whether the document shows another page or address than it was loaded with, whether a
  // script wrote one that nobody has read, and the loads of an entry without a name.
  #changed = false;
  #unread = false;
  #loads = 0;

  constructor(seed: number) {
    this.#dice = diceOf(seed);
    this.#routed = this.#dice.chance(0.8);
    this.#screen = [{ title: "/p0/", at: new Set(), listed: true }];
    history.pushState(null, "", "/p0/");
    [this.#pages, this.#stop] = this.#load();
  }

  async play(): Promise<Played> {
    for (let step = 0; step < 24 && !this.wrong.size; step += 1) {
      await this.#act(this.#dice.draw(WEIGHTS));
      this.#check();
    }
    this.#finish();
    this.#stop();
    return { wrong: [...this.wrong], log: this.log };
  }

  // The runtime of a document the browser has just loaded.
  #load(): [Pages, () => void] {
    for (const { el } of this.#screen) el?.remove();
    const made = { ...answerAt(location.href), listed: true };
    this.#screen.splice(0, this.#screen.length, made);
    document.title = made.title;
    this.#changed = this.#unread = false;
    const port = defaultHistory();
    const pages = pagesOf({
      history: {
        ...port,
        push: (state, url) => {
          port.push(state, url);
          this.#pushed();
          this.#changed = true;
        },
        replace: (state, url) => {
          this.#changed ||= url !== location.href;
          port.replace(state, url);
        },
      },
      dismiss: (el) => this.#close(el),
      step: (el, url) => {
        if (url) this.#of(el).coming = answerAt(url);
        else delete this.#of(el).coming;
      },
      pop: () => {
        if (!this.#routed) return this.#reload();
        this.#changed = true;
        this.#screen[0].coming = answerAt(this.#pages.base(true).url);
      },
      hop: () => {
        delete this.#screen[0].coming;
      },
      reload: () => {
        this.#loads += 1;
        this.#reload();
      },
    });
    if (this.#routed) pages.name();
    return [pages, pages.install()];
  }

  #reload(): void {
    this.#stop();
    [this.#pages, this.#stop] = this.#load();
  }

  #pushed(): void {
    this.#last = this.#at += 1;
  }

  #of(el: Element): Content {
    return this.#screen.find((one) => one.el === el)!;
  }

  #close(el: Element): void {
    this.#screen.splice(this.#screen.indexOf(this.#of(el)), 1);
    el.remove();
    this.#pages.close(el);
  }

  #top(): Content {
    return this.#screen.at(-1)!;
  }

  // The page whose entry the bar shows, or the one that gives way to it.
  #barred(): Content {
    return [...this.#screen].reverse().find(({ listed }) => listed)!;
  }

  // An answer shows one address, and its page is told of it in one commit.
  #land(
    content: Content,
    address: string,
    land: (url: PageUrl) => void,
    at = new Set([address]),
  ): void {
    const end = this.#pages.begin();
    land(resolved(address));
    Object.assign(content, { title: address, at });
    this.#pages.head({ title: address }, content.el ?? body);
    end();
  }

  // Go to another entry of the document, one without a name as its rule says.
  async #go(go: () => Promise<void>): Promise<void> {
    const [changed, unread, loads] = [this.#changed, this.#unread, this.#loads];
    const shown = [addressOf(location.href)];
    if (!unread)
      for (const { el, listed } of this.#screen)
        if (listed) shown.push(this.#pages.pathFor(el ?? body));
    let bare = false;
    addEventListener("popstate", () => (bare = !entryOf(history.state)), {
      capture: true,
      once: true,
    });
    await go();
    this.#unread = false;
    const bar = addressOf(location.href);
    const loaded = this.#loads > loads;
    // Nobody has told the runtime of the address ahead of this one where it is unread.
    if (
      loaded !== (bare && changed && !shown.includes(bar)) &&
      !(unread && changed && bare)
    )
      this.wrong.add(`${bar} is ${loaded ? "loaded" : "not loaded"}`);
    if (!bare || changed) return;
    const page = this.#barred();
    (page.coming ?? page).at.add(bar);
  }

  #open(id: number): Content {
    const el = document.createElement("dialog");
    el.setAttribute("data-next-dialog", `layer:${id}`);
    body.append(el);
    const address = `/l${id}/`;
    const listed = this.#dice.chance(0.8);
    const content: Content = { el, title: undefined, at: new Set([address]), listed };
    this.#screen.push(content);
    this.#pages.open(el, resolved(address), !listed);
    return content;
  }

  async #act(event: Event): Promise<void> {
    const id = (this.#serial += 1);
    const pages = this.#pages;
    if (!["script", "fragment", "go"].includes(event)) this.#unread = false;
    const [base] = this.#screen;
    const any = this.#dice.pick(this.#screen.filter(({ title }) => title));
    const move = (name: string, action: "push" | "replace", quiet?: boolean): void => {
      const [path] = pages.pathFor(any.el ?? body).split("?");
      this.#land(any, `${path}?${name}=${id}`, (url) =>
        pages.move(any.el ?? body, url, action, quiet),
      );
    };
    this.log.push(`${event} ${id} over ${addressOf(location.href)}`);
    if (event === "visit" && !this.#routed) {
      history.pushState(null, "", `/p${id}/`);
      this.#pushed();
      this.#first = this.#at;
      this.#reload();
    } else if (event === "visit") {
      const how = pages.over() ? "replace" : "push";
      while (this.#screen[1]) this.#close(this.#top().el!);
      delete base.coming;
      this.#land(base, `/p${id}/`, (url) => pages.land(how, url));
    } else if (event === "under") {
      if (!pages.over() || !this.#routed) return;
      delete base.coming;
      this.#land(base, `/p${id}/`, (url) => pages.land("push", url));
    } else if (event === "filter") move("q", "replace");
    else if (event === "batch") move("page", "push", true);
    else if (event === "script")
      this.#script(
        this.#dice.chance(0.8) ? `${location.pathname}?tab=${id}` : `/item${id}/`,
      );
    else if (event === "fragment") {
      this.#pushed();
      await this.#go(() => jumpTo(`#f${id}`));
    } else if (event === "open") this.#answer(this.#open(id));
    else if (event === "late") this.#open(id);
    else if (event === "step") {
      const top = this.#top();
      if (!top.el || !top.title || !top.listed || top.coming) return;
      this.#land(top, `/s${id}/`, (url) => pages.move(top.el, url, "push"));
    } else if (event === "close") {
      const { el } = this.#top();
      if (el) this.#close(el);
    } else if (event === "go") {
      const steps = this.#dice.pick([-2, -1, -1, -1, 1, 1, 2]);
      if (this.#at + steps < this.#first || this.#at + steps > this.#last) return;
      this.#at += steps;
      await this.#go(() => traverse(steps));
    } else if (event === "reload") this.#reload();
    else if (event === "leave") {
      // The entry of another document, which no traversal of this one goes to.
      this.#stop();
      history.pushState(null, "", "/elsewhere/");
      await traverse(-1);
      this.#last = this.#at;
      this.#reload();
    } else this.#answer(this.#dice.pick(this.#screen));
  }

  #script(address: string): void {
    const { title, coming, at } = this.#barred();
    if (!title || coming) return;
    const state: unknown = this.#dice.chance(0.5) ? history.state : null;
    if (this.#dice.chance(0.5)) history.replaceState(state, "", address);
    else {
      history.pushState(state, "", address);
      this.#pushed();
    }
    at.add(address);
    this.#unread = this.#dice.chance(0.5);
  }

  #answer(content: Content): void {
    const { el, title, at } = content;
    const { coming = title ? undefined : { title: [...at][0]!, at } } = content;
    if (!coming) return;
    delete content.coming;
    this.#land(
      content,
      coming.title,
      () => (el ? this.#pages.opened(el) : this.#pages.land("pop")),
      coming.at,
    );
  }

  // Every page on screen has an address of what it shows, and the bar is of the top one
  // in the history, or of what a Back brings in its place.
  #check(): void {
    const bar = addressOf(location.href);
    const page = this.#barred();
    const { at } = page.coming ?? page;
    if (!at.has(bar)) this.wrong.add(`the bar is at ${bar} over ${[...at].join()}`);
    // A read would tell the runtime of the write.
    if (this.#unread) return;
    for (const { el, at, title } of this.#screen) {
      const address = this.#pages.pathFor(el ?? body);
      if (!at.has(address))
        this.wrong.add(`${title} of ${[...at].join()} is ${address}`);
    }
    const shown = [...this.#screen].reverse().find(({ title }) => title)!;
    if (document.title !== shown.title)
      this.wrong.add(`${shown.title} has the title ${document.title}`);
  }

  // Once everything is answered and closed, the host has its address and its head.
  #finish(): void {
    this.#unread = false;
    for (const content of [...this.#screen]) this.#answer(content);
    while (this.#screen[1]) this.#close(this.#top().el!);
    this.log.push("closed");
    this.#check();
    const { url, title } = this.#pages.current();
    if (url !== location.href || title !== this.#screen[0].title)
      this.wrong.add(`the host is ${url}, ${title}`);
  }
}

afterEach(() => {
  body.innerHTML = "";
  history.replaceState(null, "", "/");
});

it("holds the bar, the pages and their heads together over random sequences", async () => {
  expect(await playSeeds(200, (seed) => new Visitor(seed).play())).toBe("");
}, 60_000);
