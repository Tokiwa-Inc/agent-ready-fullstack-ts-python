import {
  test as base,
  type ConsoleMessage,
  expect,
  type Locator,
  type Page,
} from "@playwright/test";
import type { ClientEvent } from "../src/api/types";
import { type RequestAnswers, watchRequestAnswers } from "./answered-requests";
import { keepBrowserFrames } from "./browser-frames";
import { refuseALatePageClock } from "./page-clock";
import { PAGE_STATE, pageState } from "./page-state";
import { type AllowedClientErrors, RuntimeErrorGuard, type TextMatcher } from "./runtime-errors";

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
  readonly flush: boolean | "at once";
  readonly check: boolean;
}) => Promise<void>;

const guards = new WeakMap<Page, { errors: RuntimeErrorGuard; answers: RequestAnswers }>();

function guarded(page: Page, caller: string) {
  const found = guards.get(page);
  if (found === undefined) {
    throw new Error(`${caller} requires a page from e2e/browser.ts`);
  }
  return found;
}

export function allowClientErrors(page: Page, allowed: AllowedClientErrors): void {
  guarded(page, "allowClientErrors").errors.allow(allowed);
}

export function leaveUnanswered(page: Page, ...matchers: TextMatcher[]): void {
  guarded(page, "leaveUnanswered").answers.leave(matchers);
}

export async function appHasBooted(page: Page): Promise<void> {
  await page.locator("#root > *").first().waitFor();
}

export async function onceDrawn(set: Locator, drawnWith: Locator = set): Promise<Locator> {
  await expect(drawnWith.first()).toBeAttached();
  return set;
}

export async function requestsAreAnswered(page: Page): Promise<void> {
  await guarded(page, "requestsAreAnswered").answers.settled();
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
  await keepBrowserFrames(page.context());
  refuseALatePageClock(page.context());
  const answers = watchRequestAnswers(page);
  guards.set(page, { errors: guard, answers });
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
      if (options.flush === "at once") {
        answers.answered();
      } else if (options.flush && !page.isClosed()) {
        await answers.settled();
      }
    } catch (error: unknown) {
      flushFailed = true;
      flushFailure = error;
    } finally {
      page.off("pageerror", onPageError);
      page.off("console", onConsole);
      answers.stop();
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
      try {
        if (testInfo.status !== testInfo.expectedStatus && !page.isClosed()) {
          await testInfo.attach(PAGE_STATE, {
            body: await pageState(page),
            contentType: "text/plain",
          });
        }
      } finally {
        await finish({
          flush: !page.isClosed() && testInfo.status === "passed",
          check: testInfo.status !== "interrupted",
        });
      }
    }
  },
});
