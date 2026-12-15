import { configureSync, getConsoleSink, getLogger, type LogRecord } from "@logtape/logtape";
import { ApiError, clientEventsApi } from "@/api/client";
import type { ClientEvent, ClientEvents, FirstDraw } from "@/api/types";
import { router } from "@/router";

export type RecordClientEvent = (kind: ClientEvent["kind"], error: unknown) => void;
export type ClientEventListener = (event: ClientEvent) => void;

declare global {
  interface Window {
    clientEvents?: readonly ClientEvent[];
    onClientEvent?: ClientEventListener;
  }
}

const CATEGORY = ["app", "client-events"];
const UNDELIVERABLE = [...CATEGORY, "undeliverable"];
const MAX_PER_PAGE = 20;
const MAX_RECORDED = 200;
const DRAWS_PER_BATCH = 20;

function clientEventFor(kind: ClientEvent["kind"], error: unknown): ClientEvent {
  const refused = error instanceof ApiError ? error : null;
  return {
    kind,
    route: router.state.matches.at(-1)?.routeId ?? null,
    error: error instanceof Error ? error.name : typeof error,
    status: refused?.status ?? null,
    request_id: refused?.requestId ?? null,
  };
}

function deliver(events: ClientEvents["events"]): void {
  clientEventsApi.record({ events }).catch((failure: unknown) => {
    getLogger(UNDELIVERABLE).error("client event undeliverable", { events, failure });
  });
}

export function startFirstDraws(tab: Window): (draw: FirstDraw) => void {
  const held: FirstDraw[] = [];
  const flush = () => {
    if (held.length > 0) deliver(held.splice(0));
  };
  tab.addEventListener("pagehide", flush);
  tab.document.addEventListener("visibilitychange", () => {
    if (tab.document.visibilityState === "hidden") flush();
  });
  return (draw) => {
    held.push(draw);
    if (held.length >= DRAWS_PER_BATCH) flush();
  };
}

function sendToBackend(record: LogRecord): void {
  const { event } = record.properties as { event: ClientEvent };
  deliver([event]);
}

function remember(tab: Window, recorded: ClientEvent[], event: ClientEvent): void {
  if (recorded.length < MAX_RECORDED) {
    recorded.push(event);
  }
  tab.onClientEvent?.(event);
}

export function startClientEvents(tab: Window = window): RecordClientEvent {
  configureSync({
    reset: true,
    sinks: { backend: sendToBackend, console: getConsoleSink() },
    loggers: [
      {
        category: CATEGORY,
        sinks: import.meta.env.DEV ? ["backend", "console"] : ["backend"],
        lowestLevel: "warning",
      },
      { category: UNDELIVERABLE, sinks: ["console"], parentSinks: "override" },
      { category: ["logtape", "meta"], sinks: ["console"], lowestLevel: "warning" },
    ],
  });
  const logger = getLogger(CATEGORY);
  const sent = new Set<string>();
  const recorded: ClientEvent[] = [];
  tab.clientEvents = recorded;
  return (kind, error) => {
    const event = clientEventFor(kind, error);
    remember(tab, recorded, event);
    const fingerprint = `${event.kind} ${event.error} ${event.route} ${event.status}`;
    if (sent.has(fingerprint) || sent.size >= MAX_PER_PAGE) {
      return;
    }
    sent.add(fingerprint);
    logger.warn("client event", { event });
  };
}
