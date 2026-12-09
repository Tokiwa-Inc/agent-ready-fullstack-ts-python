type Move = { due: number; order: number; run: () => void };

type Clock = {
  now: () => number;
  after: (ms: number, run: () => void) => () => void;
};

type Held = Clock & { passes: (ms: number) => void; finish: () => void; waiting: () => number };

const MOST_MOVES_AT_ONCE = 1000;

const wall: Clock = {
  now: () => Date.now(),
  after: (ms, run) => {
    const timer = setTimeout(run, ms);
    return () => clearTimeout(timer);
  },
};

function heldClock(): Held {
  let at = Date.now();
  let made = 0;
  const waiting = new Set<Move>();
  const next = (until: number): Move | undefined =>
    [...waiting]
      .filter((one) => one.due <= until)
      .sort((one, other) => one.due - other.due || one.order - other.order)[0];
  const runUntil = (until: number): void => {
    for (let ran = 0; ; ran += 1) {
      if (ran === MOST_MOVES_AT_ONCE) {
        throw new Error(`the mock moves did not settle after ${MOST_MOVES_AT_ONCE} moves`);
      }
      const move = next(until);
      if (move === undefined) return;
      waiting.delete(move);
      at = Math.max(at, move.due);
      move.run();
    }
  };
  return {
    now: () => at,
    after: (ms, run) => {
      made += 1;
      const move = { due: at + ms, order: made, run };
      waiting.add(move);
      return () => waiting.delete(move);
    },
    passes: (ms) => {
      const until = at + ms;
      runUntil(until);
      at = until;
    },
    finish: () => runUntil(Number.POSITIVE_INFINITY),
    waiting: () => waiting.size,
  };
}

let clock: Clock = wall;
let held: Held | null = null;

function heldNow(): Held {
  if (held === null) {
    throw new Error("the mock moves run on time here, so nothing holds them");
  }
  return held;
}

export function mockNow(): number {
  return clock.now();
}

export function mockAfter(ms: number, run: () => void): () => void {
  return clock.after(ms, run);
}

export function holdMockMoves(): void {
  held = heldClock();
  clock = held;
}

export function runMockMovesOnTime(): void {
  held = null;
  clock = wall;
}

export function mockTimePasses(ms: number): void {
  heldNow().passes(ms);
}

export function mockMovesFinish(): void {
  heldNow().finish();
}

export function mockMovesWaiting(): number {
  return heldNow().waiting();
}
