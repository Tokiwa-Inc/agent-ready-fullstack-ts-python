import { type Collection, createCollection } from "@tanstack/db";
import type { Entry, Rows } from "@/replica/replica";

export type Stored = Entry & { live: boolean; seq: number | null };

type Writer = {
  begin: () => void;
  write: (message: { type: "insert" | "update"; value: Stored }) => void;
  commit: () => void;
};

function storedOf(entry: Entry): Stored {
  const seq = entry.row !== null && "seq" in entry.row ? entry.row.seq : null;
  return { ...entry, live: entry.row !== null, seq };
}

export class CollectionRows implements Rows {
  readonly collection: Collection<Stored, string>;
  private writer: Writer | undefined;

  constructor() {
    this.collection = createCollection<Stored, string>({
      id: "replica",
      getKey: (stored) => stored.key,
      startSync: true,
      gcTime: 0,
      sync: {
        sync: ({ begin, write, commit, markReady }) => {
          this.writer = { begin, write, commit: () => void commit() };
          markReady();
        },
      },
    });
  }

  get(key: string): Entry | undefined {
    return this.collection.get(key);
  }

  all(): Iterable<Entry> {
    return this.collection.values();
  }

  apply(entries: readonly Entry[]): void {
    if (entries.length === 0) return;
    const writer = this.writer;
    if (writer === undefined) throw new Error("the replica collection has not started its sync");
    const last = new Map(entries.map((entry) => [entry.key, entry]));
    writer.begin();
    for (const entry of last.values()) {
      writer.write({
        type: this.collection.has(entry.key) ? "update" : "insert",
        value: storedOf(entry),
      });
    }
    writer.commit();
  }
}
