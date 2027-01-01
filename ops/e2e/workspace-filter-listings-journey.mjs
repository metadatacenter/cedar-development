import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { actors } from "./rest/lib.mjs";
import { givenCategory } from "./category-fixtures.mjs";
import { CIGARS, indexed, makeFilterFixtures, QUOTED } from "./filter-fixtures.mjs";
import { keepingListingPreferences } from "./journey-fixtures.mjs";
import { apply, chipsRead, choose, clear, contents, ids, menu, offered, opened, popover, rowOf, searched } from "./workspace-filter-controls.mjs";
import { listing, navigate, selector, signInSecondUser } from "./workspace-journey-fixtures.mjs";

// Each filter of Workspace's More filters menu that workspace-filters-journey.mjs leaves out, set in its own
// popover against the search index. The fixtures hold an artifact on each side of every filter, so a
// listing is right only when the filter reached the server and the server applied it. The third journey
// opens a filtered listing's address as a second person, who may read only part of what it lists.

/** Makes the fixtures in the journey's folder, and waits until the index holds them. */
async function given(args, categories) {
  const { user2: second } = await actors();
  const { user, folderId, created } = args;
  const fixtures = await makeFilterFixtures({ user, second, folderId, categories,
    word: "wombat" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
    register: (collection, id) => created.push({ collection, id }) });
  await indexed(fixtures, { user, second });
  return { ...fixtures, second };
}
/** The fixtures the page lists once it has settled, by their keys. */
const shownKeys = async (page, fixtures) => fixtures.keys(await ids(page));
const pathOf = person => person.profile["@id"].split("/").at(-1);
const nameOf = person => [person.profile.firstName, person.profile.lastName].filter(Boolean).join(" ");

/**
 * Sets a filter in the folder on show and checks what it does: the parameters the listing sends, the
 * chip, and exactly the artifacts listed. Clearing its chip then brings the folder's own contents back.
 */
async function filterLists({ page, pass }, fixtures, { filter, set, asks, chip, lists, id, promise, after }) {
  await choose(page, filter);
  await set(popover(page, filter));
  const sent = await apply(page, filter);
  for (const [name, value] of Object.entries(asks)) assert.equal(sent.get(name), value, `${filter} sends ${name}: ${sent}`);
  const folder = `Folder: ${fixtures.names.root}`;
  await chipsRead(page, filter === "Folder" ? [chip] : [folder, chip], `${filter} set`);
  assert.deepEqual(await shownKeys(page, fixtures), [...lists].sort(), `${filter} lists exactly what matches`);
  await after?.();
  await contents(page, fixtures.root, () => clear(page, /[A-Z]/.test(filter.slice(1)) ? filter : filter.toLowerCase()).click());
  await chipsRead(page, [], `${filter} cleared`);
  assert.deepEqual(await shownKeys(page, fixtures), ["branch", "codes", "composed", "inner", "note", "shared", "smoking", "study", "weights", "whole"],
    `${filter} cleared returns to the folder's own contents`);
  pass(id, promise);
}
/** Types words in Workspace's search bar and searches for them. */
const search = (page, words) => searched(page, async () => {
  const box = page.getByRole("textbox", { name: "Search workspace", exact: true });
  await box.fill(words);
  await box.press("Enter");
});

const EVERYTHING = ["branch", "codes", "composed", "first", "handed", "inner", "note", "scores", "second", "shared", "smoking", "study",
  "survey", "theirs", "third", "weights", "whole"];

