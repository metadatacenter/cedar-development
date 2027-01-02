import assert from "node:assert/strict";
import { artifactBody, call, enc, mutate, permissions, poll } from "./rest/lib.mjs";
import { templateWith } from "./metadata-journey-fixtures.mjs";
import { branchDefinitionYaml, composedDefinitionYaml, TERMS } from "./value-constraint-composition.mjs";
import { YAML } from "./value-constraint-fixtures.mjs";

// The artifacts that the checks of Workspace's More filters search: the REST suite over every filter, and
// the browser journeys. Each property a filter reads is held by some of them and not by others, so a
// server that ignored a filter would return more than a check expects.
//
//   root/      study       template 1.0.0, published, with the text field Disease and two Yes/No fields
//              smoking     value constraint, draft, three listed answers from the first vocabulary, BioPortal
//              codes       value constraint, draft, text rules and no answer
//              weights     value constraint, draft, a decimal number
//              whole       value constraint, draft, all of the third vocabulary, CompTox
//              branch      value constraint 1.0.0, published, a branch of ISSVA
//              composed    value constraint, draft, a reference to branch and an intersection of two others
//              note        field, draft
//     inner/   first       record of study: an answer with quotation marks, Frozen yes, Thawed no
//              third       record of study: CRC, Frozen no. Made last
//              (the folder is open in OpenView, and so is what it holds)
//     shared/  second      record of study: CRC, Frozen yes, Thawed unanswered
//              scores      value constraint 2.1.0, published, one listed answer from the second vocabulary, FHIR
//              survey      template, draft, open in OpenView itself
//              theirs      element the second user made and owns
//              handed      element the first user made and the second user owns
//              (the second user edits this folder and can read nothing else)

/** The Yes/No fields of the study, and their properties. */
export const FROZEN = "Frozen before extraction", THAWED = "Thawed once";
/** Texts the query syntax would read as more than text, which a filter must look for as they are. */
export const QUOTED = 'Crohn "ileal" (A OR B): stage\\2', CIGARS = 'Smoker of 5" cigars \\ pipes';
/** What the second user can read. */
export const SHARED = Object.freeze(["shared", "second", "scores", "survey", "theirs", "handed"]);

const scalar = value => JSON.stringify(String(value));
const definition = (name, description, lines) =>
  ["type: value-constraint", `name: ${scalar(name)}`, `description: ${scalar(description)}`, ...lines, ""].join("\n");
const listedTerms = (vocabulary, system, labels) => ["datatype: iri", "values:", ...labels.flatMap((label, index) => [
  "  - type: term", `    vocabulary: {acronym: ${vocabulary}, system: ${system}}`,
  `    termIri: https://example.org/filters/${vocabulary}/${index + 1}`, `    termLabel: ${scalar(label)}`])];
const yesNoField = name => {
  const body = artifactBody("field", name);
  body._ui.inputType = "boolean";
  body._valueConstraints = { booleanType: "xsd:boolean", requiredValue: false };
  body.properties = { "@type": { type: "string", format: "uri" }, "@value": { type: ["boolean", "null"] } };
  body.required = ["@value", "@type"];
  return body;
};
const expected = (response, status, what) => {
  assert.equal(response.status, status, `${what} returned ${response.status}: ${(response.text ?? "").slice(0, 300)}`);
  return response;
};

/**
 * Makes the artifacts in a folder of the first user's. `word` begins every name and is nowhere else on
 * the stack. `register(collection, id)` notes each artifact for cleanup, newest last. The first user may
 * delete all of them, since the folder is theirs. `categories` are two categories that user may attach.
 */
