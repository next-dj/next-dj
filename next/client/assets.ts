// The asset loader and the version safeguard. A registry of URLs already on the page is
// the baseline an envelope manifest is a delta against, so the loaded-asset list never
// travels to the server. A version mismatch loads the page, a repeated one ever later.

import { appendTag, defaultClock } from "./adapters";
import type { Asset, AssetBridge, AssetLoad } from "./apply";
import type { Act, Leaves } from "./leave";
import { ATTR_STREAMED, assetKey, scriptNonce } from "./protocol";
import type { Fire, PartialError } from "./protocol";
import type { Clock } from "./wire";

const CSS_TIMEOUT_MS = 3000;

type Waiters = ((ok: boolean) => void)[];

/**
 * Insert a stylesheet and signal load, timeout, or error through one callback.
 *
 * A seam so a test drives the outcome without a browser resolving the stylesheet.
 */
export type LinkLoader = (
  url: string,
  nonce: string | undefined,
  done: (ok: boolean) => void,
  clock: Clock,
  timeoutMs: number,
) => void;

/** The injectable seams of createAssets, a platform one defaulting to its adapter. */
export interface AssetsDeps {
  fire: Fire;
  document?: Document;
  clock?: Clock;
  // Absent, the default inserts a real <link>.
  loadLink?: LinkLoader;
  // The owner of every leave, the one the wire and the chunks share.
  leaves: Pick<Leaves, "once" | "keeps" | "later">;
  // The bounded CSS wait, so a slow stylesheet does not block ops forever.
  cssTimeoutMs?: number;
}

/** The asset runtime a partial apply drives, backed by a per-page URL registry. */
export interface Assets {
  /** Seed the registry from the assets already present in the document. */
  seed(): void;
  /**
   * Insert missing link-verb assets, done runs once every new sheet loads or fails.
   *
   * With none missing done runs synchronously, or at the end of a running parse.
   */
  loadCss(manifest: readonly Asset[], done: () => void, zones?: string[]): void;
  /**
   * Run the missing script and module verbs after the ops, each source once per page.
   */
  loadJs(manifest: readonly Asset[]): void;
  /** The current asset version known to the client, sent on every request. */
  version(): string;
  /** Take the version the init payload names, the one the first request asserts. */
  pin(version: string): void;
  /**
   * Load the page for a server that speaks another protocol or serves another build.
   *
   * A page that still mismatches after the load reports it and loads again later.
   */
  release: () => void;
  /** Whether an envelope comes from another release than the page. */
  stale(version: string): boolean;
  /**
   * Load the page of the release an envelope came from, or report one that stays.
   *
   * asked tells an answer to the visitor, which is always reported, and load is the one of
   * its action, absent for a load the page owes. False where the loop guard keeps the page,
   * which then loads again later.
   */
  renew: AssetBridge["renew"];
  /** Harness seam, absent from the shipped bundles. */
  _reset(): void;
}

