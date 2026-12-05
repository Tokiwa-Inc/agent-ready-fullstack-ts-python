import type { Entry, Rows } from "@/replica/replica";

export type RowsState = ReadonlyMap<string, Entry>;

export class MapRows implements Rows {
  private state: RowsState = new Map();
  private readonly listeners = new Set<() => void>();

  get(key: string): Entry | undefined {
    return this.state.get(key);
  }

  all(): Iterable<Entry> {
    return this.state.values();
  }

  apply(entries: readonly Entry[]): void {
    if (entries.length === 0) return;
    const next = new Map(this.state);
    for (const entry of entries) next.set(entry.key, entry);
    this.state = next;
    for (const listener of this.listeners) listener();
  }

  snapshot = (): RowsState => this.state;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };
}
