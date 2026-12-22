import { responseContractProblem } from './rest/response-contract.mjs';
// Fixtures and checks for composed coded value constraints, used by the value-constraint journey.
//
// A coded value constraint can reference another published one at an exact version, intersect
// operands and exclude terms. The resource server resolves every reference as the exact published
// revision it names, and the terminology server evaluates the resolved rules from its local
// snapshots. These checks exercise expansion, membership, the semantic diff, the search a bound
// field drives, reference-safe deletion, and the evaluation of a private dependency of a shared
// definition without disclosing it, all through the running stack.
//
// The rules use ISSVA, which the standard local terminology store and the fresh Docker stack's
// fixture both serve. Two of its branches overlap only in part. Simple vascular malformation and
// Vascular anomaly of major named vessel share the arteriovenous fistulas, so their intersection is
// smaller than either. The expected sets are computed from each atomic operand's own expansion, so
// the checks hold the composition to its set algebra rather than to a copy of one release's terms.
//
// Like value-constraint-fixtures.mjs, the module takes the requests and assertions it uses from its
// caller.

export const YAML = "application/yaml";
export const VERSION = "1.0.0";

const ISSVA_ACRONYM = "ISSVA";
const ISSVA = "http://purl.bioontology.org/ontology/ISSVA/";
const term = (code, label) => Object.freeze({ iri: ISSVA + code, label });

/** The ISSVA terms the composed rules name. */
export const TERMS = Object.freeze({
  // The base definition's branch.
  capillary: term("ISSVA_036", "Capillary malformation"),
  // The two intersected branches.
  simple: term("ISSVA_135", "Simple vascular malformation"),
  majorVessel: term("ISSVA_143", "Vascular anomaly of major named vessel"),
  // The private definition's branch.
  communication: term("ISSVA_004", "Anomaly of communication"),
  // Excluded: one admitted through the reference, one through the intersection.
  nevus: term("ISSVA_103", "Nevus simplex"),
  sporadicFistula: term("ISSVA_138", "Sporadic arteriovenous fistula"),
  // Admitted through the intersection only.
  fistula: term("ISSVA_019", "Arteriovenous fistula"),
  // In the first intersected branch but not the second, so the intersection leaves it out.
  venous: term("ISSVA_148", "Venous malformation"),
});

const branchYaml = (t, indent) => [
  `${indent}- type: branch`,
  `${indent}  sourceAcronym: ${ISSVA_ACRONYM}`,
  `${indent}  sourceName: ${ISSVA_ACRONYM}`,
  `${indent}  termBaseIri: ${t.iri}`,
  `${indent}  termBaseLabel: ${t.label}`,
  `${indent}  termMaxDepth: 0`,
];
const classYaml = (t, indent) => [
  `${indent}- type: class`,
  `${indent}  sourceAcronym: ${ISSVA_ACRONYM}`,
  `${indent}  termIri: ${t.iri}`,
  `${indent}  termType: class`,
  `${indent}  termLabel: ${t.label}`,
];
const referenceYaml = (id, indent) => [`${indent}- type: reference`, `${indent}  id: ${id}`, `${indent}  version: ${VERSION}`];
const definition = (name, description, lines) =>
  ["type: value-constraint", `name: ${name}`, `description: ${description}`, "datatype: iri", ...lines, ""].join("\n");

/** One branch, as a definition. */
export const branchDefinitionYaml = (name, t) =>
  definition(name, `Synthetic coded definition holding the ${t.label} branch of ISSVA.`, ["values:", ...branchYaml(t, "  ")]);

/** The composed definition: the base by exact reference, an intersection of two branches, and two exclusions. */
export const composedDefinitionYaml = (name, baseId) => definition(name,
  "Synthetic composed definition holding a referenced branch and an intersection of two branches, less two terms.", [
    "values:",
    ...referenceYaml(baseId, "  "),
    "  - type: intersection",
    "    of:",
    ...branchYaml(TERMS.simple, "      "),
    ...branchYaml(TERMS.majorVessel, "      "),
    "exclude:",
    ...classYaml(TERMS.nevus, "  "),
    ...classYaml(TERMS.sporadicFistula, "  "),
  ]);

