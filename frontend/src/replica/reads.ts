import { infiniteQueryOptions, queryOptions, useInfiniteQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import type { VersionedJobRead, VersionedTask, VersionedTaskPage } from "@/api/changes";
import { jobsApi } from "@/api/jobs";
import { tasksApi } from "@/api/tasks";
import { type Cover, keyOf, type Replica } from "@/replica/replica";
import { useReplica, useRows } from "@/replica/replica-provider";

function coverOf(page: VersionedTaskPage, first: boolean): Cover | undefined {
  const head = page.tasks.at(0);
  const tail = page.tasks.at(-1);
  if (tail === undefined || head === undefined) return undefined;
  return {
    kind: "task",
    seqFrom: page.next === null ? null : tail.seq,
    seqTo: first ? null : head.seq,
  };
}

export function taskPagesInto(replica: Replica) {
  return infiniteQueryOptions({
    queryKey: ["tasks"],
    queryFn: async ({ pageParam, signal }: { pageParam: string | null; signal: AbortSignal }) => {
      const page = (await tasksApi.list(pageParam, signal)) as VersionedTaskPage;
      const entries = page.tasks.map((task) => ({
        key: keyOf("task", task.id),
        kind: "task" as const,
        version: task.version,
        row: task,
      }));
      replica.read(page.at, entries, coverOf(page, pageParam === null));
      return {
        next: page.next,
        floor: page.next === null ? null : (page.tasks.at(-1)?.seq ?? null),
      };
    },
    initialPageParam: null,
    getNextPageParam: (page: { next: string | null }) => page.next,
  });
}

export function jobInto(replica: Replica, id: string) {
  return queryOptions({
    queryKey: ["jobs", id],
    queryFn: async ({ signal }) => {
      const job = (await jobsApi.read(id, signal)) as VersionedJobRead;
      const { at, ...row } = job;
      replica.read(at, [{ key: keyOf("job", id), kind: "job", version: row.version, row }]);
      return { at };
    },
  });
}

export function useReplicaTasks() {
  const replica = useReplica();
  const pages = useInfiniteQuery(useMemo(() => taskPagesInto(replica), [replica]));
  const rows = useRows();
  const floor = pages.data?.pages.at(-1)?.floor ?? null;
  const tasks = useMemo(
    () =>
      [...rows.values()]
        .filter((entry) => entry.kind === "task" && entry.row !== null)
        .map((entry) => entry.row as VersionedTask)
        .filter((task) => floor === null || task.seq >= floor)
        .sort((a, b) => b.seq - a.seq),
    [rows, floor],
  );
  return { pages, tasks: replica.at() === null ? undefined : tasks };
}
