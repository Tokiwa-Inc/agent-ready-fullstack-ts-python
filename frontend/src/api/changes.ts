import type { Job } from "@/api/jobs";
import type { Task } from "@/api/tasks";

export type VersionedTask = Task & { seq: number; version: number };
export type VersionedJob = Job & { task: string | null; version: number };

export type Change =
  | { kind: "task"; id: string; version: number; row: VersionedTask | null }
  | { kind: "job"; id: string; version: number; row: VersionedJob | null };

export type Changes = { version: number; changes: readonly Change[] };

export type VersionedTaskPage = { tasks: VersionedTask[]; next: string | null; at: number };
export type VersionedJobRead = VersionedJob & { at: number };

export type Follow = (after: number, changed: (changes: Changes) => void) => () => void;