export async function workspaceResourceFiltersJourney(args) {
  await keepingListingPreferences(args.user, () => resourceFilters(args));
}
async function resourceFilters(args) {
  const { page, base, pass } = args;
  const top = await givenCategory(args, `${args.name} tides`), other = await givenCategory(args, `${args.name} dunes`);
  const fixtures = await given(args, [top.id, other.id]);
  const { root, names, marker, second } = fixtures;
  await listing(page, base, root);
  const lists = each => filterLists(args, fixtures, each);

  const person = nameOf(second);
  await lists({
    filter: "Owner", asks: { owned_by: pathOf(second), folder_id: root }, chip: `Owner: ${person}`, lists: ["theirs", "handed"],
    async set(dialog) {
      await dialog.getByRole("combobox", { name: "Add a person by name", exact: true }).fill(person);
      await dialog.getByRole("option", { name: person, exact: true }).click();
      await dialog.getByRole("checkbox", { name: person, exact: true, checked: true }).waitFor();
    },
    id: "filter-owner", promise: "Owner, set to a person found by name, lists only what that person owns in the folder and every folder inside it, an artifact handed over to them among it",
  });
  await lists({
    filter: "Created by", asks: { created_by: "me" }, chip: "Created by: Me", lists: EVERYTHING.filter(key => key !== "theirs"),
    set: dialog => dialog.getByRole("checkbox", { name: "Me", exact: true }).check(),
    id: "filter-created-by", promise: "Created by, set to Me, lists what the person made, including what someone else owns now, and leaves out what another person made",
  });
  await lists({
    filter: "Created", asks: {}, chip: "Created: Last 7 days", lists: EVERYTHING,
    set: dialog => dialog.getByRole("button", { name: "Last 7 days", exact: true }).click(),
    async after() {
      await page.getByRole("button", { name: "Created: Last 7 days (created filter)", exact: true }).click();
      await popover(page, "Created").getByLabel("Before", { exact: true }).fill("2020-01-31");
      await popover(page, "Created").getByLabel("After", { exact: true }).fill("2020-01-01");
      const sent = await apply(page, "Created");
      assert.ok(Date.parse(sent.get("created_before")) - Date.parse(sent.get("created_after")) === 31 * 86400000, `Both dates are included: ${sent}`);
      assert.deepEqual(await ids(page), []);
      await page.getByText("No items match these filters.", { exact: true }).first().waitFor();
    },
    id: "filter-created", promise: "Created, set to the last 7 days, lists everything just made, and a range of dates before anything was made lists nothing and says so",
  });
  await lists({
    filter: "Category", asks: { category_id: `${top.id},${other.id}`, category_match: "all" }, chip: `Category: ${top.name} and ${other.name}`, lists: ["first"],
    async set(dialog) {
      for (const { name } of [top, other]) {
        await dialog.getByRole("textbox", { name: "Find a category", exact: true }).fill(name);
        await dialog.getByRole("treeitem", { name, exact: true }).click();
        await dialog.getByRole("treeitem", { name, exact: true, selected: true }).waitFor();
      }
      await dialog.getByRole("radio", { name: "In all of these", exact: true }).check();
    },
    id: "filter-category", promise: "Category, with two categories found by name and both required, lists the one artifact that carries both",
  });
  await lists({
    filter: "Folder", asks: { folder_id: fixtures.ids.inner }, chip: `Folder: ${names.inner}`, lists: ["first", "third"],
    async set(dialog) {
      await offered(page, "Folder", "Find a folder", names.inner, 1);
      await dialog.getByRole("radio", { name: names.inner, exact: true }).check();
    },
    id: "filter-folder", promise: "Folder, set to a folder found by name, lists what that folder holds rather than the folder on show",
  });
  await lists({
    filter: "Version range", asks: { min_version: "1", max_version: "2.0" }, chip: "Version 1 to 2.0", lists: ["study", "branch"],
    async set(dialog) {
      await dialog.getByRole("textbox", { name: "From", exact: true }).fill("1");
      await dialog.getByRole("textbox", { name: "To", exact: true }).fill("2.0");
    },
    id: "filter-version-range", promise: "Version range lists the artifacts whose version lies between the two written, without the drafts below them, the version above them, or anything that has no version",
  });
  await lists({
    filter: "OpenView", asks: { is_open: "true" }, chip: "OpenView enabled", lists: ["inner", "first", "third", "survey"],
    set: dialog => dialog.getByRole("radio", { name: "Enabled", exact: true }).check(),
    id: "filter-openview", promise: "OpenView, set to enabled, lists an artifact opened itself, an open folder, and what that folder holds",
  });

  // Search in narrows the words typed in the search bar, so it is set before them and outlasts them.
  await choose(page, "Search in");
  await popover(page, "Search in").getByRole("checkbox", { name: "Description", exact: true }).check();
  await apply(page, "Search in");
  let sent = await search(page, marker);
  assert.deepEqual([sent.get("q"), sent.get("q_fields")], [marker, "description"]);
  assert.deepEqual(await shownKeys(page, fixtures), ["study"]);
  await page.getByRole("button", { name: "Search in: Description (search in filter)", exact: true }).click();
  await popover(page, "Search in").getByRole("checkbox", { name: "Identifier", exact: true }).check();
  sent = await apply(page, "Search in");
  assert.equal(sent.get("q_fields"), "description,identifier");
  assert.deepEqual(await shownKeys(page, fixtures), ["note", "study"]);
  sent = await searched(page, () => clear(page, "search in").click());
  assert.equal(sent.get("q_fields"), null);
  assert.deepEqual(await shownKeys(page, fixtures), ["note", "study", "survey"]);
  pass("filter-search-in", "Search in looks for the words typed in descriptions alone, then in identifiers too, and once cleared finds the name that holds them as well");

  // The controls that were there before the menu keep working beside a new filter.
  await listing(page, base, root);
  await choose(page, "Created by");
  await popover(page, "Created by").getByRole("checkbox", { name: "Me", exact: true }).check();
  await apply(page, "Created by");
  await page.getByRole("button", { name: "Type", exact: true }).click();
  const types = page.getByRole("dialog", { name: "Filter by type", exact: true });
  for (const type of ["Template", "Value constraint"]) await types.getByRole("checkbox", { name: type, exact: true }).check();
  sent = await searched(page, () => types.getByRole("button", { name: "Apply", exact: true }).click());
  assert.deepEqual([sent.get("resource_types"), sent.get("created_by"), sent.get("folder_id")], ["template,value-constraint", "me", root]);
  assert.deepEqual(await shownKeys(page, fixtures), ["branch", "codes", "composed", "scores", "smoking", "study", "survey", "weights", "whole"]);
  await opened(page);
  assert.match(await rowOf(page, "Template").innerText(), /Not with Type/);
  await page.keyboard.press("Escape");
  await menu(page).waitFor({ state: "hidden" });
  await page.getByRole("button", { name: "Sort options", exact: true }).click();
  sent = await searched(page, () => page.getByRole("menuitemradio", { name: "Z to A", exact: true }).click());
  assert.equal(sent.get("sort"), "-name");
  assert.deepEqual([sent.get("resource_types"), sent.get("created_by"), sent.get("folder_id")], ["template,value-constraint", "me", root]);
  const order = await page.locator(".explorer-item").evaluateAll(nodes => nodes.map(node => node.dataset.resourceId));
  assert.equal(order.length, 9, "Sorting leaves the filtered listing as it was");
  const titles = order.map(id => names[fixtures.keys([id])[0]]);
  assert.deepEqual(titles, [...titles].sort((a, b) => b.localeCompare(a, "en")), "The filtered listing is in the order chosen");
  pass("filters-beside-type-and-sort", "The Type filter and the sort keep working beside a new filter: the listing holds the types chosen, in the order chosen, and the menu says Template does not go with Type");
}