export async function makeFilterFixtures({ user, second, folderId, word, categories, register }) {
  const ids = {}, names = {};
  const marker = word + "z";
  const vocabularies = ["A", "B", "C"].map(letter => (word + letter).toUpperCase());
  const at = (collection, id) => `/${collection}/${enc(id)}`;
  async function make(key, title, collection, body, folder, { as = user, contentType } = {}) {
    names[key] = `${word} ${title}`;
    const made = expected(await call(as.auth, "POST", `/${collection}?folder_id=${enc(folder)}`, body(names[key]),
      contentType ? { contentType } : {}), 201, `Creating ${key}`);
    register(collection, ids[key] = made.body["@id"]);
    return ids[key];
  }
  async function folder(key, title, parent) {
    names[key] = `${word} ${title}`;
    const made = expected(await call(user.auth, "POST", "/folders", { folderId: parent, "schema:name": names[key],
      "schema:description": "Temporary fixtures for the filters" }), 201, `Creating the folder ${key}`);
    register("folders", ids[key] = made.body["@id"]);
    return ids[key];
  }
  const constraint = (key, title, lines, where) =>
    make(key, title, "value-constraints", name => definition(name, "Synthetic rules", lines), where, { contentType: YAML });
  async function publish(key, collection, newVersion) {
    const path = at(collection, ids[key]);
    const etag = expected(await call(user.auth, "GET", path), 200, `Reading ${key}`).headers.get("etag");
    expected(await call(user.auth, "PATCH", path + "/publication", { newVersion }, { headers: { "If-Match": etag } }), 200,
      `Publishing ${key}`);
  }
  async function open(key, collection) {
    const path = at(collection, ids[key]);
    const current = expected(await call(user.auth, "GET", path + (collection === "folders" ? "" : "/details")), 200, `Reading ${key}`);
    expected(await call(user.auth, "PATCH", path, { isOpen: true }, { headers: { "If-Match": current.headers.get("etag") } }), 200,
      `Opening ${key}`);
  }
  const [me, other] = [user, second].map(person => person.profile["@id"]);

  const root = await folder("root", "Filters", folderId);
  const [inner, shared] = [await folder("inner", "Inner records", root), await folder("shared", "Shared work", root)];
  expected(await mutate(user.auth, "PUT", at("folders", shared) + "/permissions", permissions(me, { users: [[other, "editor"]] })), 200,
    "Sharing a folder");

  const properties = { Disease: "disease", [FROZEN]: "frozen", [THAWED]: "thawed" };
  const iris = Object.fromEntries(Object.entries(properties).map(([name, end]) => [name, "https://example.org/filters/" + end]));
  const described = (kind, name, description, extra = {}) => artifactBody(kind, name, { "schema:description": description, ...extra });
  await make("study", "Coastal study", "templates", name => Object.assign(templateWith(name, {
    Disease: artifactBody("field", "Disease"), [FROZEN]: yesNoField(FROZEN), [THAWED]: yesNoField(THAWED) }, iris),
  { "schema:description": `Holds ${marker} in its description` }), root);
  await publish("study", "templates", "1.0.0");
  const record = (key, title, where, disease, frozen, thawed) => make(key, title, "template-instances", name => {
    const answer = value => ({ "@type": "xsd:boolean", "@value": value });
    const body = artifactBody("instance", name, { "schema:isBasedOn": ids.study, Disease: { "@value": disease },
      [FROZEN]: answer(frozen), [THAWED]: answer(thawed) });
    Object.assign(body["@context"], iris, { "pav:derivedFrom": { "@type": "@id" } });
    return body;
  }, where);

  await record("first", "First record", inner, QUOTED, true, false);
  await record("second", "Second record", shared, "CRC", true, null);
  await constraint("smoking", "Smoking answers", listedTerms(vocabularies[0], "bioportal", ["Former smoker", "Never smoker", CIGARS]), root);
  await constraint("scores", "Scores", listedTerms(vocabularies[1], "fhir", ["Smoker score"]), shared);
  await publish("scores", "value-constraints", "2.1.0");
  await constraint("codes", "Codes", ["datatype: xsd:string", "minLength: 2", "maxLength: 8"], root);
  await constraint("weights", "Weights", ["datatype: xsd:decimal", "minValue: 1"], root);
  await constraint("whole", "Whole vocabulary", ["datatype: iri", "values:", "  - type: ontology",
    `    vocabulary: {acronym: ${vocabularies[2]}, system: comptox, name: ${vocabularies[2]}, serviceUri: "https://example.org/filters/${vocabularies[2]}"}`], root);
  await make("branch", "Anomaly branch", "value-constraints", name => branchDefinitionYaml(name, TERMS.capillary), root, { contentType: YAML });
  await publish("branch", "value-constraints", "1.0.0");
  await make("composed", "Composed anomalies", "value-constraints", name => composedDefinitionYaml(name, ids.branch), root, { contentType: YAML });
  await make("note", "Field note", "template-fields", name => described("field", name, "A plain text field", { "schema:identifier": marker }), root);
  await make("survey", `Coastal survey ${marker}`, "templates", name => described("template", name, "A draft form"), shared);
  await open("survey", "templates");
  await open("inner", "folders");
  await make("theirs", "Element of the second user", "template-elements", name => described("element", name, "Made by the second user"), shared, { as: second });
  await make("handed", "Element handed over", "template-elements", name => described("element", name, "Made by the first user"), shared);
  const permissionsPath = at("template-elements", ids.handed) + "/permissions";
  expected(await mutate(user.auth, "PATCH", permissionsPath, { newOwnerId: other }, { etagPath: permissionsPath }), 200, "Handing an element over");

  if (categories) for (const [key, collection, chosen] of [["survey", "templates", [0]], ["first", "template-instances", [0, 1]]])
    expected(await call(user.auth, "POST", "/command/attach-categories",
      { artifactId: ids[key], categoryIds: chosen.map(index => categories[index]) }), 200, `Categorizing ${key}`);

  // A creation time is kept to the second, so the last artifact is made in a second of its own.
  await new Promise(resolve => setTimeout(resolve, 1100));
  await record("third", "Third record", inner, "CRC", false, null);
  const last = expected(await call(user.auth, "GET", at("template-instances", ids.third)), 200, "Reading third").body["pav:createdOn"];
  if (categories) expected(await call(user.auth, "POST", "/command/attach-categories",
    { artifactId: ids.third, categoryIds: [categories[1]] }), 200, "Categorizing third");

  const keyOf = new Map(Object.entries(ids).map(([key, id]) => [id, key]));
  return { root, ids, names, word, marker, vocabularies, categories, madeLast: new Date(last).toISOString(),
    /** The fixtures' keys for the identities of a listing, in order of key. An unknown one stands as it is. */
    keys: found => found.map(id => keyOf.get(id) ?? id).sort() };
}

