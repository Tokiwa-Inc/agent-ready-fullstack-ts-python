import { http, passthrough } from "msw";
import { setupWorker } from "msw/browser";
import { handlers } from "@/mocks/handlers";
import { answersReads } from "@/mocks/reads";

export const worker = setupWorker(
  http.get(`${import.meta.env.BASE_URL}assets/*`, () => passthrough()),
  ...handlers,
  answersReads(() => worker.listHandlers()),
);