/** A shared definition whose only source is a private one. */
export const wrapperDefinitionYaml = (name, privateId) => definition(name,
  "Synthetic shared definition that references a private one and excludes one term.", [
    "values:", ...referenceYaml(privateId, "  "), "exclude:", ...classYaml(TERMS.fistula, "  "),
  ]);

/** A controlled-term field bound to a definition at an exact version. */
export const controlledBindingYaml = (name, constraintId) => [
  "type: controlled-term-field",
  `name: ${name}`,
  "description: Synthetic consumer of the journey's composed definition.",
  "constraint:",
  `  id: ${constraintId}`,
  `  version: ${VERSION}`,
  "",
].join("\n");

const sorted = set => [...set].sort();
const difference = (a, b) => new Set([...a].filter(x => !b.has(x)));
const intersection = (a, b) => new Set([...a].filter(x => b.has(x)));
const union = (a, b) => new Set([...a, ...b]);
const short = iri => iri.slice(iri.lastIndexOf("/") + 1);
const show = set => JSON.stringify(sorted(set).map(short));
/** Whether two sets hold the same members. */
const same = (a, b) => a.size === b.size && [...a].every(x => b.has(x));

/**
 * The composition checks, bound to the caller's requests and assertions.
 *
 * `call(auth, method, path, body, opts)` and `mutate(...)` are the REST harness's request helpers,
 * `create(collection, path, body, contentType)` makes a resource and records it for cleanup first,
 * `expect(what, response, ...statuses)` asserts a status and `ok(condition, what)` a condition.
 * `other` is the second test user, who never owns anything here. `bases` holds the terminology and
 * OpenView server addresses.
 */
