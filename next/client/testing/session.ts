// The session history of jsdom, moved as a browser moves it.

import { flush } from "../test-doubles";

// Waits for the popstate a move fires and for what it set off.
async function popstate(move: () => void): Promise<void> {
  const landed = new Promise((resolve) =>
    addEventListener("popstate", resolve, { once: true }),
  );
  move();
  await landed;
  await flush();
}

/** Go through the entries as the buttons of a browser do. */
export const traverse = (steps: number): Promise<void> =>
  popstate(() => history.go(steps));

/** Go to a fragment of the document as a press on its link does. */
export const jumpTo = (hash: string): Promise<void> =>
  popstate(() => (location.hash = hash));
