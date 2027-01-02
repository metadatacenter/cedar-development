import { test } from "node:test";
import assert from "node:assert/strict";
import { startDataCiteStandIn } from "./datacite-standin.mjs";

const BASIC = (user, pass) => "Basic " + Buffer.from(`${user}:${pass}`, "utf8").toString("base64");

test("stand-in DataCite server binds loopback, verifies Basic Auth, tracks draft-to-findable lifecycle and counts requests", async () => {
  const standIn = await startDataCiteStandIn({
    repositoryId: "CEDAR.TEST",
    password: "test-only-password",
    prefix: "10.82658",
  });
  const auth = BASIC("CEDAR.TEST", "test-only-password");
  try {
    assert.match(standIn.endpoint, /^http:\/\/127\.0\.0\.1:\d+\/dois$/);
    assert.equal(standIn.dataCiteRequestCount(), 0);

    // Unauthenticated or bad-credential calls are refused with 401.
    const noAuth = await fetch(standIn.endpoint);
    assert.equal(noAuth.status, 401);
    const badAuth = await fetch(standIn.endpoint, { headers: { Authorization: BASIC("CEDAR.TEST", "wrong") } });
    assert.equal(badAuth.status, 401);
    assert.equal(standIn.dataCiteRequestCount(), 2);

    // Create a draft DOI via POST /dois.
    const doi = "10.82658/unit-0001";
    const landingPage = "https://openview.metadatacenter.orgx/templates/00000000-0000-4000-8000-000000000001";
    const draftPayload = {
      data: {
        type: "dois",
        attributes: {
          doi,
          url: landingPage,
          titles: [{ title: "Draft Title" }],
          creators: [{ name: "Doe, Jane", nameType: "Personal" }],
          publisher: "CEDAR",
          publicationYear: 2026,
          types: { resourceTypeGeneral: "Other", resourceType: "Template" },
        },
      },
    };
    const created = await fetch(standIn.endpoint, {
      method: "POST",
      headers: { Authorization: auth, "Content-Type": "application/vnd.api+json" },
      body: JSON.stringify(draftPayload),
    });
    assert.equal(created.status, 201);
    const createdBody = await created.json();
    assert.equal(createdBody.data.id, doi);
    assert.equal(createdBody.data.attributes.state, "draft");
    assert.equal(standIn.state(doi), "draft");

    // Duplicate create is refused with 422.
    const dup = await fetch(standIn.endpoint, {
      method: "POST",
      headers: { Authorization: auth, "Content-Type": "application/vnd.api+json" },
      body: JSON.stringify(draftPayload),
    });
    assert.equal(dup.status, 422);

    // Draft search by landing page returns the draft; GET /dois/{doi} returns it.
    const listed = await fetch(`${standIn.endpoint}?state=draft&query=${encodeURIComponent(`url:"${landingPage}"`)}`, {
      headers: { Authorization: auth },
    });
    assert.equal(listed.status, 200);
    assert.deepEqual((await listed.json()).data.map(item => item.id), [doi]);

    const readDraft = await fetch(`${standIn.endpoint}/${doi}?affiliation=true`, {
      headers: { Authorization: auth },
    });
    assert.equal(readDraft.status, 200);
    assert.equal((await readDraft.json()).data.attributes.state, "draft");

    // Promote draft to findable via PUT /dois/{doi} with event: "publish".
    const publishPayload = structuredClone(draftPayload);
    publishPayload.data.attributes.event = "publish";
    const published = await fetch(`${standIn.endpoint}/${doi}`, {
      method: "PUT",
      headers: { Authorization: auth, "Content-Type": "application/vnd.api+json" },
      body: JSON.stringify(publishPayload),
    });
    assert.equal(published.status, 200);
    const publishedBody = await published.json();
    assert.equal(publishedBody.data.attributes.state, "findable");
    assert.equal(standIn.state(doi), "findable");
    assert.equal(standIn.record(doi).event, undefined);

    // Draft-only listing no longer returns a findable DOI.
    const listedAfter = await fetch(`${standIn.endpoint}?state=draft&query=${encodeURIComponent(`url:"${landingPage}"`)}`, {
      headers: { Authorization: auth },
    });
    assert.equal(listedAfter.status, 200);
    assert.deepEqual((await listedAfter.json()).data, []);

    // No-op CompTox endpoint answers [] without incrementing DataCite request count.
    const countBeforeNoop = standIn.dataCiteRequestCount();
    const noop = await fetch(`${standIn.compToxPrefix}chemical/list/chemicals/search/by-listname/PFASSTRUCTV6`);
    assert.equal(noop.status, 200);
    assert.deepEqual(await noop.json(), []);
    assert.equal(standIn.dataCiteRequestCount(), countBeforeNoop);
  } finally {
    await standIn.close();
  }
});
