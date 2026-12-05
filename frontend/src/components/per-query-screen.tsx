import {
  infiniteQueryOptions,
  queryOptions,
  useInfiniteQuery,
  useQuery,
} from "@tanstack/react-query";
import type { VersionedJob, VersionedTaskPage } from "@/api/changes";
import { jobsApi } from "@/api/jobs";
import { tasksApi } from "@/api/tasks";
import { TwoViews } from "@/components/two-views";

const TASK_PAGES = infiniteQueryOptions({
  queryKey: ["tasks"],
  queryFn: async ({ pageParam, signal }: { pageParam: string | null; signal: AbortSignal }) =>
    (await tasksApi.list(pageParam, signal)) as VersionedTaskPage,
  initialPageParam: null,
  getNextPageParam: (page: VersionedTaskPage) => page.next,
});

function jobRead(id: string) {
  return queryOptions({
    queryKey: ["jobs", id],
    queryFn: async ({ signal }) => (await jobsApi.read(id, signal)) as VersionedJob,
  });
}

export function PerQueryScreen({ jobId }: { jobId: string }) {
  const tasks = useInfiniteQuery(TASK_PAGES);
  const job = useQuery(jobRead(jobId));
  if (tasks.data === undefined) return <p>Loading…</p>;
  return <TwoViews tasks={tasks.data.pages.flatMap((page) => page.tasks)} job={job.data} />;
}
