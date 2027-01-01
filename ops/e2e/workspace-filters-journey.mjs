import assert from "node:assert/strict";
import { artifactBody, call, enc, poll, USER_SERVER } from "./rest/lib.mjs";
import { focused, journeyFolder, keepingListingPreferences, listingIdle, listingOf, tabKey } from "./journey-fixtures.mjs";
import { templateWith } from "./metadata-journey-fixtures.mjs";
import { YAML } from "./value-constraint-fixtures.mjs";
import { listing } from "./workspace-journey-fixtures.mjs";

// The filters Workspace's More filters menu adds to a listing. The journey makes a folder holding a
// template, a coded value constraint and, in a folder of its own, two records of the template whose one
// Yes/No field is answered differently. It sets a filter from each of the menu's three groups there,
// against the search index.

/** The Yes/No field of the journey's template. */
const QUESTION = "Frozen before extraction", PROPERTY = "https://example.org/journey/frozen-before-extraction";

const ids = page => page.locator(".explorer-item").evaluateAll(nodes => nodes.map(node => node.dataset.resourceId).sort());
const more = page => page.getByRole("button", { name: "More filters", exact: true });
const menu = page => page.getByRole("dialog", { name: "More filters", exact: true });
const popover = (page, filter) => page.getByRole("dialog", { name: `Filter by ${filter}`, exact: true });
const clear = (page, filter) => page.getByRole("button", { name: `Clear ${filter} filter`, exact: true });
const rowOf = (page, filter) => menu(page).getByRole("button", { name: filter });
/** What the filter row's chips say, in their order, from Type to More filters. */
const chips = page => page.locator("cedar-filter-chip").evaluateAll(nodes =>
  nodes.map(node => node.querySelector("button").innerText.trim()));

