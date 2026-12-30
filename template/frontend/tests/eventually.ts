import { vi } from "vitest";
import { HANG_GUARD_MS } from "../hang-guard.ts";

export function eventually<T>(check: () => T | Promise<T>): Promise<T> {
  return vi.waitFor(check, { timeout: HANG_GUARD_MS });
}
