import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import type { VersionedJob } from "@/api/changes";
import { TwoViews } from "@/components/two-views";
import { jobInto, useReplicaTasks } from "@/replica/reads";
import { keyOf } from "@/replica/replica";
import { useReplica, useRows } from "@/replica/replica-provider";

export function ReplicaScreen({ jobId }: { jobId: string }) {
  const replica = useReplica();
  const { tasks } = useReplicaTasks();
  useQuery(useMemo(() => jobInto(replica, jobId), [replica, jobId]));
  const job = useRows().get(keyOf("job", jobId))?.row as VersionedJob | null | undefined;
  if (tasks === undefined) return <p>Loading…</p>;
  return <TwoViews tasks={tasks} job={job ?? undefined} />;
}
