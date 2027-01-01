import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createCsrf, csrfSecret, mintCsrf, onNewSecret, readCsrf } from "./csrf";
import type { CsrfMint } from "./csrf";
import { createPartial } from "./partial";
import type { PartialSurface } from "./partial";
import { chunkModules, landed } from "./test-doubles";

const CSRF_URL = "/_next/csrf/";
const ENVELOPE_TYPE = "application/vnd.next.patches+json";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function minting(token = "minted") {
  const calls: { url: string; init: RequestInit }[] = [];
  let release: (() => void) | undefined;
  const fetch = (url: string, init: RequestInit): Promise<Response> => {
    calls.push({ url, init });
    return new Promise((resolve) => {
      release = () => resolve(json({ header: "X-CSRFToken", token }));
    });
  };
  return { fetch, calls, release: () => release?.() };
}

describe("readCsrf", () => {
  it("takes the eager and the deferred form", () => {
    expect(readCsrf({ header: "X-CSRFToken", token: "t" })).toEqual({
      header: "X-CSRFToken",
      token: "t",
    });
    expect(readCsrf({ header: "X-CSRFToken", url: CSRF_URL })).toEqual({
      header: "X-CSRFToken",
      url: CSRF_URL,
    });
    expect(
      readCsrf({ header: "X-CSRFToken", url: CSRF_URL, cookie: "csrftoken" }),
    ).toEqual({ header: "X-CSRFToken", url: CSRF_URL, cookie: "csrftoken" });
  });

  it("reads a half-filled or foreign payload as absent", () => {
    expect(readCsrf({ header: "X-CSRFToken" })).toBeUndefined();
    expect(readCsrf({ token: "t" })).toBeUndefined();
    expect(readCsrf("nope")).toBeUndefined();
  });
});

describe("the secret of a token", () => {
  const MASKED = [
    "fw062o3AibVzOUYtJtC0uP0MIDbY3wEs5fxT6MItQLn5l3tNjTQBXB3Rs6p5X4VE",
    "QcrsoFV0mQwlcQhSwkUZBjSeSzOdaxTwGVYfs3ATUqYRJZMc6K8A45VjC22k45aI",
  ] as const;
  const OTHER = "6Nu4CeRFMWSQZKRAnWfC6hw3MxglXkfR8xtBTuI2ShL2AkVzb319ii6nTbq84Gg4";

  it("is one for every masking of it and another for another secret", () => {
    expect(csrfSecret(MASKED[0])).toBe(csrfSecret(MASKED[1]));
    expect(csrfSecret(OTHER)).not.toBe(csrfSecret(MASKED[0]));
  });

  it("is the token itself where it has no mask", () => {
    expect(csrfSecret("0THXeyP3IKCGHjFuKAoLDWdfUDoh4Irm")).toBe(
      "0THXeyP3IKCGHjFuKAoLDWdfUDoh4Irm",
    );
    expect(csrfSecret(undefined)).toBeUndefined();
  });

  it("is told of once it is new, a token taken away telling nothing", () => {
    const changed = vi.fn();
    const told = onNewSecret(MASKED[0], changed);
    told(MASKED[1]);
    told(undefined);
    expect(changed).not.toHaveBeenCalled();
    told(OTHER);
    told(OTHER);
    expect(changed).toHaveBeenCalledTimes(1);
  });
});

describe("mintCsrf", () => {
  it("supports callers without an abort signal", async () => {
    const minted = await mintCsrf(
      CSRF_URL,
      async (_url, init) => {
        expect(init.signal).toBeUndefined();
        return json({ header: "X-CSRFToken", token: "minted" });
      },
      document,
    );
    expect(minted).toEqual({ header: "X-CSRFToken", token: "minted" });
  });
});

