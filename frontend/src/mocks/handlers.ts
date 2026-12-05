import { changeHandlers } from "@/mocks/changes";
import { acceptsClientEvents } from "@/mocks/client-events";
import { http } from "@/mocks/http";
import { jobHandlers, jobStore } from "@/mocks/jobs";
import { resetLedger } from "@/mocks/ledger";
import { PAGE_MAX, pageAtMost } from "@/mocks/pages";
import { resetTasks, taskHandlers } from "@/mocks/tasks";

export const handlers = [
  ...taskHandlers,
  ...jobHandlers,
  ...changeHandlers,

  http.post("/client-events", async ({ request, response }) =>
    acceptsClientEvents(await request.json())
      ? response(204).empty()
      : response(422).json({ detail: [{ loc: ["body"], msg: "refused", type: "value_error" }] }),
  ),
];

export function resetMockState(): void {
  pageAtMost(PAGE_MAX);
  resetTasks();
  jobStore.reset();
  resetLedger();
}