async function chipsRead(page, expected, what) {
  let read;
  const settled = await poll(async () => {
    read = await chips(page);
    return { done: read.join("|") === ["Type", "Last modified", ...expected, "More filters"].join("|") };
  }, { tries: 51, delayMs: 100 });
  assert.ok(settled.done, `${what}: the filter row reads ${JSON.stringify(read)}`);
}
/** Waits until the menu lists exactly `count` filters, and answers with their names. */
async function listed(page, count, what) {
  const names = menu(page).locator("[data-filter] .name");
  let read;
  const settled = await poll(async () => ({ done: (read = await names.allInnerTexts()).length === count }), { tries: 51, delayMs: 100 });
  assert.ok(settled.done, `${what}: the menu lists ${JSON.stringify(read)}`);
  return read;
}
/** Makes a gesture that lists a search, and answers with the parameters the listing sent. */
async function searched(page, gesture) {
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
async function contents(page, folder, gesture) {
  await Promise.all([page.waitForResponse(listingOf(folder)), gesture()]);
  await listingIdle(page);
}
async function opened(page) {
  await more(page).click();
  const find = menu(page).getByRole("textbox", { name: "Find a filter", exact: true });
  await focused(find, "The menu opens with its find box focused");
  return find;
}
async function choose(page, filter) {
  await (await opened(page)).fill(filter);
  await menu(page).getByRole("button", { name: filter, exact: true }).click();
}
const apply = (page, filter) =>
  searched(page, () => popover(page, filter).getByRole("button", { name: "Apply", exact: true }).click());

export async function workspaceMoreFiltersJourney(args) {
  await keepingListingPreferences(args.user, () => moreFilters(args));
}
async function moreFilters(args) {
  const { page, base, pass, user, name, created } = args;
  const root = await journeyFolder(args, "more filters");
  // Words only this run's definition carries, so the index answers for this journey alone.
  const word = "quokka" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
  const vocabulary = word.toUpperCase();
  async function make(collection, body, folder = root, options = {}) {
    const made = await call(user.auth, "POST", `/${collection}?folder_id=${enc(folder)}`, body, options);
    if (made.body?.["@id"]) created.push({ collection, id: made.body["@id"] });
    assert.equal(made.status, 201, made.text);
    return made.body["@id"];
  }
  const question = artifactBody("field", QUESTION);
  question._ui.inputType = "boolean";
  question._valueConstraints = { booleanType: "xsd:boolean", requiredValue: false };
  question.properties = { "@type": { type: "string", format: "uri" }, "@value": { type: ["boolean", "null"] } };
  question.required = ["@value", "@type"];
  const templateName = `${name} ${word} template`;
  const template = await make("templates", templateWith(templateName, { [QUESTION]: question }, { [QUESTION]: PROPERTY }));
  const definition = await make("value-constraints", ["type: value-constraint", `name: ${JSON.stringify(name + " answers")}`,
    "description: Answers from a vocabulary only this journey uses.", "datatype: iri", "values:", "  - type: term",
    `    vocabulary: {acronym: ${vocabulary}, system: external}`, `    termIri: https://example.org/journey/${word}`,
    `    termLabel: ${word} smoker`, ""].join("\n"), root, { contentType: YAML });
  const inner = await journeyFolder({ ...args, folderId: root }, "more filters records");
  const record = async answer => {
    const body = artifactBody("instance", `${name} ${answer ? "frozen" : "fresh"}`, {
      "schema:isBasedOn": template, [QUESTION]: { "@type": "xsd:boolean", "@value": answer },
    });
    body["@context"][QUESTION] = PROPERTY;
    body["@context"]["pav:derivedFrom"] = { "@type": "@id" };
    return make("template-instances", body, inner);
  };
  const frozen = await record(true), fresh = await record(false);

  // The index follows a write, so the journey starts once it answers for everything made.
  const found = async query => {
    const answer = await call(user.auth, "GET", "/search?" + new URLSearchParams({ folder_id: root, limit: "50", ...query }));
    assert.equal(answer.status, 200, answer.text);
    return answer.body.resources.map(resource => resource["@id"]).sort();
  };
  const indexed = await poll(async () => {
    const answers = await Promise.all([found({ publication_status: "bibo:draft" }), found({ term_source: vocabulary }),
      found({ is_based_on: template, boolean_path: `/${QUESTION}`, boolean_answer: "true" }), found({ is_based_on: template })]);
    return { done: answers.map(list => list.length).join() === "2,1,1,2", value: answers };
  }, { tries: 61, delayMs: 500 });
  assert.ok(indexed.done, "The index answers for the journey's artifacts: " + JSON.stringify(indexed.value));

  // With no new filter set, the page shows nothing new but the More filters chip.
  await listing(page, base, root);
  await chipsRead(page, [], "A folder opened without filters");
  assert.deepEqual(await ids(page), [template, definition, inner].sort());
  assert.equal(await page.getByRole("button", { name: "Clear filters", exact: true }).count(), 0);
  assert.equal(await page.getByRole("dialog").count(), 0);
  const find = await opened(page);
  await listed(page, 10, "Ten filters come first");
  await menu(page).getByRole("button", { name: "Show all 18 filters", exact: true }).click();
  await listed(page, 18, "Every filter is listed when asked");
  await find.fill("status");
  assert.deepEqual(await listed(page, 1, "A filter found by typing"), ["Status"]);
  await page.keyboard.press("Escape");
  await focused(more(page), "Escape closes the menu and returns to its chip");
  pass("more-filters-menu", "A folder opened without filters shows nothing new but the More filters chip, whose menu lists ten filters, all eighteen when asked, and finds one by its name");

  // Any resource: a filter set inside a folder searches it and every folder inside it, and says so.
  await choose(page, "Status");
  await popover(page, "Status").getByRole("radio", { name: "Draft", exact: true }).check();
  let sent = await apply(page, "Status");
  assert.equal(sent.get("folder_id"), root);
  assert.equal(sent.get("publication_status"), "bibo:draft");
  const rootName = `${name} more filters`;
  await chipsRead(page, [`Folder: ${rootName}`, "Draft"], "Status set inside a folder");
  assert.deepEqual(await ids(page), [template, definition].sort(), "Folders and instances have no status");
  await searched(page, () => page.reload());
  await chipsRead(page, [`Folder: ${rootName}`, "Draft"], "A reload");
  assert.deepEqual(await ids(page), [template, definition].sort());
  await contents(page, root, () => page.goBack());
  await chipsRead(page, [], "Back");
  assert.deepEqual(await ids(page), [template, definition, inner].sort());
  await searched(page, () => page.goForward());
  await chipsRead(page, [`Folder: ${rootName}`, "Draft"], "Forward");
  await contents(page, root, () => clear(page, "status").click());
  await chipsRead(page, [], "The last new filter cleared");
  assert.deepEqual(await ids(page), [template, definition, inner].sort());
  pass("more-filters-folder", "A status set inside a folder lists drafts from it and every folder inside it under a Folder chip, a reload and Back and Forward restore each listing, and clearing it returns to the folder's own contents");

  // Value constraints and fields: a vocabulary from the index, and an answer typed by keyboard alone.
  await choose(page, "Vocabulary");
  const vocabularies = popover(page, "Vocabulary");
  await vocabularies.getByRole("textbox", { name: "Find a vocabulary", exact: true }).fill(word);
  await vocabularies.getByRole("checkbox", { name: vocabulary, exact: true }).check();
  sent = await apply(page, "Vocabulary");
  assert.deepEqual(sent.getAll("term_source"), [vocabulary]);
  assert.deepEqual(await ids(page), [definition]);
  const profile = "/users/" + enc(user.profile["@id"].split("/").at(-1));
  const kept = await poll(async () => {
    const read = await call(user.auth, "GET", profile, undefined, { base: USER_SERVER });
    const filters = read.body?.uiPreferences?.workspace?.filters;
    return { done: filters?.term_source === vocabulary, value: filters };
  });
  assert.ok(kept.done, "The profile keeps the filter: " + JSON.stringify(kept.value));
  await opened(page);
  const unavailable = rowOf(page, "Template");
  assert.equal(await unavailable.getAttribute("aria-disabled"), "true");
  assert.match(await unavailable.innerText(), /Not with Vocabulary/);
  await page.keyboard.type("answer");
  await page.keyboard.press("Enter");
  const answers = popover(page, "Answer").getByRole("textbox");
  await focused(answers, "Enter in the find box opens the first filter found");
  await page.keyboard.type(`${word} smoker`);
  await page.keyboard.press("Enter");
  await page.keyboard.press(tabKey(page));
  await focused(popover(page, "Answer").getByRole("checkbox", { name: "Whole answer only", exact: true }), "Tab reaches the whole-answer choice");
  await page.keyboard.press("Space");
  await answers.focus();
  sent = await searched(page, () => page.keyboard.press("Enter"));
  assert.equal(sent.get("q"), `[pv]="${word} smoker"`);
  await chipsRead(page, [`Folder: ${rootName}`, `Vocabulary: ${vocabulary}`, `Answer: ${word} smoker`], "Two filters set");
  assert.deepEqual(await ids(page), [definition]);
  await contents(page, root, () => page.getByRole("button", { name: "Clear filters", exact: true }).click());
  await chipsRead(page, [], "Clear filters");
  pass("more-filters-constraints", "A vocabulary found in the index and an answer typed by keyboard alone list the one definition that has both, the profile keeps them, and a filter they exclude is unavailable with its reason");

  // Instances: a Yes/No answer asks for its template first.
  await choose(page, "Yes/No answer");
  const templates = popover(page, "Template");
  await templates.getByRole("textbox", { name: "Find a template", exact: true }).fill(word);
  await templates.getByRole("radio", { name: new RegExp(`^${templateName}`) }).check();
  sent = await apply(page, "Template");
  assert.equal(sent.get("is_based_on"), template);
  const question$ = popover(page, "Yes/No answer").getByRole("combobox", { name: QUESTION, exact: true });
  await focused(question$, "The template's Yes/No fields open next");
  await question$.selectOption("Yes");
  sent = await apply(page, "Yes/No answer");
  assert.deepEqual([sent.getAll("boolean_path"), sent.getAll("boolean_answer")], [["/" + QUESTION], ["true"]]);
  await chipsRead(page, [`Folder: ${rootName}`, `Template: ${templateName}`, `${QUESTION}: Yes`], "A Yes/No answer");
  assert.deepEqual(await ids(page), [frozen]);
  await opened(page);
  assert.match(await rowOf(page, "Status").innerText(), /Not with Template/);
  await page.keyboard.press("Escape");
  await searched(page, () => clear(page, "Yes/No answer").click());
  assert.deepEqual(await ids(page), [frozen, fresh].sort());
  await contents(page, root, () => clear(page, "template").click());
  await chipsRead(page, [], "The template cleared");
  pass("more-filters-yes-no", "A Yes/No answer chosen with no template asks for the template first, then lists the one record answered Yes, and clearing the answer and the template widens the listing back to the folder");
}
