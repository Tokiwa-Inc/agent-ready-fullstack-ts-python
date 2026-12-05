import type { Change, Changes } from "@/api/changes";

type Listener = (changes: Changes) => void;

let version = 0;
let log: Changes[] = [];
let open: Change[] | null = null;
let held = false;
const followers = new Set<Listener>();
const unsent: Array<() => void> = [];

function deliver(send: () => void): void {
  if (held) {
    unsent.push(send);
    return;
  }
  setTimeout(send, 0);
}

export function currentVersion(): number {
  return version;
}

export function nextVersion(): number {
  return open === null ? version + 1 : version;
}

export function transaction<T>(work: (record: (change: Change) => void) => T): T {
  if (open !== null) {
    const joined = open;
    return work((change) => joined.push(change));
  }
  version += 1;
  const changes: Change[] = [];
  open = changes;
  try {
    return work((change) => changes.push(change));
  } finally {
    open = null;
    const entry: Changes = { version, changes };
    log = [...log, entry];
    for (const follower of followers) deliver(() => follower(entry));
  }
}

export function follow(after: number, listener: Listener): () => void {
  for (const entry of log.filter((each) => each.version > after)) {
    deliver(() => listener(entry));
  }
  followers.add(listener);
  return () => followers.delete(listener);
}

export function holdTheStream(): void {
  held = true;
}

export function releaseTheStream(): void {
  held = false;
  for (const send of unsent.splice(0)) setTimeout(send, 0);
}

export function resetLedger(): void {
  version = 0;
  log = [];
  open = null;
  held = false;
  unsent.length = 0;
  followers.clear();
}
