import { QueryClientProvider } from "@tanstack/react-query";
import { act, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { Changes } from "@/api/changes";
import { PerQueryScreen } from "@/components/per-query-screen";
import { ReplicaScreen } from "@/components/replica-screen";
import { jobStore } from "@/mocks/jobs";
import { currentVersion, follow, holdTheStream, releaseTheStream } from "@/mocks/ledger";
import { createDbReplica, DbReplicaProvider, DbReplicaScreen } from "@/replica/db-replica";
import { createMapReplica, ReplicaProvider } from "@/replica/replica-provider";
import { followAsQueries } from "@/streams/changes";
import {
  countReads,
  disagreements,
  focus,
  gate,
  rendered,
  tasksHeldAtTheirSnapshot,
  tasksPartLeavesThenHeld,
} from "./views.tsx";

const actEnvironment = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };

beforeEach(() => {
  actEnvironment.IS_REACT_ACT_ENVIRONMENT = false;
});

afterEach(() => {
  actEnvironment.IS_REACT_ACT_ENVIRONMENT = true;
});

const followFromNow = (changed: (changes: Changes) => void) => follow(currentVersion(), changed);

async function drawn(): Promise<void> {
  await screen.findByText("Closing…");
  await screen.findByText("Run the app in mock mode");
}

function rowDone(id: string): string | undefined {
  return document.querySelector<HTMLElement>(`[data-task="${id}"]`)?.dataset.done;
}

describe("one cache entry for each query", () => {
  it.fails("draws two moments when a server event's second read is held back", async () => {
    const job = jobStore.pending("close a task", "2");
    const { client, view } = rendered(<PerQueryScreen jobId={job.id} />);
    const stop = followAsQueries(client, followFromNow);
    await drawn();
    const release = gate();
    tasksPartLeavesThenHeld(release.opened);
    const watch = disagreements(view.container);

    await act(async () => jobStore.close(job.id));
    await screen.findByText("Closed task 2");
    release.open();
    await waitFor(() => expect(rowDone("2")).toBe("true"));
    watch.stop();
    stop();

    expect(watch.seen).toEqual([]);
  });

  it.fails("draws two moments when one group answers two parts from two snapshots", async () => {
    const job = jobStore.pending("close a task", "2");
    const { client, view } = rendered(<PerQueryScreen jobId={job.id} />);
    const stop = followAsQueries(client, followFromNow);
    await drawn();
    const release = gate();
    const tasks = tasksHeldAtTheirSnapshot(release.opened);
    const watch = disagreements(view.container);

    await focus();
    await waitFor(() => expect(tasks.calls()).toBe(1));
    await act(async () => jobStore.close(job.id));
    release.open();
    await screen.findByText("Closed task 2");
    await waitFor(() => expect(rowDone("2")).toBe("true"));
    watch.stop();
    stop();

    expect(watch.seen).toEqual([]);
  });
});

type Design = {
  held: () => { replica: { close: () => void } };
  screen: (held: never, jobId: string) => ReactNode;
};

const DESIGNS: Array<[string, Design]> = [
  [
    "a store of its own",
    {
      held: () => createMapReplica(follow),
      screen: (held: ReturnType<typeof createMapReplica>, jobId: string) => (
        <ReplicaProvider held={held}>
          <ReplicaScreen jobId={jobId} />
        </ReplicaProvider>
      ),
    } as Design,
  ],
  [
    "a TanStack DB collection",
    {
      held: () => createDbReplica(follow),
      screen: (held: ReturnType<typeof createDbReplica>, jobId: string) => (
        <DbReplicaProvider held={held}>
          <DbReplicaScreen jobId={jobId} />
        </DbReplicaProvider>
      ),
    } as Design,
  ],
];

describe.each(DESIGNS)("one replica at one version, in %s", (_name, design) => {
  function replicaScreen(jobId: string) {
    const held = design.held();
    const out = rendered(design.screen(held as never, jobId));
    return { ...out, held };
  }

  it("applies a server event to both views at once, and reads nothing for it", async () => {
    const job = jobStore.pending("close a task", "2");
    const { view, held } = replicaScreen(job.id);
    await drawn();
    const release = gate();
    const tasks = tasksPartLeavesThenHeld(release.opened);
    const watch = disagreements(view.container);
    const counted = countReads();

    await act(async () => jobStore.close(job.id));
    await screen.findByText("Closed task 2");
    release.open();
    watch.stop();
    counted.stop();
    held.replica.close();

    expect(watch.seen).toEqual([]);
    expect(rowDone("2")).toBe("true");
    expect(counted.reads).toEqual([]);
    expect(tasks.calls()).toBe(0);
  });

  it("holds a read that is newer than the replica until the events before it arrive", async () => {
    const other = jobStore.pending("close a task", "3");
    const job = jobStore.pending("close a task", "2");
    const held = design.held();
    const screenOf = (jobId: string) => design.screen(held as never, jobId);
    const { view } = rendered(screenOf(other.id));
    await drawn();
    const watch = disagreements(view.container);
    holdTheStream();
    await act(async () => jobStore.close(job.id));
    const counted = countReads();

    view.rerender(
      <QueryClientProvider client={view.client}>{screenOf(job.id)}</QueryClientProvider>,
    );
    await waitFor(() => expect(counted.reads).toEqual([`/api/jobs/${job.id}`]));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.queryByText("Closed task 2")).not.toBeInTheDocument();
    expect(rowDone("2")).toBe("false");
    releaseTheStream();
    await screen.findByText("Closed task 2");
    watch.stop();
    counted.stop();
    held.replica.close();

    expect(watch.seen).toEqual([]);
    expect(rowDone("2")).toBe("true");
  });

  it("keeps an event when a read from before it lands after it", async () => {
    const job = jobStore.pending("close a task", "2");
    const { view, held } = replicaScreen(job.id);
    await drawn();
    const release = gate();
    const tasks = tasksHeldAtTheirSnapshot(release.opened);
    const watch = disagreements(view.container);

    await focus();
    await waitFor(() => expect(tasks.calls()).toBe(1));
    await act(async () => jobStore.close(job.id));
    await screen.findByText("Closed task 2");
    await act(async () => release.open());
    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)));
    watch.stop();
    held.replica.close();

    expect(watch.seen).toEqual([]);
    expect(rowDone("2")).toBe("true");
  });
});
