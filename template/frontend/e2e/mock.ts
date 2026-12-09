import type { Page } from "@playwright/test";
import type { MockSeam } from "../src/mocks/seam";

export type MockChange<A> = (seam: MockSeam, arg: A) => void;

function called<A>(change: MockChange<A>, arg: A): string {
  return `(${change.toString()})(seam, ${JSON.stringify(arg) ?? "undefined"})`;
}

export async function mockChanges<A>(page: Page, change: MockChange<A>, arg: A): Promise<void> {
  await page.evaluate(`{
    const seam = window.msw;
    if (seam === undefined) throw new Error("this page runs no mock seam");
    ${called(change, arg)};
  }`);
}

export async function mockChangesFromTheStart<A>(
  page: Page,
  change: MockChange<A>,
  arg: A,
): Promise<void> {
  await page.addInitScript({
    content: `(window.mockSetups ??= []).push((seam) => ${called(change, arg)});`,
  });
}

export async function mockTimePasses(page: Page, ms: number): Promise<void> {
  await mockChanges(page, (seam, by) => seam.moves.passes(by), ms);
}
