import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig, devices } from "@playwright/test";
import { HANG_GUARD_MS } from "./hang-guard.ts";

// From the environment for the same reason BACKEND_PORT and FRONTEND_PORT are: a
// second checkout is a normal way to work, and this run binds a port of its own.
const PORT = Number(process.env.PREVIEW_PORT ?? 4173);

// Served from a subdirectory rather than the domain root, because plenty of
// hosts do that and everything which only works at "/" fails here: the service
// worker's registration URL and therefore its scope, the API paths it can
// intercept, the router's basepath. All of them pass at the root, which is what
// makes the root the weaker test.
const BASE_PATH = "/preview/";
const E2E_OUT_DIR = "dist-e2e";
const E2E_PREBUILT =
  process.env.E2E_PREBUILT === "1" &&
  existsSync(fileURLToPath(new URL(`./${E2E_OUT_DIR}/index.html`, import.meta.url)));
const PREVIEW_COMMAND =
  `pnpm preview --base="${BASE_PATH}" --outDir ${E2E_OUT_DIR} --port ${PORT} --strictPort`;

export default defineConfig({
  testDir: "./e2e",
  timeout: HANG_GUARD_MS,
  expect: { timeout: HANG_GUARD_MS },
  // The live-mode spec needs both halves running and has its own config.
  testIgnore: "**/*.live.spec.ts",
  fullyParallel: true,
  reporter: "list",
  use: {
    baseURL: `http://localhost:${PORT}${BASE_PATH}`,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    // --base is needed on both: build stamps it into the asset URLs, preview
    // decides which path those assets are actually served from.
    command: E2E_PREBUILT
      ? PREVIEW_COMMAND
      : `pnpm build:e2e --base="${BASE_PATH}" --outDir ${E2E_OUT_DIR} && ${PREVIEW_COMMAND}`,
    url: `http://localhost:${PORT}${BASE_PATH}`,
    // Never reuse a server this run did not start. Playwright only checks that
    // *something* answers on the URL, not that it is this build, so any other app
    // holding the port is indistinguishable from the real one and the whole suite
    // runs against it -- reporting a pass or a failure that is about someone
    // else's code. That is the worst shape a test can take, and it is not
    // hypothetical: a preview server from a second checkout absorbed this suite
    // and the specs failed against an unrelated app. Refusing costs a rebuild of
    // a few seconds and turns a wrong answer into a named port conflict; run two
    // at once with PREVIEW_PORT.
    reuseExistingServer: false,
    timeout: HANG_GUARD_MS,
  },
});
