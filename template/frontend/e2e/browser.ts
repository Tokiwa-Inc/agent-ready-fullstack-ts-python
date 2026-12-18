import { test as base, type ConsoleMessage, type Page } from "@playwright/test";
import type { ClientEvent } from "../src/api/types";
import { PAGE_STATE, pageState } from "./page-state";
import { type AllowedClientErrors, RuntimeErrorGuard } from "./runtime-errors";

export { expect } from "@playwright/test";
export type {
  AllowedClientErrors,
  ClientEventAllowance,
  ClientEventFields,
  TextAllowance,
  TextMatcher,
  UnexpectedRuntimeErrors,
} from "./runtime-errors";

export type GuardFinish = (options: {
  readonly flush: boolean;
  readonly check: boolean;
}) => Promise<void>;

const guards = new WeakMap<Page, RuntimeErrorGuard>();

export function allowClientErrors(page: Page, allowed: AllowedClientErrors): void {
  const guard = guards.get(page);
  if (guard === undefined) {
    throw new Error("allowClientErrors requires a page from e2e/browser.ts");
  }
  guard.allow(allowed);
}

export async function attachRuntimeErrorGuard(page: Page): Promise<GuardFinish> {
  const guard = new RuntimeErrorGuard();
  const onPageError = (error: Error) => guard.recordPageError(error);
  const onConsole = (message: ConsoleMessage) => {
    if (message.type() === "error") {
      guard.recordConsoleError(message.text());
    }
  };
  await page.exposeFunction("onClientEvent", (event: ClientEvent) => {
    guard.recordClientEvent(event);
  });
  guards.set(page, guard);
  page.on("pageerror", onPageError);
  page.on("console", onConsole);
  let finished = false;
  return async (options) => {
    if (finished) {
      return;
    }
    finished = true;
    let flushFailure: unknown;
    let flushFailed = false;
    try {
      if (options.flush && !page.isClosed()) {
        await page.evaluate(() => undefined);
      }
    } catch (error: unknown) {
      flushFailed = true;
      flushFailure = error;
    } finally {
      page.off("pageerror", onPageError);
      page.off("console", onConsole);
      guards.delete(page);
    }
    if (options.check) {
      guard.assertClean();
    }
    if (flushFailed) {
      throw flushFailure;
    }
  };
}

export const test = base.extend({
  page: async ({ page }, use, testInfo) => {
    const finish = await attachRuntimeErrorGuard(page);
    try {
      await use(page);
    } finally {
      if (testInfo.status !== testInfo.expectedStatus && !page.isClosed()) {
        await testInfo.attach(PAGE_STATE, {
          body: await pageState(page),
          contentType: "text/plain",
        });
      }
      await finish({
        flush: !page.isClosed() && testInfo.status === "passed",
        check: testInfo.status !== "interrupted",
      });
    }
  },
});
