import { infiniteQueryOptions, useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { type FormEvent, useState } from "react";
import { type Task, type TaskPage, tasksApi } from "@/api/tasks";
import { Checkbox } from "@/components/primitives/checkbox";
import { Failed } from "@/components/primitives/failed";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

const TASKS_KEY = ["tasks"] as const;

const TASK_PAGES = infiniteQueryOptions({
  queryKey: TASKS_KEY,
  queryFn: ({ pageParam, signal }: { pageParam: string | null; signal: AbortSignal }) =>
    tasksApi.list(pageParam, signal),
  initialPageParam: null,
  getNextPageParam: (page: TaskPage) => page.next,
});

const SERVED_BY =
  import.meta.env.VITE_ENABLE_MSW === "true"
    ? "Mock mode — Mock Service Worker is answering. No backend is running."
    : "Live mode — the backend is answering.";

type Write = { submittedAt: number; error: Error | null };

function lastWriteError(writes: readonly Write[]): Error | null {
  return writes.reduce((last, write) => (write.submittedAt > last.submittedAt ? write : last))
    .error;
}

export function TaskList() {
  const [title, setTitle] = useState("");

  const tasks = useInfiniteQuery(TASK_PAGES);

  const changesTasks = { invalidates: [TASKS_KEY] };

  const create = useMutation({
    mutationFn: tasksApi.create,
    meta: changesTasks,
    onSuccess: () => setTitle(""),
  });

  const toggle = useMutation({
    mutationFn: ({ id, done }: Pick<Task, "id" | "done">) => tasksApi.update(id, { done }),
    meta: changesTasks,
  });

  const remove = useMutation({
    mutationFn: tasksApi.remove,
    meta: changesTasks,
  });

  const failedWrite = lastWriteError([create, toggle, remove]);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = title.trim();
    if (trimmed.length > 0) {
      create.mutate({ title: trimmed });
    }
  };

  return (
    <main className="mx-auto flex max-w-2xl flex-col gap-6 p-8">
      <header className="flex flex-col gap-1">
        <h1 className="title">Tasks</h1>
        <p className="meta">{SERVED_BY}</p>
      </header>

      <form onSubmit={submit} className="flex gap-2">
        <Input
          aria-label="New task title"
          placeholder="What needs doing?"
          value={title}
          onChange={(event) => setTitle(event.target.value)}
        />
        <Button type="submit" disabled={create.isPending}>
          Add
        </Button>
      </form>

      {failedWrite === null ? null : <Failed error={failedWrite} />}

      {tasks.isPending ? <p className="meta">Loading…</p> : null}
      {tasks.isError ? <Failed error={tasks.error} tryAgain={tasks.refetch} /> : null}

      {tasks.data ? (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-10">Done</TableHead>
              <TableHead>Title</TableHead>
              <TableHead className="w-10" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {tasks.data.pages
              .flatMap((page) => page.tasks)
              .map((task) => (
                <TableRow key={task.id}>
                  <TableCell>
                    <Checkbox
                      aria-label={`Mark "${task.title}" as done`}
                      checked={task.done}
                      onChange={(event) =>
                        toggle.mutate({ id: task.id, done: event.target.checked })
                      }
                    />
                  </TableCell>
                  <TableCell className={task.done ? "meta line-through" : ""}>
                    {task.title}
                  </TableCell>
                  <TableCell>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      aria-label={`Delete "${task.title}"`}
                      onClick={() => remove.mutate(task.id)}
                    >
                      <Trash2 />
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
          </TableBody>
        </Table>
      ) : null}

      {tasks.hasNextPage ? (
        <Button
          variant="outline"
          disabled={tasks.isFetching}
          onClick={() =>
            void (tasks.isFetchNextPageError ? tasks.refetch() : tasks.fetchNextPage())
          }
        >
          Load more
        </Button>
      ) : null}
    </main>
  );
}
