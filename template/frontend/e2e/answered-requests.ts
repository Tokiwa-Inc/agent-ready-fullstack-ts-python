import { expect, type Page, type Request, type Response } from "@playwright/test";
import { compileTextMatcher, type TextMatcher } from "./runtime-errors";

export type RequestAnswers = {
  readonly leave: (matchers: readonly TextMatcher[]) => void;
  readonly settled: () => Promise<void>;
  readonly answered: () => void;
  readonly stop: () => void;
};

const STREAM = "text/event-stream";
const UNANSWERED =
  "a request this spec started has no answer. Answer it, or name one you hold on purpose with leaveUnanswered(page, ...)";

export function watchRequestAnswers(page: Page): RequestAnswers {
  const unanswered = new Set<Request>();
  const left: ((url: string) => boolean)[] = [];
  const onRequest = (request: Request) => {
    unanswered.add(request);
  };
  const onAnswer = (request: Request) => {
    unanswered.delete(request);
  };
  const onResponse = (response: Response) => {
    if (response.headers()["content-type"]?.startsWith(STREAM)) {
      onAnswer(response.request());
    }
  };
  page.on("request", onRequest);
  page.on("requestfinished", onAnswer);
  page.on("requestfailed", onAnswer);
  page.on("response", onResponse);
  const awaited = () =>
    [...unanswered]
      .filter((request) => !left.some((matches) => matches(request.url())))
      .map((request) => `${request.method()} ${request.url()}`);
  return {
    leave: (matchers) => {
      if (matchers.length === 0) {
        throw new Error("leaveUnanswered requires at least one matcher");
      }
      left.push(...matchers.map(compileTextMatcher));
    },
    settled: async () => {
      await expect
        .poll(
          async () => {
            await page.waitForLoadState("load");
            await page.locator(":root").waitFor({ state: "attached" });
            return awaited();
          },
          { message: UNANSWERED },
        )
        .toEqual([]);
    },
    answered: () => {
      expect(awaited(), UNANSWERED).toEqual([]);
    },
    stop: () => {
      page.off("request", onRequest);
      page.off("requestfinished", onAnswer);
      page.off("requestfailed", onAnswer);
      page.off("response", onResponse);
    },
  };
}
