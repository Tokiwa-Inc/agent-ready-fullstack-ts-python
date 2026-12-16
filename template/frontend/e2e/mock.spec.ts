import { allowClientErrors, expect, test } from "./browser";
import { mockChangesFromTheStart, mockTimePasses } from "./mock";

const REFUSED = "The tasks are not reachable";

test("a spec's mock answer reaches a read alone and a read inside a group", async ({
  page,
  baseURL,
}) => {
  if (baseURL === undefined) throw new Error("the spec needs the server address");
  allowClientErrors(page, {
    consoleErrors: [{ matches: /status of 500/, count: "every" }],
    clientEvents: [{ kind: "query", route: "/", error: "ApiError", status: 500 }],
  });
  await mockChangesFromTheStart(
    page,
    (seam, detail) =>
      seam.worker.use(seam.http.get("/tasks", ({ response }) => response(500).json({ detail }))),
    REFUSED,
  );
  await page.goto("./");

  await expect(page.getByRole("alert")).toBeVisible();
  const statuses = await page.evaluate(async (api) => {
    const alone = await fetch(`${api}/tasks`);
    const group = (await (await fetch(`${api}/reads?part=/tasks`)).json()) as {
      parts: { status: number; body: string }[];
    };
    const [part] = group.parts;
    if (part === undefined) throw new Error("the group of reads answered no part");
    return { alone: alone.status, grouped: part.status, said: JSON.parse(part.body).detail };
  }, new URL("api", baseURL).pathname);
  expect(statuses).toEqual({ alone: 500, grouped: 500, said: REFUSED });
});

test("the mock clock moves only when a spec moves it", async ({ page }) => {
  await page.goto("./");
  await expect(page.getByRole("heading", { name: "Tasks" })).toBeVisible();

  const now = () =>
    page.evaluate(() => {
      if (window.msw === undefined) throw new Error("this page runs no mock seam");
      return window.msw.moves.now();
    });
  const before = await now();
  await mockTimePasses(page, 60_000);

  expect((await now()) - before).toBe(60_000);
});
