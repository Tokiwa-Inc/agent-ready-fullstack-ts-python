import { getResponse, passthrough, RequestHandler } from "msw";
import { expect, it, vi } from "vitest";
import { worker } from "@/mocks/browser";
import { handlers } from "@/mocks/handlers";

vi.mock("msw/browser", async () => {
  const { setupServer } = await import("msw/node");
  return { setupWorker: setupServer };
});

it("passes only the app's built assets to the server before consulting the API handlers", async () => {
  const routes = worker
    .listHandlers()
    .filter((route): route is RequestHandler => route instanceof RequestHandler);
  const first = handlers[0];
  if (first === undefined) throw new Error("the mock API needs a route");
  const consulted = vi.spyOn(first, "run");
  try {
    const base = new URL(import.meta.env.BASE_URL, window.location.href);
    const asset = new URL("assets/view.js", base);
    const response = await getResponse(routes, new Request(asset));
    expect(consulted).not.toHaveBeenCalled();
    expect(response?.statusText).toBe(passthrough().statusText);

    await getResponse(routes, new Request(new URL("api/assets/view.js", base)));
    expect(consulted).toHaveBeenCalledOnce();
    await getResponse(routes, new Request(new URL(asset.pathname, "https://other.example")));
    expect(consulted).toHaveBeenCalledTimes(2);
  } finally {
    consulted.mockRestore();
  }
});
