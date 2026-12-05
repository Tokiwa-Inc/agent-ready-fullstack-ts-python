import { and, eq, gte, or } from "@tanstack/db";
import { useLiveQuery } from "@tanstack/react-db";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { createContext, type ReactNode, use, useMemo } from "react";
import type { Follow, VersionedJob, VersionedTask } from "@/api/changes";
import { TwoViews } from "@/components/two-views";
import { CollectionRows } from "@/replica/db-rows";
import { jobInto, taskPagesInto } from "@/replica/reads";
import { keyOf, Replica } from "@/replica/replica";

type Held = { replica: Replica; rows: CollectionRows };

const DbReplicaContext = createContext<Held | null>(null);

export function createDbReplica(follow: Follow): Held {
  const rows = new CollectionRows();
  return { replica: new Replica(rows, follow), rows };
}

export function DbReplicaProvider({ held, children }: { held: Held; children: ReactNode }) {
  return <DbReplicaContext value={held}>{children}</DbReplicaContext>;
}

function useHeld(): Held {
  const held = use(DbReplicaContext);
  if (held === null) throw new Error("useDbReplicaTasks needs a DbReplicaProvider");
  return held;
}

export function useDbReplicaTasks() {
  const { replica, rows } = useHeld();
  const pages = useInfiniteQuery(useMemo(() => taskPagesInto(replica), [replica]));
  const floor = pages.data?.pages.at(-1)?.floor ?? null;
  const live = useLiveQuery((q) =>
    q
      .from({ e: rows.collection })
      .where(({ e }) =>
        and(eq(e.kind, "task"), eq(e.live, true), or(eq(floor, null), gte(e.seq, floor ?? 0))),
      )
      .orderBy(({ e }) => e.seq, "desc"),
  );
  const tasks = live.data.map((stored) => stored.row as VersionedTask);
  return { pages, tasks: replica.at() === null ? undefined : tasks };
}

export function DbReplicaScreen({ jobId }: { jobId: string }) {
  const { replica, rows } = useHeld();
  const { tasks } = useDbReplicaTasks();
  useQuery(useMemo(() => jobInto(replica, jobId), [replica, jobId]));
  const job = useLiveQuery((q) =>
    q.from({ e: rows.collection }).where(({ e }) => eq(e.key, keyOf("job", jobId))),
  );
  const row = job.data.at(0)?.row as VersionedJob | null | undefined;
  if (tasks === undefined) return <p>Loading…</p>;
  return <TwoViews tasks={tasks} job={row ?? undefined} />;
}
