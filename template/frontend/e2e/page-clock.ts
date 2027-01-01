import type { BrowserContext } from "@playwright/test";

const CLOCK_CALLS = [
  "fastForward",
  "install",
  "pauseAt",
  "resume",
  "runFor",
  "setFixedTime",
  "setSystemTime",
] as const;

type ClockCall = (...passed: unknown[]) => Promise<void>;

const refusing = new WeakSet<BrowserContext>();

export function refuseALatePageClock(context: BrowserContext): void {
  if (refusing.has(context)) {
    return;
  }
  refusing.add(context);
  const clock = context.clock as unknown as Record<(typeof CLOCK_CALLS)[number], ClockCall>;
  let faked = false;
  for (const name of CLOCK_CALLS) {
    const call = clock[name].bind(clock);
    clock[name] = async (...passed) => {
      const loaded = context.pages().find((page) => page.url() !== "about:blank");
      if (!faked && loaded !== undefined) {
        throw new Error(
          `page.clock.${name}() is the first clock call, and it comes after ${loaded.url()} loaded. The page can then never clear a timer that it started before. Call page.clock.install() before page.goto().`,
        );
      }
      faked = true;
      await call(...passed);
    };
  }
}
