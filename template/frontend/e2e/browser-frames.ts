import type { BrowserContext } from "@playwright/test";

const kept = new WeakSet<BrowserContext>();

export async function keepBrowserFrames(context: BrowserContext): Promise<void> {
  if (kept.has(context)) {
    return;
  }
  kept.add(context);
  await context.addInitScript(() => {
    const clockOfTheBrowser = window.performance;
    const hold = (name: string, value: unknown) => {
      Object.defineProperty(window, name, {
        configurable: true,
        enumerable: true,
        get: () => value,
        set: () => undefined,
      });
    };
    const frame = window.requestAnimationFrame.bind(window);
    hold("requestAnimationFrame", (callback: FrameRequestCallback) =>
      frame((stamp) =>
        callback(window.performance === clockOfTheBrowser ? stamp : window.performance.now()),
      ),
    );
    hold("cancelAnimationFrame", window.cancelAnimationFrame.bind(window));
    if ("requestIdleCallback" in window) {
      hold("requestIdleCallback", window.requestIdleCallback.bind(window));
      hold("cancelIdleCallback", window.cancelIdleCallback.bind(window));
    }
  });
}