describe("the deferred token", () => {
  afterEach(() => {
    document.cookie = "csrftoken=; max-age=0";
  });

  it("sends a cookie scripts may read and asks the endpoint for nothing", async () => {
    const { fetch, calls } = minting();
    document.cookie = "other=1";
    document.cookie = "csrftoken=secret";
    const csrf = createCsrf({ mint: chunkModules.csrf, fetch });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL, cookie: "csrftoken" });
    expect(await csrf.ensure()).toEqual({ header: "X-CSRFToken", token: "secret" });
    document.cookie = "csrftoken=rotated";
    expect(await csrf.ensure()).toEqual({ header: "X-CSRFToken", token: "rotated" });
    expect(calls).toEqual([]);
    document.cookie = "other=; max-age=0";
  });

  it("asks the endpoint once when the named cookie is absent", async () => {
    const { fetch, calls, release } = minting();
    const csrf = createCsrf({ mint: chunkModules.csrf, fetch });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL, cookie: "csrftoken" });
    const pending = Promise.all([csrf.ensure(), csrf.ensure()]);
    release();
    expect(await pending).toEqual([
      { header: "X-CSRFToken", token: "minted" },
      { header: "X-CSRFToken", token: "minted" },
    ]);
    expect(calls).toHaveLength(1);
  });

  it("mints once for concurrent callers, with the request flag and no cache", async () => {
    const { fetch, calls, release } = minting();
    const csrf = createCsrf({ mint: chunkModules.csrf, fetch });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });
    const first = csrf.ensure();
    const second = csrf.ensure();
    release();
    expect(await first).toEqual({ header: "X-CSRFToken", token: "minted" });
    expect(await second).toEqual({ header: "X-CSRFToken", token: "minted" });
    expect(calls).toHaveLength(1);
    expect(calls[0]!.url).toBe(`${location.origin}${CSRF_URL}`);
    expect(calls[0]!.init).toMatchObject({
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      headers: { "X-Next-Request": "1" },
    });
    await csrf.ensure();
    expect(calls).toHaveLength(1);
  });

  it("reports a minted token, since its endpoint may have set the cookie", async () => {
    const { fetch, release } = minting();
    let rotations = 0;
    const csrf = createCsrf({
      mint: chunkModules.csrf,
      fetch,
      rotated: () => (rotations += 1),
    });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });
    const pending = csrf.ensure();
    expect(rotations).toBe(0);
    release();
    await pending;
    await csrf.ensure();
    expect(rotations).toBe(1);
  });

  it("answers an eager token or an absent payload without a request", async () => {
    const { fetch, calls } = minting();
    const csrf = createCsrf({ mint: chunkModules.csrf, fetch });
    expect(await csrf.ensure()).toBeUndefined();
    csrf.set({ header: "X-CSRFToken", token: "eager" });
    expect(await csrf.ensure()).toEqual({ header: "X-CSRFToken", token: "eager" });
    expect(calls).toEqual([]);
  });

  it("a refused mint resolves empty and the next need asks again", async () => {
    let status = 403;
    let calls = 0;
    const csrf = createCsrf({
      mint: chunkModules.csrf,
      fetch: async () => {
        calls += 1;
        return json({ header: "X-CSRFToken", token: "second" }, status);
      },
    });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });
    expect(await csrf.ensure()).toBeUndefined();
    status = 200;
    expect(await csrf.ensure()).toEqual({ header: "X-CSRFToken", token: "second" });
    expect(calls).toBe(2);
  });

  it("a network failure or a body without a token is a refusal", async () => {
    const thrown = createCsrf({
      mint: chunkModules.csrf,
      fetch: () => Promise.reject(new TypeError("offline")),
    });
    thrown.set({ header: "X-CSRFToken", url: CSRF_URL });
    expect(await thrown.ensure()).toBeUndefined();
    const tokenless = createCsrf({
      mint: chunkModules.csrf,
      fetch: async () => json({ header: "X-CSRFToken" }),
    });
    tokenless.set({ header: "X-CSRFToken", url: CSRF_URL });
    expect(await tokenless.ensure()).toBeUndefined();
  });

  it("never sends the request off the page's origin", async () => {
    const { fetch, calls } = minting();
    const csrf = createCsrf({ mint: chunkModules.csrf, fetch });
    csrf.set({ header: "X-CSRFToken", url: "https://attacker.example/csrf/" });
    expect(await csrf.ensure()).toBeUndefined();
    expect(calls).toEqual([]);
  });

  it("a token rotated in while the mint is in flight wins", async () => {
    const { fetch, release } = minting("stale");
    const csrf = createCsrf({ mint: chunkModules.csrf, fetch });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });
    const pending = csrf.ensure();
    csrf.set({ header: "X-CSRFToken", token: "rotated" });
    release();
    expect(await pending).toEqual({ header: "X-CSRFToken", token: "rotated" });
    expect(csrf.current()).toEqual({ header: "X-CSRFToken", token: "rotated" });
  });

  it("_reset drops the token and the mint in flight", async () => {
    const { fetch, calls, release } = minting();
    const csrf = createCsrf({ mint: chunkModules.csrf, fetch });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });
    const pending = csrf.ensure();
    csrf._reset();
    release();
    expect(await pending).toBeUndefined();
    expect(csrf.current()).toBeUndefined();
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });
    void csrf.ensure();
    expect(calls).toHaveLength(2);
  });

  it("does not start a mint canceled while its chunk is loading", async () => {
    let resolveLoad: (mint: CsrfMint) => void = () => undefined;
    let calls = 0;
    const csrf = createCsrf({
      mint: {
        get: () => undefined,
        load: () => new Promise((resolve) => (resolveLoad = resolve)),
        whenLoaded: () => undefined,
      },
      fetch: async () => {
        calls += 1;
        return json({ header: "X-CSRFToken", token: "minted" });
      },
    });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });

    const pending = csrf.ensure();
    csrf.cancelPending();
    resolveLoad(mintCsrf);

    expect(await pending).toEqual({ header: "X-CSRFToken", url: CSRF_URL });
    expect(calls).toBe(0);
  });

  it("refuses a wait whose signal is already aborted, without a mint", async () => {
    const { fetch, calls } = minting();
    const csrf = createCsrf({ mint: chunkModules.csrf, fetch });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });
    const reason = new Error("gone");

    await expect(csrf.ensure(AbortSignal.abort(reason))).rejects.toBe(reason);
    await expect(csrf.ensure(AbortSignal.abort("gone"))).rejects.toMatchObject({
      name: "AbortError",
    });
    expect(calls).toHaveLength(0);
  });

  it("aborts and forgets a pending token mint", async () => {
    const calls: RequestInit[] = [];
    const csrf = createCsrf({
      mint: chunkModules.csrf,
      fetch: (_url, init) => {
        calls.push(init);
        return new Promise((_resolve, reject) => {
          init.signal?.addEventListener("abort", () => {
            reject(new DOMException("aborted", "AbortError"));
          });
        });
      },
    });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });

    const first = csrf.ensure();
    csrf.cancelPending();
    expect(await first).toEqual({ header: "X-CSRFToken", url: CSRF_URL });
    void csrf.ensure();

    expect(calls).toHaveLength(2);
    expect(calls[0]?.signal?.aborted).toBe(true);
  });

  it("fetches the csrf chunk first when it has not landed yet", async () => {
    const { fetch, calls, release } = minting();
    const csrf = createCsrf({
      mint: {
        get: () => undefined,
        load: () => landed(mintCsrf).load(),
        whenLoaded: () => undefined,
      },
      fetch,
    });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });
    const pending = csrf.ensure();
    await Promise.resolve();
    release();
    expect(await pending).toEqual({ header: "X-CSRFToken", token: "minted" });
    expect(calls).toHaveLength(1);
  });

  it("a csrf chunk that cannot load is a refusal the next need retries", async () => {
    const { fetch, calls } = minting();
    const csrf = createCsrf({
      mint: {
        get: () => undefined,
        load: () => Promise.resolve(undefined),
        whenLoaded: () => undefined,
      },
      fetch,
    });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });
    // null tells the wire the loader already reported the chunk failure.
    expect(await csrf.ensure()).toBeNull();
    expect(calls).toEqual([]);
    expect(csrf.current()).toEqual({ header: "X-CSRFToken", url: CSRF_URL });
  });

  it("prefetches on the first focus inside an action form, then stops listening", () => {
    document.body.innerHTML =
      '<p><input id="plain"></p><form data-next-action="u1"><input id="field"></form>';
    const { fetch, calls } = minting();
    const csrf = createCsrf({ mint: chunkModules.csrf, fetch });
    csrf.set({ header: "X-CSRFToken", url: CSRF_URL });
    const detach = csrf.install(document);
    document
      .querySelector("#plain")!
      .dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
    expect(calls).toEqual([]);
    document
      .querySelector("#field")!
      .dispatchEvent(new Event("pointerdown", { bubbles: true }));
    document.dispatchEvent(new Event("pointerdown"));
    expect(calls).toHaveLength(1);
    detach();
  });
});

