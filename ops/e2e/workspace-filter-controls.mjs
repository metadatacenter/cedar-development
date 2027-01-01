import assert from "node:assert/strict";
import { poll } from "./rest/lib.mjs";
import { focused, listingIdle, listingOf } from "./journey-fixtures.mjs";

// Drives Workspace's filter row for the filter journeys: the More filters menu, each filter's popover, the
// chips, and the listing that follows.

export const ids = page => page.locator(".explorer-item").evaluateAll(nodes => nodes.map(node => node.dataset.resourceId).sort());
export const more = page => page.getByRole("button", { name: "More filters", exact: true });
export const menu = page => page.getByRole("dialog", { name: "More filters", exact: true });
export const popover = (page, filter) => page.getByRole("dialog", { name: `Filter by ${filter}`, exact: true });
export const clear = (page, filter) => page.getByRole("button", { name: `Clear ${filter} filter`, exact: true });
export const rowOf = (page, filter) => menu(page).getByRole("button", { name: filter });
/** What the filter row's chips say, in their order, from Type to More filters. */
export const chips = page => page.locator("cedar-filter-chip").evaluateAll(nodes =>
  nodes.map(node => node.querySelector("button").innerText.trim()));

/** Waits until the row holds the chips expected between its standing ones, in their order. */
export async function chipsRead(page, expected, what) {
  const row = texts => texts.join("|");
  let read;
  const settled = await poll(async () => {
    read = await chips(page);
    return { done: row(read) === row(["Type", "Last modified", ...expected, "More filters"]) };
  }, { tries: 51, delayMs: 100 });
  assert.ok(settled.done, `${what}: the filter row reads ${JSON.stringify(read)}`);
}
/** Waits until the menu lists exactly `count` filters, and answers with their names. */
export async function listed(page, count, what) {
  const names = menu(page).locator("[data-filter] .name");
  let read;
  const settled = await poll(async () => ({ done: (read = await names.allInnerTexts()).length === count }), { tries: 51, delayMs: 100 });
  assert.ok(settled.done, `${what}: the menu lists ${JSON.stringify(read)}`);
  return read;
}
/** Types words in the find box of a filter that takes one choice, and waits until it offers exactly `count`. */
export async function offered(page, filter, box, words, count) {
  await popover(page, filter).getByRole("textbox", { name: box, exact: true }).fill(words);
  const choices = popover(page, filter).getByRole("radio");
  let read;
  const settled = await poll(async () => ({ done: (read = await choices.count()) === count }), { tries: 51, delayMs: 100 });
  assert.ok(settled.done, `${filter} offers ${read} choices for "${words}", not ${count}`);
}
/** Makes a gesture that lists a search, and answers with the parameters the listing sent. */
export async function searched(page, gesture) {
  const [response] = await Promise.all([
    page.waitForResponse(answer => {
      const url = new URL(answer.url());
      return answer.request().method() === "GET" && url.pathname === "/search" && url.searchParams.has("offset");
    }),
    gesture(),
  ]);
  assert.equal(response.status(), 200, "The search server takes the filters: " + response.url());
  await listingIdle(page);
  return new URL(response.url()).searchParams;
}
/** Makes a gesture that lists a folder's own contents. */
export async function contents(page, folder, gesture) {
  await Promise.all([page.waitForResponse(listingOf(folder)), gesture()]);
  await listingIdle(page);
}
export async function opened(page) {
  await more(page).click();
  const find = menu(page).getByRole("textbox", { name: "Find a filter", exact: true });
  await focused(find, "The menu opens with its find box focused");
  return find;
}
export async function choose(page, filter) {
  await (await opened(page)).fill(filter);
  await menu(page).getByRole("button", { name: filter, exact: true }).click();
}
export const apply = (page, filter) =>
  searched(page, () => popover(page, filter).getByRole("button", { name: "Apply", exact: true }).click());
