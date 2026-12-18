import type { Page } from "@playwright/test";

export const PAGE_STATE = "page-state";

export async function pageState(page: Page): Promise<string> {
  return page.evaluate(() => {
    const named = (element: Element): string => {
      const label = element.getAttribute("aria-label") ?? element.getAttribute("role") ?? "";
      return `${element.tagName.toLowerCase()}${label === "" ? "" : ` "${label}"`}`;
    };
    const scrolling = [...document.querySelectorAll("*")]
      .filter(
        (element) =>
          element.scrollHeight > element.clientHeight + 1 &&
          /auto|scroll/.test(getComputedStyle(element).overflowY),
      )
      .map(
        (element) =>
          `${named(element)}: scrollTop ${Math.round(element.scrollTop)} of ${element.scrollHeight - element.clientHeight}`,
      );
    const focused = document.activeElement;
    return [
      `url: ${location.pathname}${location.search}`,
      `ready state: ${document.readyState}`,
      `focus: ${focused === null || focused === document.body ? "nothing" : named(focused)}`,
      `scrolling elements:${scrolling.length === 0 ? " none" : ""}`,
      ...scrolling.map((line) => `  ${line}`),
    ].join("\n");
  });
}