describe("a mutation on a page with a deferred token", () => {
  let partial: PartialSurface;
  let calls: { url: string; init: RequestInit }[];
  let errors: Record<string, unknown>[];
  let mint: () => Response;

  beforeEach(() => {
    calls = [];
    errors = [];
    mint = () => json({ header: "X-CSRFToken", token: "minted" });
    partial = createPartial(
      {
        ...chunkModules,
        dispatch: (event, detail) => {
          if (event === "partial:error") errors.push(detail);
        },
        mergeContext: () => undefined,
      },
      {
        document,
        navigate: () => undefined,
        fetch: async (url, init) => {
          calls.push({ url, init });
          if (url.endsWith(CSRF_URL)) return mint();
          return new Response(
            '{"version":"v1","ops":[],"assets":[],"form":null,' +
              '"csrf":{"header":"X-CSRFToken","token":"rotated"}}',
            { headers: { "content-type": ENVELOPE_TYPE } },
          );
        },
      },
    ).partial;
    partial.setCsrf({ header: "X-CSRFToken", url: CSRF_URL });
  });

  afterEach(() => {
    partial._reset();
  });

  function tokenOf(index: number): string | null {
    return new Headers(calls[index]!.init.headers).get("X-CSRFToken");
  }

  it("mints the token first, then rotates it from the envelope", async () => {
    await partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(calls.map((c) => new URL(c.url).pathname)).toEqual([
      CSRF_URL,
      "/_next/form/u1/",
    ]);
    expect(tokenOf(1)).toBe("minted");
    await partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(calls).toHaveLength(3);
    expect(tokenOf(2)).toBe("rotated");
  });

  it("a safe GET never waits for a token", async () => {
    await partial.fetch({ url: "/list/", zone: "z" });
    expect(calls.map((c) => new URL(c.url).pathname)).toEqual(["/list/"]);
  });

  it("holds the mutation back and reports a csrf error when the mint fails", async () => {
    mint = () => json({}, 500);
    await partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(calls).toHaveLength(1);
    expect(errors).toEqual([
      expect.objectContaining({
        kind: "csrf",
        url: `${location.origin}/_next/form/u1/`,
      }),
    ]);
  });

  it("keeps the deferred token across a reconfigure", async () => {
    partial._configure({
      document,
      fetch: async (url, init) => {
        calls.push({ url, init });
        return mint();
      },
    });
    await partial.fetch({ url: "/_next/form/u1/", method: "POST", uid: "u1" });
    expect(new URL(calls[0]!.url).pathname).toBe(CSRF_URL);
  });
});
