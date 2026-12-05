import { useMutation } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { type FormEvent, useState } from "react";
import { type Task, tasksApi } from "@/api/tasks";
import { Checkbox } from "@/components/primitives/checkbox";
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
import { useReplicaTasks } from "@/replica/reads";

const SERVED_BY =
  import.meta.env.VITE_ENABLE_MSW === "true"
    ? "Mock mode — Mock Service Worker is answering. No backend is running."
    : "Live mode — the backend is answering.";

export function TaskList() {
  const [title, setTitle] = useState("");

  const { pages: tasks, tasks: rows } = useReplicaTasks();

  const create = useMutation({
    mutationFn: tasksApi.create,
    onSuccess: () => setTitle(""),
  });

  const toggle = useMutation({
    mutationFn: ({ id, done }: Pick<Task, "id" | "done">) => tasksApi.update(id, { done }),
  });

  const remove = useMutation({
    mutationFn: tasksApi.remove,
  });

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

      {rows === undefined && !tasks.isError ? <p className="meta">Loading…</p> : null}
      {tasks.isError ? <p className="failure">{tasks.error.message}</p> : null}

      {rows ? (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-10">Done</TableHead>
              <TableHead>Title</TableHead>
              <TableHead className="w-10" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((task) => (
              <TableRow key={task.id}>
                <TableCell>
                  <Checkbox
                    aria-label={`Mark "${task.title}" as done`}
                    checked={task.done}
                    onChange={(event) => toggle.mutate({ id: task.id, done: event.target.checked })}
                  />
                </TableCell>
                <TableCell className={task.done ? "meta line-through" : ""}>{task.title}</TableCell>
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
