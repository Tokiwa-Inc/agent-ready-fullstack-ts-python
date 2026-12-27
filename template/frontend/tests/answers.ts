import { vi } from "vitest";

const TURNS_AN_ANSWER_WAITS = 8;

const waiting: (() => void)[] = [];
let delivering = false;
let atOnce = false;

async function deliver(): Promise<void> {
  delivering = true;
  while (waiting.length > 0) {
    for (let turn = 0; turn < TURNS_AN_ANSWER_WAITS; turn += 1) await vi.dynamicImportSettled();
    waiting.shift()?.();
  }
  delivering = false;
}

function itsTurn(signal: AbortSignal | null): Promise<void> {
  return new Promise((give, refuse) => {
    if (signal?.aborted) {
      refuse(signal.reason);
      return;
    }
    waiting.push(give);
    signal?.addEventListener(
      "abort",
      () => {
        const at = waiting.indexOf(give);
        if (at >= 0) waiting.splice(at, 1);
        refuse(signal.reason);
      },
      { once: true },
    );
    if (!delivering) void deliver();
  });
}

export function answersOnTheWay(): number {
  return waiting.length;
}

export async function answeringAtOnce<T>(run: () => Promise<T>): Promise<T> {
  atOnce = true;
  try {
    return await run();
  } finally {
    atOnce = false;
  }
}

export function answerOneAtATime(): void {
  const sent = globalThis.fetch;
  globalThis.fetch = (input, init) => {
    const request = input instanceof Request ? input : null;
    const signal = init?.signal ?? request?.signal ?? null;
    const answer = sent(input, init);
    if (atOnce) return answer;
    return answer
      .then(
        () => itsTurn(signal),
        () => itsTurn(signal),
      )
      .then(() => answer);
  };
}
