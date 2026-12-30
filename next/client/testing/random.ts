// Random sequences by seed. A suite plays a fixed run of seeds, and SEEDS="1-2000" or
// SEEDS="5681" in the environment plays another one.

export interface Dice {
  /** A number from 0 up to 1. */
  roll(): number;
  chance(share: number): boolean;
  below(count: number): number;
  pick<T>(list: readonly T[]): T;
  /** Take one out of a list, none where it is empty. */
  take<T>(list: T[]): T | undefined;
  /** The name of an entry, each as often as its weight says. */
  draw<K extends string>(weights: Partial<Record<K, number>>): K;
}

export function diceOf(seed: number): Dice {
  let state = Math.imul(seed, 2654435761);
  const roll = (): number => {
    state = (state + 0x6d2b79f5) | 0;
    let mixed = Math.imul(state ^ (state >>> 15), 1 | state);
    mixed = (mixed + Math.imul(mixed ^ (mixed >>> 7), 61 | mixed)) ^ mixed;
    return ((mixed ^ (mixed >>> 14)) >>> 0) / 2 ** 32;
  };
  const below = (count: number): number => Math.floor(roll() * count);
  return {
    roll,
    chance: (share) => roll() < share,
    below,
    pick: (list) => list[below(list.length)]!,
    take: (list) => list.splice(below(list.length), 1)[0],
    draw<K extends string>(weights: Partial<Record<K, number>>) {
      const entries = Object.entries(weights) as [K, number][];
      let left = roll() * entries.reduce((sum, [, weight]) => sum + weight, 0);
      return entries.find(([, weight]) => (left -= weight) < 0)![0];
    },
  };
}

/** What one sequence broke, with everything that happened in it. */
export interface Played {
  wrong: readonly string[];
  log: readonly string[];
}

/** Play every seed and report what broke, the two shortest sequences in full. */
export async function playSeeds(
  count: number,
  play: (seed: number) => Promise<Played>,
): Promise<string> {
  const [from = 1, to = from] = (process.env.SEEDS ?? `1-${count}`)
    .split("-")
    .map(Number);
  const failures: string[] = [];
  for (let seed = from; seed <= to; seed += 1) {
    const { wrong, log } = await play(seed);
    if (wrong.length)
      failures.push(`seed ${seed}: ${wrong.join(", ")}\n  ${log.join("\n  ")}`);
  }
  if (!failures.length) return "";
  const seeds = failures.map((failure) => failure.split(":", 1)[0]);
  failures.sort((a, b) => a.length - b.length).splice(2);
  return [`${seeds.length} broke: ${seeds.join(", ")}`, ...failures].join("\n");
}
