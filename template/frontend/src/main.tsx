import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { API_BASE_URL } from "@/api/base";
import { AppProviders } from "@/app-providers";
import { BUILD_FILE, followTheDeployedBuild } from "@/build";
import { startClientEvents, startFirstDraws } from "@/client-events";
import { apiTimings, measureFirstDraws } from "@/first-draws";
import { reloadOnceOnMissingChunk } from "@/missing-chunk";
import { createQueryClient, followNavigations } from "@/query-client";
import { router } from "@/router";
import "@/index.css";

async function enableMocking(): Promise<void> {
  if (import.meta.env.VITE_ENABLE_MSW !== "true") {
    return;
  }
  const [{ worker }, { openTheMockSeam }] = await Promise.all([
    import("@/mocks/browser"),
    import("@/mocks/seam"),
  ]);
  await openTheMockSeam(worker, import.meta.env.VITE_MOCK_MOVES === "held", () =>
    worker.start({
      onUnhandledRequest: "warn",
      serviceWorker: { url: `${import.meta.env.BASE_URL}mockServiceWorker.js` },
    }),
  );
}

const rootElement = document.getElementById("root");
if (rootElement === null) {
  throw new Error("index.html is missing the #root element");
}

const record = startClientEvents();
window.addEventListener("error", (event) => record("uncaught", event.error));
window.addEventListener("unhandledrejection", (event) => record("uncaught", event.reason));
reloadOnceOnMissingChunk(window, () => sessionStorage, import.meta.url);

const queryClient = createQueryClient(record);
followNavigations(router, queryClient);
measureFirstDraws({
  router,
  queryClient,
  timings: apiTimings(new URL(API_BASE_URL, window.location.href), ["/client-events"]),
  now: () => performance.now(),
  send: startFirstDraws(window),
});
if (!import.meta.env.DEV) {
  followTheDeployedBuild({
    router,
    tab: window,
    session: () => sessionStorage,
    record,
    build: {
      running: import.meta.url,
      file: new URL(`${import.meta.env.BASE_URL}${BUILD_FILE}`, window.location.href),
    },
  });
}

await enableMocking();

createRoot(rootElement, { onCaughtError: (error) => record("caught", error) }).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <AppProviders>
        <RouterProvider router={router} />
      </AppProviders>
    </QueryClientProvider>
  </StrictMode>,
);
