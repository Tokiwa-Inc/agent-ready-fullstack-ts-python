import { vi } from "vitest";

const TURNS_AN_ANSWER_WAITS = 8;

const nextTurn = globalThis.setTimeout.bind(globalThis);

export type Asked = { method: string; url: string };

const asked = new Map<Promise<unknown>, Asked>();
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

export async function answersArrive(of: (request: Asked) => boolean = () => true): Promise<void> {
  await Promise.all([...asked].filter(([, request]) => of(request)).map(([arrival]) => arrival));
  await new Promise<void>((resolve) => nextTurn(resolve, 0));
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
    const delivered = answer
      .then(
        () => itsTurn(signal),
        () => itsTurn(signal),
      )
      .then(() => answer);
    const arrival: Promise<unknown> = delivered
      .catch(() => undefined)
      .finally(() => asked.delete(arrival));
    asked.set(arrival, {
      method: (init?.method ?? request?.method ?? "GET").toUpperCase(),
      url: new URL(request?.url ?? String(input), window.location.href).href,
    });
    return delivered;
  };
}
