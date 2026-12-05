import type { VersionedTask, VersionedTaskPage } from "@/api/changes";
import type { CreateTaskBody, Task, UpdateTaskBody } from "@/api/tasks";
import { currentVersion, nextVersion, transaction } from "@/mocks/ledger";
import { pageRows } from "@/mocks/pages";

const SEED: readonly Task[] = [
  { id: "1", title: "Read AGENTS.md", done: true },
  { id: "2", title: "Run the app in mock mode", done: false },
  { id: "3", title: "Replace this demo with a real feature", done: false },
];

export interface TaskStore {
  list: (after: string | null) => VersionedTaskPage | null;
  read: (id: string) => (VersionedTask & { at: number }) | null;
  create: (body: CreateTaskBody) => Task;
  update: (id: string, body: UpdateTaskBody) => Task | null;
  remove: (id: string) => boolean;
  reset: () => void;
}

function seeded(seed: readonly Task[]): VersionedTask[] {
  return seed.map((task, index) => ({ ...task, seq: index + 1, version: 0 }));
}

export function createTaskStore(seed: readonly Task[] = SEED): TaskStore {
  let tasks: VersionedTask[] = seeded(seed);
  let nextId = seed.length + 1;

  return {
    list: (after) => {
      const newest = [...tasks].reverse();
      const named = after === null ? -1 : newest.findIndex((task) => task.id === after);
      if (after !== null && named === -1) {
        return null;
      }
      const page = newest.slice(named + 1, named + 1 + pageRows());
      const last = page.at(-1);
      const more = named + 1 + pageRows() < newest.length;
      return {
        tasks: page,
        next: more && last !== undefined ? last.id : null,
        at: currentVersion(),
      };
    },
    read: (id) => {
      const task = tasks.find((each) => each.id === id);
      return task === undefined ? null : { ...task, at: currentVersion() };
    },
    create: ({ title }) =>
      transaction((record) => {
        const id = String(nextId);
        const task: VersionedTask = { id, title, done: false, seq: nextId, version: nextVersion() };
        nextId += 1;
        tasks = [...tasks, task];
        record({ kind: "task", id, version: task.version, row: task });
        return task;
      }),
    update: (id, { done }) =>
      transaction((record) => {
        const existing = tasks.find((task) => task.id === id);
        if (existing === undefined) {
          return null;
        }
        const updated: VersionedTask = { ...existing, done, version: nextVersion() };
        tasks = tasks.map((task) => (task.id === id ? updated : task));
        record({ kind: "task", id, version: updated.version, row: updated });
        return updated;
      }),
    remove: (id) =>
      transaction((record) => {
        const before = tasks.length;
        tasks = tasks.filter((task) => task.id !== id);
        if (tasks.length < before) record({ kind: "task", id, version: nextVersion(), row: null });
        return tasks.length < before;
      }),
    reset: () => {
      tasks = seeded(seed);
      nextId = seed.length + 1;
    },
  };
}

export const taskStore = createTaskStore();
