// History writes and the next:navigated event. A layer pushes its URL when it opens,
// so Back closes it while the body loads, and the push is announced once the body
// envelope is applied. All writes inside one commit produce a single event.

import { defaultHistory } from "./adapters";
import type { HistoryAdapter } from "./apply";
import { normTitle } from "./head";
import { ORIGIN_FIELD, absolute, currentUrl, entry, fire, uid } from "./protocol";
import type { PageUrl, PartialError } from "./protocol";

export type NavigationAction = "push" | "replace" | "pop" | "none";

/** The current URL, path and title, as Next.navigation.current() returns them. */
export interface NavigationState {
  url: string;
  path: string;
  title: string;
}

/** The next:navigated detail. A change of the title alone has the action none. */
export interface NavigatedDetail extends NavigationState {
  action: NavigationAction;
}

/** One history write, from a url op or a layer open. */
export interface Intent {
  href: PageUrl;
  action: "push" | "replace";
}

/** The history writes of one envelope, announced together by end. */
export interface Commit {
  /** Include the held push of owner, the page the envelope was fetched for. */
  claim(owner: string | undefined): void;
  write(intent: Intent): void;
  /** Announce the change the commit made, if any. */
  end(): void;
}

export interface Navigation {
  current(): NavigationState;
  /**
   * Push href now and defer its announcement until an envelope for owner is applied.
   *
   * The returned cancel drops the hold and, while the URL is still owner, replaces it
   * with the previous URL. Neither write is announced. A push the browser refuses
   * holds nothing and returns undefined.
   */
  hold(owner: string, href: PageUrl, onCommit: () => void): (() => void) | undefined;
  begin(): Commit;
  /** A HistoryAdapter whose writes are announced like any other. */
  asHistory(): HistoryAdapter;
  /** Write the address of the page on screen, which no page view announces. */
  amend(href: PageUrl, action: Intent["action"]): void;
  /**
   * Run the popstate handling in during, then announce the change as a pop.
   *
   * during answers the page on screen, undefined for the last announced one. A bar
   * on another page reloads unannounced, since nothing restores a history entry. A
   * pop the answerer takes is announced by the commit that claims its page.
   */
  popped(during: () => string | undefined): void;
  /** The path a taken pop leaves, its page on screen until the answer lands. */
  left(): string | undefined;
}

/** The page a popstate lands on and what to do once the navigation has recorded it. */
export type Answer = [path: string, then: () => void];

export interface NavigationDeps {
  dispatch: (event: string, detail: Record<string, unknown>) => void;
  document?: Document;
  history?: HistoryAdapter;
  // The full reload a Back or Forward onto unrendered content falls back to.
  reload: () => void;
  answer?: () => Answer | undefined;
  // The address of the page an element is on. Absent, it is the one in the address bar.
  pageUrl?: (el: Element) => string;
}

interface Move {
  action?: NavigationAction;
  from: NavigationState;
}

