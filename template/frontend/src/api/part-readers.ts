import type { Query, QueryClient } from "@tanstack/react-query";

const readOfSignal = new WeakMap<AbortSignal, Set<string>>();
const readingOfQuery = new WeakMap<Query, ReadonlySet<string>>();
const answeredOfQuery = new WeakMap<Query, ReadonlySet<string>>();

export function readingFor(signal: AbortSignal, query: Query): void {
  const read = new Set<string>();
  readOfSignal.set(signal, read);
  readingOfQuery.set(query, read);
}

export function partRead(signal: AbortSignal | null | undefined, part: string): void {
  if (signal == null) return;
  readOfSignal.get(signal)?.add(part);
}

export function readFinished(signal: AbortSignal, query: Query): void {
  const read = readOfSignal.get(signal);
  if (read === undefined) throw new Error(`the read of ${query.queryHash} was never begun`);
  answeredOfQuery.set(query, read);
}

function reaches(query: Query, part: string): boolean {
  return Boolean(answeredOfQuery.get(query)?.has(part) || readingOfQuery.get(query)?.has(part));
}

export function readersOf(client: QueryClient, parts: readonly string[]): Query[] {
  return client
    .getQueryCache()
    .getAll()
    .filter((query) => parts.some((part) => reaches(query, part)));
}