export async function workspaceAnswerFiltersJourney(args) {
  await keepingListingPreferences(args.user, () => answerFilters(args));
}
async function answerFilters(args) {
  const { page, base, pass } = args;
  const fixtures = await given(args);
  const { root, names, ids: made } = fixtures;
  await listing(page, base, root);
  const lists = each => filterLists(args, fixtures, each);
  const check = (...choices) => async dialog => { for (const name of choices) await dialog.getByRole("checkbox", { name, exact: true }).check(); };

  await lists({
    filter: "Answer", asks: { q: `([pv]="${CIGARS.replace(/[\\"]/g, "\\$&")}" OR [pv]="Smoker score")` },
    chip: `Answer: ${CIGARS} or Smoker score`, lists: ["smoking", "scores"],
    async set(dialog) {
      const box = dialog.getByRole("textbox");
      await box.fill(CIGARS);
      await box.press("Enter");
      await box.fill("Smoker score");
      await dialog.getByRole("radio", { name: "Any of them", exact: true }).check();
      await dialog.getByRole("checkbox", { name: "Whole answer only", exact: true }).check();
    },
    id: "filter-answers-any", promise: "Answer, with two whole answers of which either will do, finds the lists that hold one of them, though one is written with a quotation mark and a backslash",
  });
  await lists({
    filter: "Number of answers", asks: { min_values: "2", max_values: null }, chip: "At least 2 answers", lists: ["smoking", "branch", "composed"],
    set: dialog => dialog.getByRole("textbox", { name: "At least", exact: true }).fill("2"),
    id: "filter-answer-count", promise: "Number of answers, with a least number and no greatest, lists the definitions with more answers, one that admits a whole branch among them, and not the one with a single answer",
  });
  await lists({
    filter: "Datatype", asks: {}, chip: "Datatype: Numeric", lists: ["weights"], set: check("Numeric"),
    id: "filter-datatype", promise: "Datatype, set to Numeric, lists the definition of a decimal number and no text or term definition",
  });
  await lists({
    filter: "Source", asks: { source_system: "fhir,comptox" }, chip: "Source: FHIR, CompTox", lists: ["scores", "whole"], set: check("FHIR", "CompTox"),
    id: "filter-source", promise: "Source, set to two sources, lists the definitions that draw answers from either",
  });
  await lists({
    filter: "Rule kind", asks: { rule_kind: "ontology,reference" }, chip: "Rule: Ontology, Referenced value constraint", lists: ["whole", "composed"],
    set: check("Ontology", "Referenced value constraint"),
    id: "filter-rule-kind", promise: "Rule kind, set to two kinds, lists the definition that admits a whole vocabulary and the one that refers to another definition, and not the ones that list their terms",
  });
  await lists({
    filter: "Field value", asks: {}, chip: `Field Disease: ${QUOTED}`, lists: ["first"],
    async set(dialog) {
      await dialog.getByRole("textbox", { name: "Field name", exact: true }).fill("Disease");
      await dialog.getByRole("textbox", { name: "Value", exact: true }).fill(QUOTED);
    },
    id: "filter-field-value", promise: "Field value finds the record whose field holds a text with quotation marks, parentheses, a colon and a backslash, read as text and not as query syntax",
  });

  // Three conditions of one query: the words typed, a field's value, and the template.
  await choose(page, "Template");
  await offered(page, "Template", "Find a template", `coastal ${fixtures.word}`, 2);
  await offered(page, "Template", "Find a template", `coastal stud ${fixtures.word}`, 1);
  await popover(page, "Template").getByRole("radio", { name: new RegExp("^" + names.study) }).check();
  await apply(page, "Template");
  assert.deepEqual(await shownKeys(page, fixtures), ["first", "second", "third"]);
  pass("filter-find-words", "Each word typed in the Template filter's find box leaves fewer templates, those whose names hold every word in any order, and the one left can be chosen");
  await choose(page, "Field value");
  await popover(page, "Field value").getByRole("textbox", { name: "Field name", exact: true }).fill("Disease");
  await popover(page, "Field value").getByRole("textbox", { name: "Value", exact: true }).fill("CRC");
  await apply(page, "Field value");
  assert.deepEqual(await shownKeys(page, fixtures), ["second", "third"]);
  let sent = await search(page, "first OR third");
  assert.deepEqual([sent.get("q"), sent.get("is_based_on"), sent.get("folder_id")], ['(first OR third) AND "Disease":"CRC"', made.study, root]);
  const set = [`Folder: ${names.root}`, `Template: ${names.study}`, "Field Disease: CRC"];
  await chipsRead(page, set, "A template, a field's value and typed words");
  assert.deepEqual(await shownKeys(page, fixtures), ["third"]);
  pass("filters-with-typed-words", "A template, a field's value and words typed in the search bar narrow the listing together, the words keep their own OR, and every chip keeps its place");

  // The server refuses typed syntax it cannot read. The page says what it said, and keeps the filters.
  const box = page.getByRole("textbox", { name: "Search workspace", exact: true });
  const [refused] = await Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname === "/search" && response.status() === 400),
    box.fill("first OR (").then(() => box.press("Enter")),
  ]);
  const { message } = await refused.json();
  assert.ok(message, "The refusal says why");
  await page.locator('div.alert[role="alert"]').filter({ hasText: message }).waitFor();
  await chipsRead(page, set, "A refused search");
  sent = await search(page, "second");
  assert.deepEqual(await shownKeys(page, fixtures), ["second"]);
  assert.equal(await page.locator('div.alert[role="alert"]').count(), 0);
  pass("filters-with-refused-words", "Words the server cannot read are refused with the server's own message while every filter stays set, and corrected words list again under the same filters");
}