export function createNavigation(deps: NavigationDeps): Navigation {
  const doc = deps.document ?? document;
  const history = deps.history ?? defaultHistory();
  const { reload, pageUrl = () => currentUrl(doc) } = deps;
  const held = new Map<
    string,
    { from: NavigationState; back: PageUrl; onCommit: () => void }
  >();
  // The path last announced. A popstate is measured from it, since the browser has
  // already changed the location.
  let known = currentUrl(doc);
  // The path last written or announced, ahead of known inside an open commit.
  let here = known;
  // Whether the runtime wrote history, the only content a Back cannot restore.
  let wrote = false;
  let open: Move | undefined;
  let taken: { owner: string; from: NavigationState } | undefined;

  function current(): NavigationState {
    return {
      url: doc.location.href,
      path: currentUrl(doc),
      title: normTitle(doc.title),
    };
  }

  // A pushState that throws (a browser rate limit) loses the entry and is reported.
  function record(intent: Intent, kind = "nav"): boolean {
    try {
      const from = currentUrl(doc);
      history[intent.action](intent.href, entry(kind, uid()));
      here = currentUrl(doc);
      // The server renders the page at the origin a form posts, so a form that rendered
      // at the address its page leaves takes the new query, as a live filter moves it.
      // The bar shows one page, so a form of any other one keeps its origin.
      if (from.split("?")[0] === here.split("?")[0])
        for (const field of doc.getElementsByName(
          ORIGIN_FIELD,
        ) as NodeListOf<HTMLInputElement>)
          if (field.value === from && pageUrl(field) === here) field.value = here;
      wrote = true;
      return true;
    } catch (error) {
      fire(doc, deps.dispatch, "partial:error", {
        kind: "op",
        op: "url",
        error,
      } satisfies PartialError);
      return false;
    }
  }

  // A push or a pop anywhere in the commit names it, even when a replace follows.
  function moved(move: Move, action: NavigationAction): void {
    move.action =
      move.action === "push" || move.action === "pop" ? move.action : action;
  }

  function frame(preset: Move): Commit {
    const nested = open !== undefined;
    const move = open ?? preset;
    open = move;
    return {
      claim(owner) {
        if (owner === undefined) return;
        if (taken?.owner === owner) {
          move.from = taken.from;
          move.action = "pop";
          taken = undefined;
          return;
        }
        const entry = held.get(owner);
        if (entry === undefined) return;
        held.delete(owner);
        // The URL changed with the held push, so start from the state saved before it.
        move.from = entry.from;
        moved(move, "push");
        entry.onCommit();
      },
      write(intent) {
        if (record(intent)) moved(move, intent.action);
      },
      end() {
        if (nested) return;
        open = undefined;
        const from = move.from;
        const to = current();
        known = to.path;
        here = known;
        const urlChanged = to.path !== from.path;
        if (urlChanged) taken = undefined;
        if (!urlChanged && to.title === from.title) return;
        fire(doc, deps.dispatch, "next:navigated", {
          ...to,
          action: urlChanged ? (move.action ?? "push") : "none",
        } satisfies NavigatedDetail);
      },
    };
  }

  // Write and announce now, or add the write to the commit that is already open.
  function write(href: PageUrl, action: Intent["action"]): void {
    const commit = frame({ from: current() });
    commit.write({ href, action });
    commit.end();
  }

  return {
    current,
    left: () => taken?.from.path,
    hold(owner, href, onCommit) {
      // The fragment too, so a revert lands on the anchor the page was scrolled to.
      const entry = {
        from: current(),
        back: absolute(new URL(doc.URL)),
        onCommit,
      };
      if (!record({ href, action: "push" }, "layer")) return;
      held.set(owner, entry);
      return () => {
        if (held.get(owner) !== entry) return;
        held.delete(owner);
        if (currentUrl(doc) !== owner) return;
        record({ href: entry.back, action: "replace" });
        // The push and its revert are both unannounced, so an open commit starts here.
        if (open !== undefined) open.from = current();
      };
    },
    begin: () => frame({ from: current() }),
    asHistory: () => ({
      push: (href) => write(href, "push"),
      replace: (href) => write(href, "replace"),
    }),
    amend(href, action) {
      if (!record({ href, action })) return;
      if (open === undefined) known = here;
      else if (open.action === undefined) open.from = current();
    },
    popped(during) {
      const move: Move = { action: "pop", from: { ...current(), path: known } };
      const commit = frame(move);
      taken = undefined;
      let own: string | undefined;
      let answered: string | undefined;
      let then: (() => void) | undefined;
      try {
        own = during();
        if (own === undefined) [answered, then] = deps.answer?.() ?? [];
        else answered = own;
      } finally {
        const shown = answered ?? here;
        if (open === move && own === undefined && answered === currentUrl(doc)) {
          open = undefined;
          taken = { owner: answered, from: move.from };
        } else if (shown === currentUrl(doc) || (!wrote && answered === undefined)) {
          // With no write and no layer, the entry is the page's own, made by its scripts.
          commit.end();
        } else {
          // The reload drops the page, so an open commit goes with it.
          open = undefined;
          reload();
        }
      }
      // The answerer acts only now, with the commit it left open already put away.
      then?.();
    },
  };
}
