import { createContext, type ReactNode, use, useSyncExternalStore } from "react";
import type { Follow } from "@/api/changes";
import { MapRows, type RowsState } from "@/replica/map-rows";
import { Replica } from "@/replica/replica";

type Held = { replica: Replica; rows: MapRows };

const ReplicaContext = createContext<Held | null>(null);

export function createMapReplica(follow: Follow): Held {
  const rows = new MapRows();
  return { replica: new Replica(rows, follow), rows };
}

export function ReplicaProvider({ held, children }: { held: Held; children: ReactNode }) {
  return <ReplicaContext value={held}>{children}</ReplicaContext>;
}

function useHeld(): Held {
  const held = use(ReplicaContext);
  if (held === null) throw new Error("useReplica needs a ReplicaProvider");
  return held;
}

export function useReplica(): Replica {
  return useHeld().replica;
}

export function useRows(): RowsState {
  const { rows } = useHeld();
  return useSyncExternalStore(rows.subscribe, rows.snapshot);
}