/** Opens the address of a filtered listing as a second person, in a browser of their own. */
export async function workspaceFilterLinkJourney(args) {
  await keepingListingPreferences(args.user, () => filterLink(args));
}
async function filterLink(args) {
  const { page, base, pass, user } = args;
  const top = await givenCategory(args, `${args.name} shoals`), other = await givenCategory(args, `${args.name} spits`);
  const fixtures = await given(args, [top.id, other.id]);
  const { root, names, ids: made } = fixtures;
  await listing(page, base, made.shared);
  await choose(page, "Status");
  await popover(page, "Status").getByRole("radio", { name: "Draft", exact: true }).check();
  await apply(page, "Status");
  await choose(page, "Category");
  await popover(page, "Category").getByRole("textbox", { name: "Find a category", exact: true }).fill(top.name);
  await popover(page, "Category").getByRole("treeitem", { name: top.name, exact: true }).click();
  await apply(page, "Category");
  const chips = [`Folder: ${names.shared}`, "Draft", `Category: ${top.name}`];
  await chipsRead(page, chips, "The owner's filters");
  assert.deepEqual(await shownKeys(page, fixtures), ["survey"]);
  const narrow = page.url();

  const { context, page: reader } = await signInSecondUser(page, base);
  try {
    await searched(reader, () => navigate(reader, narrow));
    await chipsRead(reader, chips, "The same address opened by a second person");
    assert.deepEqual(await shownKeys(reader, fixtures), ["survey"]);
    pass("filter-link-opened", "The address of a filtered listing, opened by a second person who may read the folder, shows the same filters by name and lists the same artifact");

    // Every folder, by a word the fixtures alone carry. The owner finds all of them, the reader the shared ones.
    const everywhere = new URL(narrow);
    everywhere.search = new URLSearchParams({ view: "list", search: fixtures.word, created_by: pathOf(user) });
    await searched(page, () => navigate(page, everywhere.href));
    await chipsRead(page, [`Created by: ${nameOf(user)}`], "The owner's own name");
    assert.deepEqual(await shownKeys(page, fixtures), [...EVERYTHING, "root"].filter(key => key !== "theirs").sort());
    await searched(reader, () => navigate(reader, everywhere.href));
    await chipsRead(reader, [`Created by: ${nameOf(user)}`], "The owner's name, shown to the reader");
    assert.deepEqual(await shownKeys(reader, fixtures), ["handed", "scores", "second", "shared", "survey"]);
    pass("filter-link-permissions", "A filter on what one person made lists all of it to that person, and to a second person who opens the same address only what was shared with them");

    everywhere.searchParams.set("created_by", "me");
    await searched(reader, () => navigate(reader, everywhere.href));
    await chipsRead(reader, ["Created by: Me"], "Me, in an address someone else copied");
    assert.deepEqual(await shownKeys(reader, fixtures), ["theirs"]);
    pass("filter-link-me", "Me in an address means whoever opens it, so the second person sees what they made themselves");

    // A folder the reader cannot read holds things they can. Its address must not list them, or name it.
    const closed = new URL(narrow);
    closed.search = new URLSearchParams({ view: "list", within: selector(root), owned_by: "me" });
    await searched(reader, () => navigate(reader, closed.href));
    await chipsRead(reader, ["Folder: unknown", "Owner: Me"], "A folder the reader cannot read");
    assert.deepEqual(await ids(reader), []);
    assert.ok(!(await reader.locator("body").innerText()).includes(names.root), "The closed folder's name is not shown");
    pass("filter-link-closed-folder", "An address that names a folder the second person cannot read lists nothing from it and does not show its name");

    // No one holds this identity. A page that reads the user directory to name it fails the journey.
    closed.search = new URLSearchParams({ view: "list", search: fixtures.word, owned_by: randomUUID() });
    await searched(reader, () => navigate(reader, closed.href));
    await chipsRead(reader, ["Owner: unknown"], "A person with nothing the reader can see");
    assert.deepEqual(await ids(reader), []);
    pass("filter-link-unknown-person", "An address that names a person with nothing the second person can see lists nothing and says the person is unknown, without reading the directory of every user");
  } finally {
    await context.close();
  }
}
