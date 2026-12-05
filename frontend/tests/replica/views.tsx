import { focusManager, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter } from "@tanstack/react-router";
import { act, render } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { onTestFinished } from "vitest";
import { API_BASE_URL } from "@/api/base";
import { server } from "@/mocks/node";
import { taskStore } from "@/mocks/store";
import { createQueryClient, followNavigations } from "@/query-client";

const NETWORK_MS = 20;

export function rendered(ui: ReactNode) {
  const client = createQueryClient(() => undefined);
  const router = createRouter({ routeTree: createRootRoute(), history: createMemoryHistory() });
  onTestFinished(followNavigations(router, client));
  const rendered = render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
  return { client, view: { ...rendered, client } };
}

export function disagreements(root: HTMLElement): {
  seen: string[];
  frames: number;
  stop: () => void;
} {
  const seen: string[] = [];
  const watch: { seen: string[]; frames: number; stop: () => void } = {
    seen,
    frames: 0,
    stop: () => undefined,
  };
  const check = () => {
    watch.frames += 1;
    for (const job of root.querySelectorAll<HTMLElement>("[data-job-task]")) {
      const row = root.querySelector<HTMLElement>(`[data-task="${job.dataset.jobTask}"]`);
      if (row !== null && row.dataset.done !== job.dataset.closed) {
        seen.push(
          `job ${job.dataset.job} says closed=${job.dataset.closed}, and task ${job.dataset.jobTask} says done=${row.dataset.done}`,
        );
      }
    }
  };
  const observer = new MutationObserver(check);
  observer.observe(root, { subtree: true, childList: true, attributes: true, characterData: true });
  watch.stop = () => observer.disconnect();
  return watch;
}

export function countReads(): { reads: string[]; stop: () => void } {
  const reads: string[] = [];
  const listener = ({ request }: { request: Request }) => {
    if (request.method === "GET")
      reads.push(new URL(request.url).pathname + new URL(request.url).search);
  };
  server.events.on("request:start", listener);
  return { reads, stop: () => server.events.removeListener("request:start", listener) };
}

export function gate(): { open: () => void; opened: Promise<void> } {
  let open: () => void = () => undefined;
  const opened = new Promise<void>((resolve) => {
    open = resolve;
  });
  return { open, opened };
}

export function tasksPartLeavesThenHeld(release: Promise<void>): { calls: () => number } {
  let calls = 0;
  server.use(
    http.get(`${API_BASE_URL}/tasks`, async () => {
      calls += 1;
      if (calls === 1) return HttpResponse.error();
      const page = taskStore.list(null);
      await release;
      return HttpResponse.json(page);
    }),
  );
  return { calls: () => calls };
}

export function tasksHeldAtTheirSnapshot(release: Promise<void>): { calls: () => number } {
  let calls = 0;
  server.use(
    http.get(`${API_BASE_URL}/tasks`, async () => {
      calls += 1;
      const page = taskStore.list(null);
      await (calls === 1 ? release : new Promise((resolve) => setTimeout(resolve, NETWORK_MS)));
      return HttpResponse.json(page);
    }),
  );
  return { calls: () => calls };
}

export async function focus(): Promise<void> {
  await act(async () => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
}
