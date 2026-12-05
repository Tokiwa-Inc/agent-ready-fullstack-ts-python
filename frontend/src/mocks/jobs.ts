import type { VersionedJob, VersionedJobRead } from "@/api/changes";
import type { Job } from "@/api/jobs";
import { http } from "@/mocks/http";
import { currentVersion, nextVersion, transaction } from "@/mocks/ledger";
import { taskStore } from "@/mocks/store";

export interface JobStore {
  ended: (kind: string, outcome: Job["outcome"]) => Job;
  pending: (kind: string, task: string) => VersionedJob;
  close: (id: string) => void;
  read: (id: string) => VersionedJobRead | null;
  reset: () => void;
}

export function createJobStore(): JobStore {
  let jobs = new Map<string, VersionedJob>();
  let nextId = 1;

  const written = (job: VersionedJob) =>
    transaction((record) => {
      const stored = { ...job, version: nextVersion() };
      jobs.set(job.id, stored);
      record({ kind: "job", id: job.id, version: stored.version, row: stored });
      return stored;
    });

  return {
    ended: (kind, outcome) => {
      const id = String(nextId);
      nextId += 1;
      written({ id, kind, state: "done", outcome, failure: null, task: null, version: 0 });
      return { id, kind, state: "pending", outcome: null, failure: null };
    },
    pending: (kind, task) => {
      const id = String(nextId);
      nextId += 1;
      return written({
        id,
        kind,
        state: "pending",
        outcome: null,
        failure: null,
        task,
        version: 0,
      });
    },
    close: (id) =>
      transaction(() => {
        const job = jobs.get(id);
        if (job?.task == null) throw new Error(`job ${id} closes no task`);
        const closed = taskStore.update(job.task, { done: true }) !== null;
        written({ ...job, state: "done", outcome: { closed } });
      }),
    read: (id) => {
      const job = jobs.get(id);
      return job === undefined ? null : { ...job, at: currentVersion() };
    },
    reset: () => {
      jobs = new Map();
      nextId = 1;
    },
  };
}

export const jobStore = createJobStore();

export const jobHandlers = [
  http.get("/jobs/{id}", ({ params, response }) => {
    const job = jobStore.read(params.id);
    return job === null ? response(404).json({ detail: "Job not found" }) : response(200).json(job);
  }),
];
