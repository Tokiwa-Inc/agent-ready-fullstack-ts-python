import type { Change, Changes, Follow } from "@/api/changes";

export type Kind = Change["kind"];
export type Entry = { key: string; kind: Kind; version: number; row: Change["row"] };
export type Cover = { kind: Kind; seqFrom: number | null; seqTo: number | null };

export interface Rows {
  get: (key: string) => Entry | undefined;
  all: () => Iterable<Entry>;
  apply: (entries: readonly Entry[]) => void;
}

type HeldRead = { at: number; entries: readonly Entry[]; cover: Cover | undefined };

export class ReadOlderThanTheBase extends Error {
  override readonly name = "ReadOlderThanTheBase";
}

export function keyOf(kind: Kind, id: string): string {
  return `${kind}:${id}`;
}

export function entryOf(change: Change): Entry {
  return {
    key: keyOf(change.kind, change.id),
    kind: change.kind,
    version: change.version,
    row: change.row,
  };
}

function seqOf(entry: Entry): number | null {
  return entry.row !== null && "seq" in entry.row ? entry.row.seq : null;
}

function inside(seq: number, cover: Cover): boolean {
  return (
    (cover.seqFrom === null || seq >= cover.seqFrom) && (cover.seqTo === null || seq <= cover.seqTo)
  );
}

export class Replica {
  private version: number | null = null;
  private base: number | null = null;
  private heldReads: HeldRead[] = [];
  private readonly heldChanges = new Map<number, Changes>();
  private stop: (() => void) | undefined;
  private readonly rows: Rows;
  private readonly follow: Follow;

  constructor(rows: Rows, follow: Follow) {
    this.rows = rows;
    this.follow = follow;
  }

  at(): number | null {
    return this.version;
  }

  read(at: number, entries: readonly Entry[], cover?: Cover): void {
    if (this.version === null) {
      this.version = at;
      this.base = at;
      this.merge(at, entries, cover);
      this.stop = this.follow(at, (changes) => this.changed(changes));
      return;
    }
    if (this.base !== null && at < this.base) {
      throw new ReadOlderThanTheBase(
        `a read at ${at} is older than the replica's base ${this.base}`,
      );
    }
    if (at > this.version) {
      this.heldReads = [...this.heldReads, { at, entries, cover }];
      return;
    }
    this.merge(at, entries, cover);
  }

  changed(changes: Changes): void {
    if (this.version === null || changes.version <= this.version) return;
    this.heldChanges.set(changes.version, changes);
    const batch: Entry[] = [];
    let next = this.heldChanges.get(this.version + 1);
    while (next !== undefined) {
      this.heldChanges.delete(next.version);
      batch.push(...next.changes.map(entryOf));
      this.version = next.version;
      next = this.heldChanges.get(this.version + 1);
    }
    const version = this.version;
    const due = this.heldReads.filter((held) => held.at <= version);
    this.heldReads = this.heldReads.filter((held) => held.at > version);
    const merged = this.newer(version, batch, undefined, []);
    for (const held of due) merged.push(...this.newer(held.at, held.entries, held.cover, merged));
    this.rows.apply(merged);
  }

  close(): void {
    this.stop?.();
  }

  private merge(at: number, entries: readonly Entry[], cover: Cover | undefined): void {
    this.rows.apply(this.newer(at, entries, cover, []));
  }

  private newer(
    at: number,
    entries: readonly Entry[],
    cover: Cover | undefined,
    pending: readonly Entry[],
  ): Entry[] {
    const known = (key: string) =>
      pending.findLast((entry) => entry.key === key)?.version ?? this.rows.get(key)?.version ?? -1;
    const kept = entries.filter((entry) => entry.version > known(entry.key));
    if (cover === undefined) return kept;
    const present = new Set(entries.map((entry) => entry.key));
    const gone = [...this.rows.all()].filter((entry) => {
      const seq = seqOf(entry);
      return (
        entry.kind === cover.kind &&
        seq !== null &&
        inside(seq, cover) &&
        !present.has(entry.key) &&
        entry.version <= at
      );
    });
    return [...kept, ...gone.map((entry) => ({ ...entry, version: at, row: null }))];
  }
}