/** The artifacts a search lists, and its total. */
export async function found(auth, fixtures, query, endpoint = "/search") {
  const response = await call(auth, "GET", `${endpoint}?${new URLSearchParams([["sort", "name"], ["limit", "50"], ["offset", "0"],
    ...Object.entries(query).flatMap(([name, value]) => [value].flat().map(each => [name, String(each)]))])}`);
  assert.equal(response.status, 200, `${endpoint} ${JSON.stringify(query)} answered ${response.status}: ${(response.text ?? "").slice(0, 300)}`);
  return { keys: fixtures.keys(response.body.resources.map(resource => resource["@id"])), total: response.body.totalCount, body: response.body };
}

/**
 * Waits until the index holds the fixtures as they now are. The worker indexes each change after the
 * request that made it has been answered, so every change made after an artifact's creation is asked for.
 */
export async function indexed(fixtures, { user, second }) {
  const inside = { folder_id: fixtures.root }, { categories } = fixtures;
  const probes = [
    [user, inside, 17], [user, { ...inside, publication_status: "bibo:published" }, 3], [user, { ...inside, is_open: "true" }, 4],
    [user, { ...inside, owned_by: second.profile["@id"] }, 2], [user, { ...inside, min_values: 4 }, 2],
    [user, { ...inside, is_based_on: fixtures.ids.study, boolean_path: "/" + FROZEN, boolean_answer: "answered" }, 3],
    ...(categories ? [[user, { ...inside, category_id: categories.join(",") }, 3]] : []),
    [second, { q: fixtures.word }, SHARED.length],
  ];
  let totals;
  const settled = await poll(async () => {
    totals = await Promise.all(probes.map(async ([person, query]) => (await found(person.auth, fixtures, query)).total));
    return { done: totals.every((total, index) => total === probes[index][2]) };
  }, { tries: 91, delayMs: 500 });
  assert.ok(settled.done, `The index holds ${JSON.stringify(totals)} of the fixtures, not ${JSON.stringify(probes.map(probe => probe[2]))}`);
}
