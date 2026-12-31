import type { Page } from "@playwright/test";
import {
  allowClientErrors,
  appHasBooted,
  attachRuntimeErrorGuard,
  expect,
  leaveUnanswered,
  requestsAreAnswered,
  test,
} from "./browser";
import { CANARY } from "./client-events";
import { mockChanges } from "./mock";
import { pageState } from "./page-state";

type Unanswered = Window & { answerNow?: () => void };

async function askForAnAnswerTheSpecHolds(page: Page): Promise<void> {
  await page.goto("./");
  await mockChanges(
    page,
    (seam) => {
      seam.worker.use(
        seam.http.untyped.get("*/held-probe", async () => {
          await new Promise<void>((answer) => {
            (window as Unanswered).answerNow = answer;
          });
          return new seam.HttpResponse(null, { status: 500 });
        }),
      );
    },
    null,
  );
  await page.evaluate(() => {
    void fetch("held-probe");
  });
  await page.waitForFunction(() => "answerNow" in window);
}

test("a clean visit records no client events", async ({ page }) => {
  await page.goto("./");
  await appHasBooted(page);
  await requestsAreAnswered(page);

  expect(await page.evaluate(() => window.clientEvents)).toEqual([]);
});

test("fails teardown on unapproved pageerror, console.error, and client event", async ({
  context,
}) => {
  const probe = await context.newPage();
  const finish = await attachRuntimeErrorGuard(probe);
  try {
    await probe.goto("./");
    await appHasBooted(probe);

    await probe.evaluate(() => {
      console.error("unexpected probe failure");
    });
    const [pageError] = await Promise.all([
      probe.waitForEvent("pageerror"),
      probe.evaluate((canary) => {
        setTimeout(() => {
          throw new TypeError(canary);
        });
      }, CANARY),
    ]);
    expect(pageError.message).toContain(CANARY);

    const events = await probe.evaluate(() => window.clientEvents);
    expect(events).toMatchObject([
      {
        kind: "uncaught",
        error: "TypeError",
        status: null,
        request_id: null,
      },
    ]);
    expect(JSON.stringify(events)).not.toContain(CANARY);

    await expect(finish({ flush: true, check: true })).rejects.toThrow(
      /Unexpected runtime errors during the spec:[\s\S]*- pageerror: TypeError:[\s\S]*- console\.error: unexpected probe failure[\s\S]*- client event: \{.*"kind":"uncaught".*"error":"TypeError"/,
    );
  } finally {
    await finish({ flush: false, check: false });
    await probe.close();
  }
});

test("captures client events across a reload even after the in-page buffer resets", async ({
  context,
}) => {
  const probe = await context.newPage();
  const finish = await attachRuntimeErrorGuard(probe);
  try {
    await probe.goto("./");
    await appHasBooted(probe);
    await Promise.all([
      probe.waitForEvent("pageerror"),
      probe.evaluate(() => {
        setTimeout(() => {
          throw new RangeError("before reload");
        });
      }),
    ]);

    await probe.reload();
    await appHasBooted(probe);
    expect(await probe.evaluate(() => window.clientEvents)).toEqual([]);

    await expect(finish({ flush: true, check: true })).rejects.toThrow(
      /Unexpected runtime errors during the spec:[\s\S]*- pageerror: RangeError: before reload[\s\S]*- client event: \{.*"kind":"uncaught".*"error":"RangeError"/,
    );
  } finally {
    await finish({ flush: false, check: false });
    await probe.close();
  }
});

test("fails when an allowed error occurs more times than permitted", async ({ context }) => {
  const probe = await context.newPage();
  const finish = await attachRuntimeErrorGuard(probe);
  try {
    allowClientErrors(probe, {
      consoleErrors: [{ matches: /expected warning/, count: 1 }],
    });
    await probe.goto("./");
    await appHasBooted(probe);

    await probe.evaluate(() => {
      console.error("expected warning once");
      console.error("expected warning twice");
    });

    await expect(finish({ flush: true, check: true })).rejects.toThrow(
      /Unexpected runtime errors during the spec:\n- console\.error: expected warning twice\n/,
    );
  } finally {
    await finish({ flush: false, check: false });
    await probe.close();
  }
});

test("reports recorded errors even after the page closes and refuses unmanaged pages", async ({
  context,
}) => {
  const unmanaged = await context.newPage();
  try {
    expect(() => allowClientErrors(unmanaged, { consoleErrors: ["x"] })).toThrow(
      /requires a page from e2e\/browser\.ts/,
    );
  } finally {
    await unmanaged.close();
  }

  const probe = await context.newPage();
  const finish = await attachRuntimeErrorGuard(probe);
  try {
    await probe.goto("./");
    await appHasBooted(probe);
    await Promise.all([
      probe.waitForEvent("console", (message) => message.type() === "error"),
      probe.evaluate(() => {
        console.error("before page close");
      }),
    ]);
    await probe.close();

    await expect(finish({ flush: true, check: true })).rejects.toThrow(
      /Unexpected runtime errors during the spec:\n- console\.error: before page close\n/,
    );
  } finally {
    await finish({ flush: false, check: false });
  }
});

test("judges a page that navigates while the spec ends", async ({ context }) => {
  const probe = await context.newPage();
  const finish = await attachRuntimeErrorGuard(probe);
  try {
    await probe.goto("./");
    await appHasBooted(probe);
    await probe.evaluate(() => {
      setTimeout(() => location.reload(), 0);
    });

    await finish({ flush: true, check: true });
  } finally {
    await finish({ flush: false, check: false });
    await probe.close();
  }
});

test("judges a refusal that answers after the last assertion", async ({ context }) => {
  const probe = await context.newPage();
  const finish = await attachRuntimeErrorGuard(probe);
  try {
    await askForAnAnswerTheSpecHolds(probe);

    const judged = expect(finish({ flush: true, check: true })).rejects.toThrow(
      /Unexpected runtime errors during the spec:\n- console\.error: .*status of 500/,
    );
    await probe.evaluate(() => (window as Unanswered).answerNow?.());

    await judged;
  } finally {
    await finish({ flush: false, check: false });
    await probe.close();
  }
});

test("fails a spec that ends with a request that has no answer", async ({ context }) => {
  const probe = await context.newPage();
  const finish = await attachRuntimeErrorGuard(probe);
  try {
    await askForAnAnswerTheSpecHolds(probe);

    await expect(finish({ flush: "at once", check: true })).rejects.toThrow(
      /a request this spec started has no answer[\s\S]*GET [^\s"]*\/held-probe/,
    );
  } finally {
    await finish({ flush: false, check: false });
    await probe.close();
  }
});

test("lets a spec end with a request that it holds on purpose", async ({ context }) => {
  const probe = await context.newPage();
  const finish = await attachRuntimeErrorGuard(probe);
  try {
    leaveUnanswered(probe, /\/held-probe$/);
    await askForAnAnswerTheSpecHolds(probe);

    await finish({ flush: true, check: true });
  } finally {
    await finish({ flush: false, check: false });
    await probe.close();
  }
});

test("a page clock leaves each frame to the browser", async ({ page }) => {
  await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
  await page.goto("./");
  await appHasBooted(page);
  await page.setContent(
    `<div id="rows" style="height:50px;overflow-y:auto"><div style="height:400px">tall</div></div>`,
  );
  await page.clock.pauseAt(new Date("2026-01-01T01:00:00Z"));

  const drawn = await page.locator("#rows").evaluate(
    (rows) =>
      new Promise<{ order: string[]; stamp: number; now: number }>((resolve) => {
        const order: string[] = [];
        rows.addEventListener("scroll", () => order.push("scroll"), { once: true });
        rows.scrollTop = 100;
        requestAnimationFrame((stamp) => {
          order.push("frame");
          resolve({ order, stamp, now: performance.now() });
        });
      }),
  );

  expect(drawn.order).toEqual(["scroll", "frame"]);
  expect(drawn.stamp).toBe(drawn.now);
});

test("refuses a first page clock call after the page loaded", async ({ page }) => {
  await page.goto("./");

  await expect(page.clock.install()).rejects.toThrow(/before page\.goto/);
  await expect(page.clock.setFixedTime(new Date("2026-01-01T00:00:00Z"))).rejects.toThrow(
    /before page\.goto/,
  );
});

test("a page clock that comes before the page clears each timer of the page", async ({ page }) => {
  await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
  await page.goto("./");
  await appHasBooted(page);
  await page.evaluate(() => {
    const held = window as { fired?: boolean; timer?: number };
    held.fired = false;
    held.timer = window.setTimeout(() => {
      held.fired = true;
    }, 1000);
  });

  await page.evaluate(() => window.clearTimeout((window as { timer?: number }).timer));
  await page.clock.runFor(2000);

  expect(await page.evaluate(() => (window as { fired?: boolean }).fired)).toBe(false);
});

test("a failed test's page state names the focus and each scroll position", async ({ page }) => {
  await page.goto("./");
  await page.setContent(
    `<main><div aria-label="rows" style="height:50px;overflow-y:auto"><div style="height:400px">tall</div></div><textarea aria-label="Ask"></textarea></main>`,
  );
  await page.getByLabel("rows").evaluate((element) => {
    element.scrollTop = 120;
  });
  await page.getByLabel("Ask").focus();

  const state = await pageState(page);

  expect(state).toContain('focus: textarea "Ask"');
  expect(state).toContain('div "rows": scrollTop 120 of 350');
});