export function compositionChecks({ call, mutate, enc, user, other, folderId, names, create, expect, ok, bases }) {
  const auth = user.auth;
  const at = id => "/value-constraints/" + enc(id);

  const contract = (operation, reply) => {
    const problem = responseContractProblem(operation, reply);
    ok(!problem, operation + " response: " + problem);
    return reply;
  };

  /** Every member an expansion answer lists, by IRI. Fails unless the answer is complete. */
  async function expandAll(what, path, requester = auth, opts = {}) {
    const members = new Set();
    for (let offset = 0; ; offset += 200) {
      const reply = expect(what, await call(requester, "GET", `${path}/expand?limit=200&offset=${offset}`, undefined, opts), 200);
      contract(opts.base === bases.openview ? "publicExpansion" : "definitionExpansion", reply);
      ok(reply.body?.status === "complete" && reply.body?.totalCapped === false,
        `${what}: the expansion is complete, not ${reply.body?.status}: ${JSON.stringify(reply.body?.diagnostics ?? [])}`);
      for (const member of reply.body.members ?? []) members.add(member.iri);
      if (offset + 200 >= reply.body.total) {
        ok(members.size === reply.body.total, `${what}: the pages list ${members.size} of ${reply.body.total} members`);
        return { members, text: reply.text };
      }
    }
  }

  /** What the terminology server alone admits for one branch, without any saved definition. */
  async function branchMembers(t) {
    const reply = await call(auth, "POST", "/value-constraints/expand", {
      valueConstraints: { values: [{ type: "branch", sourceAcronym: ISSVA_ACRONYM, sourceName: ISSVA_ACRONYM,
        termBaseIri: t.iri, termBaseLabel: t.label, termMaxDepth: 0 }] },
      limit: 200, offset: 0,
    }, { base: bases.terminology });
    expect(`expand the ${t.label} branch statelessly`, reply, 200);
    contract("draftExpansion", reply);
    ok(reply.body?.status === "complete" && reply.body.total <= 200,
      `the local terminology store expands the ISSVA ${t.label} branch completely: ${reply.text?.slice(0, 300)}`);
    return new Set(reply.body.members.map(member => member.iri));
  }

  /** Makes a coded draft and publishes it at VERSION. Answers its identity. */
  async function publish(what, yaml) {
    const draft = await create("value-constraints", "/value-constraints?folder_id=" + enc(folderId), yaml, YAML);
    contract("createDefinition", draft);
    const id = draft.body["@id"];
    ok(draft.body?._valueConstraints?.datatype === "iri", `${what} is coded`);
    contract("publishDefinition", expect(`publish ${what}`, await call(auth, "PATCH", at(id) + "/publication", { newVersion: VERSION },
      { headers: { "If-Match": draft.headers.get("etag") } }), 200));
    const published = expect(`read ${what}`, await call(auth, "GET", at(id)), 200);
    contract("definition", published);
    ok(published.body?.["bibo:status"] === "bibo:published" && published.body?.["pav:version"] === VERSION,
      `${what} is published at ${VERSION}`);
    return { id, body: published.body };
  }

  /** The verification of one term, through the resource server's route for a saved definition. */
  async function verdict(id, t, requester = auth) {
    const reply = expect(`validate ${t.label}`, await call(requester, "POST", at(id) + "/validate-term", { termIri: t.iri }), 200);
    return contract("definitionVerdict", reply).body?.status;
  }

  return {
    /**
     * Checks that the local store serves ISSVA, and publishes the base and the composed definition.
     * Answers the identities and the expected membership.
     */
    async publishComposition() {
      const served = await call(auth, "GET", "/versions/current?source_acronym=" + ISSVA_ACRONYM, undefined, { base: bases.terminology });
      ok(served.status === 200 && served.body?.id,
        `the composition checks need ISSVA in the local terminology store, which answered ${served.status}: ${served.text?.slice(0, 200)}`);

      const capillary = await branchMembers(TERMS.capillary);
      const simple = await branchMembers(TERMS.simple);
      const majorVessel = await branchMembers(TERMS.majorVessel);
      const both = intersection(simple, majorVessel);
      // The rules prove nothing unless the store places the named terms where the rules expect them.
      ok(capillary.has(TERMS.nevus.iri), `ISSVA places ${TERMS.nevus.label} under ${TERMS.capillary.label}`);
      ok(both.has(TERMS.fistula.iri) && both.has(TERMS.sporadicFistula.iri),
        `ISSVA places the arteriovenous fistulas under both intersected branches: ${show(both)}`);
      ok(simple.has(TERMS.venous.iri) && !majorVessel.has(TERMS.venous.iri),
        `ISSVA places ${TERMS.venous.label} under ${TERMS.simple.label} only`);
      ok(both.size < simple.size && both.size < majorVessel.size, "the intersected branches overlap only in part");
      ok(intersection(capillary, both).size === 0, "the referenced branch and the intersection are disjoint");

      const base = await publish("the base definition", branchDefinitionYaml(names.baseConstraint, TERMS.capillary));
      const composed = await publish("the composed definition", composedDefinitionYaml(names.composedConstraint, base.id));
      const rules = composed.body._valueConstraints;
      ok(rules.values?.[0]?.type === "reference" && rules.values[0].id === base.id && rules.values[0].version === VERSION,
        "the composed definition references the base at its exact version");
      ok(rules.values?.[1]?.type === "intersection" && rules.values[1].of?.length === 2,
        "the composed definition intersects two operands");
      ok(rules.exclude?.map(operand => operand.termIri).join() === [TERMS.nevus.iri, TERMS.sporadicFistula.iri].join(),
        "the composed definition excludes two terms");
      ok(rules.values[1].of.every(operand => operand.version?.id === served.body.id),
        `publication pins each intersected branch to the served ISSVA release: ${JSON.stringify(rules.values[1])}`);

      const excluded = new Set([TERMS.nevus.iri, TERMS.sporadicFistula.iri]);
      const expected = difference(union(capillary, both), excluded);
      return { baseId: base.id, composedId: composed.id, capillary, both, excluded, expected };
    },

    /** Expansion and membership of the composed definition through the resource server. */
    async checkEvaluation(fixture) {
      const base = await expandAll("expand the base definition", at(fixture.baseId));
      ok(same(base.members, fixture.capillary), `the base expands to its branch: ${show(base.members)}`);
      const composed = await expandAll("expand the composed definition", at(fixture.composedId));
      ok(same(composed.members, fixture.expected),
        `the composed definition expands to (referenced ∪ intersection) less the exclusions: expected ${show(fixture.expected)}, `
        + `received ${show(composed.members)}`);
      ok(composed.members.has(TERMS.fistula.iri), `the expansion includes ${TERMS.fistula.label}, admitted by the intersection`);
      for (const t of [TERMS.nevus, TERMS.sporadicFistula, TERMS.venous])
        ok(!composed.members.has(t.iri), `the expansion leaves out ${t.label}`);
      const filtered = expect("filter the expansion", await call(auth, "GET", at(fixture.composedId) + "/expand?filter=fistula&limit=200"), 200);
      const filteredIris = new Set(filtered.body.members.map(member => member.iri));
      ok(same(filteredIris, new Set([...fixture.expected].filter(iri => fixture.both.has(iri)))),
        `a filtered expansion finds exactly the admitted fistulas: ${show(filteredIris)}`);

      ok(await verdict(fixture.composedId, TERMS.fistula) === "passed", `the composed definition admits ${TERMS.fistula.label}`);
      ok(await verdict(fixture.composedId, TERMS.capillary) === "passed", `the composed definition admits ${TERMS.capillary.label} through its reference`);
      for (const t of [TERMS.nevus, TERMS.sporadicFistula, TERMS.venous])
        ok(await verdict(fixture.composedId, t) === "failed", `the composed definition refuses ${t.label}`);
    },

    /** The search and membership checks a field bound to the composed definition drives, from its snapshot. */
    async checkBoundField(fixture) {
      const made = await create("template-fields", "/template-fields?folder_id=" + enc(folderId),
        controlledBindingYaml(names.composedField, fixture.composedId), YAML);
      const field = made.body;
      ok(field?._valueConstraintRef?.id === fixture.composedId && field._valueConstraintRef.version === VERSION,
        "the field refers to the composed definition at its exact version");
      const rules = field._valueConstraints ?? {};
      const reference = rules.values?.find(operand => operand?.type === "reference");
      ok(reference?.id === fixture.baseId && reference.resolved?.values?.[0]?.termBaseIri === TERMS.capillary.iri,
        `the field's snapshot carries the referenced rules: ${JSON.stringify(reference)?.slice(0, 300)}`);
      ok(rules.exclude?.length === 2, "the field's snapshot carries the exclusions");

      // The metadata editor sends a controlled-term field's rules to the terminology server verbatim.
      const valueConstraints = { ontologies: rules.ontologies ?? [], valueSets: rules.valueSets ?? [],
        classes: rules.classes ?? [], branches: rules.branches ?? [], actions: rules.actions ?? [],
        values: rules.values, exclude: rules.exclude };
      const search = async inputText => {
        const reply = expect(`search the bound field for "${inputText}"`, await call(auth, "POST", "/bioportal/integrated-search",
          { inputText, valueConstraints, limit: 50, offset: 0 }, { base: bases.terminology }), 200);
        return new Set((reply.body?.collection ?? []).map(item => item["@id"]));
      };
      const fistulas = await search("fistula");
      ok(fistulas.has(TERMS.fistula.iri) && !fistulas.has(TERMS.sporadicFistula.iri),
        `the bound field offers ${TERMS.fistula.label} and not the excluded ${TERMS.sporadicFistula.label}: ${show(fistulas)}`);
      ok([...fistulas].every(iri => fixture.expected.has(iri)), `every fistula the field offers is admitted: ${show(fistulas)}`);
      ok(!(await search(TERMS.nevus.label)).has(TERMS.nevus.iri), `the bound field does not offer the excluded ${TERMS.nevus.label}`);
      ok(!(await search(TERMS.venous.label)).has(TERMS.venous.iri), `the bound field does not offer ${TERMS.venous.label}, which the intersection leaves out`);
      const telangiectasia = await search("telangiectasia");
      ok(telangiectasia.size > 0 && [...telangiectasia].every(iri => fixture.expected.has(iri)),
        `the bound field offers the referenced branch's terms and only admitted ones: ${show(telangiectasia)}`);

      const verify = async t => {
        const reply = expect(`verify ${t.label} against the bound field`, await call(auth, "POST", "/bioportal/validate-term",
          { termIri: t.iri, valueConstraints: rules }, { base: bases.terminology }), 200);
        return contract("definitionVerdict", reply).body?.status;
      };
      ok(await verify(TERMS.fistula) === "passed", `the bound field's snapshot admits ${TERMS.fistula.label}`);
      ok(await verify(TERMS.nevus) === "failed", `the bound field's snapshot refuses the excluded ${TERMS.nevus.label}`);
      return { fieldId: field["@id"] };
    },

    /** The semantic diff between the base and the composed definition, in both directions. */
    async checkDiff(fixture) {
      const added = difference(fixture.expected, fixture.capillary);
      const removed = difference(fixture.capillary, fixture.expected);
      ok(same(removed, new Set([TERMS.nevus.iri])), `only ${TERMS.nevus.label} leaves the base: ${show(removed)}`);
      const diff = async (after, before) => {
        const reply = expect("diff", await call(auth, "GET", at(after) + "/diff?against=" + enc(before)), 200);
        contract("definitionDiff", reply);
        ok(reply.body?.status === "complete", `the diff is complete, not ${reply.body?.status}: ${reply.text?.slice(0, 300)}`);
        const iris = list => new Set((list ?? []).map(member => member.iri));
        return { added: iris(reply.body.added), removed: iris(reply.body.removed), body: reply.body };
      };
      const forward = await diff(fixture.composedId, fixture.baseId);
      ok(same(forward.added, added) && same(forward.removed, removed),
        `the composed definition against the base adds ${show(added)} and removes ${show(removed)}; `
        + `the diff added ${show(forward.added)} and removed ${show(forward.removed)}`);
      const backward = await diff(fixture.baseId, fixture.composedId);
      ok(same(backward.added, removed) && same(backward.removed, added),
        `the base against the composed definition reverses the diff: added ${show(backward.added)}, removed ${show(backward.removed)}`);
      return { added, removed };
    },

    /** A referenced definition cannot be deleted while a published definition references it. */
    async checkReferencedDelete(id, what) {
      const refused = await mutate(auth, "DELETE", at(id));
      expect(`delete ${what} while it is referenced`, refused, 409);
      expect(`read ${what} after the refused delete`, await call(auth, "GET", at(id)), 200);
    },

    /**
     * Publishes a private definition and a shared one that references it, shares the second with
     * everybody and opens it in OpenView. The second user and an anonymous OpenView reader then
     * evaluate the shared definition while neither can read the private one.
     */
    async checkPrivateSnapshot({ everybody, permissions }) {
      const hidden = await publish("the private definition", branchDefinitionYaml(names.privateConstraint, TERMS.communication));
      const shared = await publish("the shared definition", wrapperDefinitionYaml(names.sharedConstraint, hidden.id));
      expect("share the shared definition with everybody", await mutate(auth, "PUT", at(shared.id) + "/permissions",
        permissions(user.profile["@id"], { groups: [[everybody["@id"], "viewer"]] })), 200);
      const details = await call(auth, "GET", at(shared.id) + "/details");
      expect("open the shared definition in OpenView", await call(auth, "PATCH", at(shared.id), { isOpen: true },
        { headers: { "If-Match": details.headers?.get("etag") } }), 200);

      const owner = await expandAll("expand the private definition as its owner", at(hidden.id));
      const expected = difference(owner.members, new Set([TERMS.fistula.iri]));
      ok(owner.members.has(TERMS.fistula.iri) && owner.members.has(TERMS.sporadicFistula.iri),
        `the private branch holds both fistulas: ${show(owner.members)}`);

      // The second user reads and evaluates the shared definition, and cannot reach the private one.
      expect("the second user reads the shared definition", await call(other.auth, "GET", at(shared.id)), 200);
      for (const suffix of ["", "/expand", "/versions"])
        expect(`the second user reads the private definition${suffix}`, await call(other.auth, "GET", at(hidden.id) + suffix), 403, 404);
      expect("the second user verifies a term against the private definition",
        await call(other.auth, "POST", at(hidden.id) + "/validate-term", { termIri: TERMS.fistula.iri }), 403, 404);
      const seen = await expandAll("the second user expands the shared definition", at(shared.id), other.auth);
      ok(same(seen.members, expected), `the second user's expansion is the private branch less the exclusion: ${show(seen.members)}`);
      ok(!seen.text.includes(names.privateConstraint) && !seen.text.includes(hidden.id),
        "the expansion discloses neither the private definition's name nor its identity");
      ok(await verdict(shared.id, TERMS.sporadicFistula, other.auth) === "passed",
        `the second user's verification admits ${TERMS.sporadicFistula.label} through the private reference`);
      ok(await verdict(shared.id, TERMS.fistula, other.auth) === "failed",
        `the second user's verification refuses the excluded ${TERMS.fistula.label}`);

      // OpenView relays the evaluation anonymously and refuses the private definition.
      const anonymous = await expandAll("OpenView expands the shared definition anonymously", at(shared.id), null, { base: bases.openview });
      ok(same(anonymous.members, expected), `OpenView's expansion matches the second user's: ${show(anonymous.members)}`);
      ok(!anonymous.text.includes(names.privateConstraint), "OpenView's expansion does not disclose the private definition's name");
      for (const suffix of ["", "/expand"])
        expect(`OpenView reads the private definition${suffix}`, await call(null, "GET", at(hidden.id) + suffix, undefined,
          { base: bases.openview }), 401, 403, 404);

      return { privateId: hidden.id, sharedId: shared.id };
    },

    /** Deletes the composition's fixtures in reverse dependency order, checking each refusal and removal. */
    async removeInReverse({ sharedId, privateId, fieldId, composedId, baseId }) {
      const remove = async (id, collection, what) => {
        expect(`delete ${what}`, await mutate(auth, "DELETE", "/" + collection + "/" + enc(id)), 200, 204);
        expect(`read ${what} after deleting it`, await call(auth, "GET", "/" + collection + "/" + enc(id)), 404);
      };
      await remove(sharedId, "value-constraints", "the shared definition");
      await remove(privateId, "value-constraints", "the private definition, no longer referenced");
      await remove(fieldId, "template-fields", "the field bound to the composed definition");
      // The base is still referenced by the composed definition, though no field binds either.
      expect("delete the base while the composed definition still references it",
        await mutate(auth, "DELETE", at(baseId)), 409);
      await remove(composedId, "value-constraints", "the composed definition");
      await remove(baseId, "value-constraints", "the base definition, no longer referenced");
    },
  };
}