/** Build an Assets runtime over the given seams. */
export function createAssets(deps: AssetsDeps): Assets {
  const doc = deps.document ?? document;
  const clock = deps.clock ?? defaultClock();
  const loadLink = deps.loadLink ?? nativeLinkLoader(doc);
  const { leaves } = deps;
  const cssTimeout = deps.cssTimeoutMs ?? CSS_TIMEOUT_MS;
  // Every URL inserted or scanned, normalised by urlKey, the dedup key.
  const loaded = new Map<string, Waiters | null>();
  // Copied onto every dynamically inserted asset so CSP keeps allowing them.
  const nonce = scriptNonce(doc);
  let knownVersion = "";

  // The DOM reports absolute urls while a manifest carries whatever the server wrote,
  // so both sides key against baseURI (not location) to make raw strings meet.
  const urlKey = (raw: string): string => assetKey(raw, doc);

  // Detach the pending catch-up scan, undefined once the registry is complete.
  // Doubles as the "still watching the parse window" flag.
  let unwatch: (() => void) | undefined;
  // Asset phases waiting for the end of the parse, held so an instance the harness
  // discards can drop them instead of firing into a document it no longer seeds.
  const deferred: (() => void)[] = [];
  // Whether this instance has taken its one baseline scan. A delta can arrive
  // before seed(), and an unseeded registry would re-insert the whole manifest.
  let seeded = false;
  // Set while the done of a CSS phase runs on the stack of the scan that phase took.
  let scanned = false;

  function seed(): void {
    seeded = true;
    scan();
    // The bootstrap runs above the co-located asset tags, so the first scan
    // sees only a prefix of the document and a catch-up scan finishes it.
    if (doc.readyState !== "loading" || unwatch !== undefined) return;
    const onParsed = (): void => catchUp();
    doc.addEventListener("DOMContentLoaded", onParsed);
    unwatch = () => {
      doc.removeEventListener("DOMContentLoaded", onParsed);
      unwatch = undefined;
    };
  }

  // Re-seed in front of a delta, so the seed prefix is completed with a full scan. A
  // streamed page is still parsing, so its watch stays until the parse ends.
  function catchUp(): void {
    // An unseeded registry takes its one baseline scan here instead.
    if (!seeded) {
      seed();
      return;
    }
    if (unwatch === undefined || scanned) return;
    scan();
    if (doc.readyState !== "loading") unwatch();
  }

  // Hold an asset phase back until the document is fully parsed, since a delta
  // taken mid-document counts a not-yet-reached tag as missing and doubles it.
  // A `defer="load"` zone GET fires exactly in that window.
  function whenParsed(run: () => void): void {
    const parsed = (): void => {
      catchUp();
      run();
    };
    if (doc.readyState !== "loading" || doc.querySelector(`[${ATTR_STREAMED}]`)) {
      parsed();
      return;
    }
    TEST: deferred.push(parsed);
    doc.addEventListener("DOMContentLoaded", parsed, { once: true });
  }

  function scan(): void {
    for (const link of doc.querySelectorAll<HTMLLinkElement>(
      'link[rel="stylesheet"][href]',
    )) {
      claim(urlKey(link.href));
    }
    // A server-rendered module is a <script type="module" src>, so the src
    // attribute seeds it like any other script and it never mounts twice.
    for (const script of doc.querySelectorAll<HTMLScriptElement>("script[src]")) {
      claim(urlKey(script.src));
    }
    // Seed the inline bodies already materialised into the head, keyed by the
    // verb that would have inserted them, so a first zone GET does not re-run.
    for (const style of doc.querySelectorAll<HTMLStyleElement>("style")) {
      claim(inlineKey("link", style.textContent));
    }
    for (const script of doc.querySelectorAll<HTMLScriptElement>("script:not([src])")) {
      const load = script.type === "module" ? "module" : "script";
      claim(inlineKey(load, script.textContent));
    }
  }

  // Claim a dedup key for insertion, false when this page already ran it. Taken
  // before the insert, so a doubled manifest entry still inserts once.
  function claim(key: string): boolean {
    if (loaded.has(key)) return false;
    loaded.set(key, null);
    return true;
  }

  function insert(el: HTMLScriptElement | HTMLStyleElement, body?: string): void {
    if (body !== undefined) el.textContent = body;
    if (nonce !== undefined) el.nonce = nonce;
    doc.head.append(el);
  }

  function fail(message: string, zones?: string[]): void {
    deps.fire("partial:error", {
      kind: "asset",
      error: new Error(message),
      ...(zones && { zones }),
    } satisfies PartialError);
  }

  // done runs inside the parse gate with the delta, so an envelope that arrives
  // mid-parse applies its ops once the document is fully parsed.
  function loadCss(
    manifest: readonly Asset[],
    done: () => void,
    zones?: string[],
  ): void {
    whenParsed(() => {
      // Inline styles insert synchronously and never join the url delta done waits on.
      const waits: Waiters[] = [];
      const starts: (() => void)[] = [];
      for (const asset of manifest) {
        if (asset.load !== "link") continue;
        if (asset.inline !== undefined) {
          if (claim(inlineKey("link", asset.inline)))
            insert(doc.createElement("style"), asset.inline);
          continue;
        }
        // An empty url resolves to the document itself, so it would fetch the page as a
        // stylesheet and claim the key of the real asset addressing it.
        if (!asset.url) continue;
        const key = urlKey(asset.url);
        if (!loaded.has(key)) {
          const own: Waiters = [];
          loaded.set(key, own);
          starts.push(() => {
            loadLink(
              asset.url,
              nonce,
              (ok) => {
                if (loaded.get(key) === own) loaded.set(key, null);
                for (const settle of own.splice(0)) settle(ok);
              },
              clock,
              cssTimeout,
            );
          });
        }
        const waiters = loaded.get(key);
        if (waiters) waits.push(waiters);
      }
      if (waits.length === 0) {
        scanned = true;
        try {
          done();
        } finally {
          scanned = false;
        }
        return;
      }
      // A 404 or timeout on one sheet must not strand the envelope, so each
      // settles on its own and the ops run once the last one resolves.
      let pending = waits.length;
      let errored = false;
      const settle = (ok: boolean): void => {
        if (!ok) errored = true;
        pending -= 1;
        if (pending > 0) return;
        // The ops already ran, partial:error only reports the styling gap.
        if (errored) fail("a stylesheet failed", zones);
        done();
      };
      for (const waiters of waits) waiters.push(settle);
      for (const start of starts) start();
    });
  }

  // One pass in manifest order, so module and classic scripts keep the server's order.
  function loadJs(manifest: readonly Asset[]): void {
    whenParsed(() => {
      for (const asset of manifest) {
        const { load, inline, url } = asset;
        if (load !== "script" && load !== "module") continue;
        const key = inline === undefined ? url && urlKey(url) : inlineKey(load, inline);
        if (!key || !claim(key)) continue;
        const el = doc.createElement("script");
        if (load === "module") el.type = load;
        // Pinned false so a src element joins the in-order list.
        el.async = false;
        if (inline === undefined) el.src = url;
        insert(el, inline);
      }
    });
  }

  // A page whose payload names no version asserts none, as on the server.
  const stale = (version: string): boolean =>
    version !== "" && knownVersion !== "" && version !== knownVersion;

  // The page this load produces still mismatches when a stale CDN serves the old one.
  function replace(
    cause: string,
    zones?: string[],
    asked?: boolean,
    refuse?: Act["refuse"],
  ): boolean {
    const stays = leaves.keeps(cause);
    // The timer runs beside the first load as well, which an action or the visitor may stop.
    const news = leaves.later();
    // Told once per page, and to each visitor, whose action got no answer otherwise.
    if (stays && (news || asked)) fail("another release", zones);
    // An action knows whether a later one keeps the page, a load the page owes waits.
    if (refuse) return refuse(cause);
    leaves.once(cause);
    return !stays;
  }

  const exposed = {
    seed,
    loadCss,
    loadJs,
    version: () => knownVersion,
    pin: (version) => void (knownVersion = version),
    release: () => void replace("release"),
    stale,
    renew: (version, ...answer) => replace(`version ${version}`, ...answer),
  } satisfies Omit<Assets, "_reset"> as Assets;

  TEST: {
    exposed._reset = () => {
      // A discarded instance must stop watching a document it no longer seeds.
      // seeded stays set, since a rescan here would read that same document.
      unwatch?.();
      for (const parsed of deferred.splice(0)) {
        doc.removeEventListener("DOMContentLoaded", parsed);
      }
      loaded.clear();
      knownVersion = "";
    };
  }

  return exposed;
}

// The dedup key for an inline body, scoped by the insertion verb so head bodies
// and manifest bodies match byte for byte across any kind carrying them.
function inlineKey(load: AssetLoad, body: string): string {
  return `inline:${load}:${body}`;
}

/** The default loader, inserting a <link> and racing its load against the timeout. */
export function nativeLinkLoader(doc: Document): LinkLoader {
  return (url, nonce, done, clock, timeoutMs) => {
    const link = doc.createElement("link");
    link.rel = "stylesheet";
    link.href = url;
    appendTag(link, nonce, timeoutMs, done, clock);
  };
}
