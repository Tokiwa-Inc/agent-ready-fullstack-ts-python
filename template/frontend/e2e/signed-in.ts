import { test as base } from "./browser";

export { allowClientErrors, expect } from "./browser";

export const test = base.extend({
  page: async ({ page }, use) => {
    await use(page);
  },
});