/**
 * Opens the composed definition in the standalone value-constraint designer that Designer hosts, and
 * checks the read-only composition and its expansion preview. Page errors and console errors raised
 * while the designer is open fail the check.
 */
export async function checkComposedInDesigner(page, { designer, enc, fixture, names, ok }) {
  const errors = [];
  const onPageError = error => errors.push("pageerror: " + error.message);
  const onConsole = message => { if (message.type() === "error") errors.push("console: " + message.text()); };
  page.on("pageerror", onPageError);
  page.on("console", onConsole);
  try {
    await page.goto(designer + "/value-constraints/edit/" + enc(fixture.composedId));
    const editor = page.locator("cedar-embeddable-value-constraint-designer");
    await editor.waitFor();
    await page.locator("#create-version").waitFor();
    const composition = editor.locator(".vc-composition--readonly");
    await composition.waitFor();
    await composition.getByText(names.baseConstraint).first().waitFor();
    const intersection = composition.locator(".vc-intersection-readonly");
    ok(await intersection.count() === 1, "the designer shows one intersection group");
    for (const t of [TERMS.simple, TERMS.majorVessel])
      await intersection.getByText(t.label).first().waitFor();
    const exclusions = composition.locator(".vc-exclude-readonly");
    for (const t of [TERMS.nevus, TERMS.sporadicFistula])
      await exclusions.getByText(t.label).first().waitFor();

    await editor.locator("#vc-tab-preview").click();
    const table = editor.locator(".vc-term-table");
    await table.waitFor();
    // The preview's first page holds the whole expansion, which is smaller than a page.
    const shown = new Set((await table.locator("td.vc-term-iri").allTextContents()).map(text => text.trim()));
    ok(same(shown, fixture.expected), `the designer's preview lists the expansion: expected ${show(fixture.expected)}, shown ${show(shown)}`);
    ok(errors.length === 0, "the designer raised no page or console error: " + errors.join("; "));
  } finally {
    page.off("pageerror", onPageError);
    page.off("console", onConsole);
  }
}
