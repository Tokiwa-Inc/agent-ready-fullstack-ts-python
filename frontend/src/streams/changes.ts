import type { QueryClient, QueryKey } from "@tanstack/react-query";
import type { Changes } from "@/api/changes";
import { invalidateForServerEvent } from "@/query-client";
import type { Replica } from "@/replica/replica";

export type Subscribe = (changed: (changes: Changes) => void) => () => void;

function keysOf(changes: Changes): QueryKey[] {
  return changes.changes.map((change) =>
    change.kind === "task" ? ["tasks"] : ["jobs", change.id],
  );
}

export function followAsQueries(client: QueryClient, subscribe: Subscribe): () => void {
  return subscribe((changes) => {
    void invalidateForServerEvent(client, keysOf(changes));
  });
}

export function followIntoReplica(replica: Replica, changes: Changes): void {
  replica.changed(changes);
}
