import assert from "node:assert/strict";
import { actors, artifactBody, call, enc, mutate, poll } from "./rest/lib.mjs";
import { journeyFolder } from "./journey-fixtures.mjs";
import { enterVersion, listed, modal, searchUntilListed } from "./workspace-journey-fixtures.mjs";

// Live end-to-end journey for head-draft renumbering across Workspace UI and all three stores
// (document, graph, search), plus live server refusals.
//
// Browser authentication stays with the first user. A second REST actor is granted temporary
// manager access to verify owner-only refusal; permissions are always restored in finally.
export async function renumberDraftJourney({ page, base, user, folderId, name, created, write, pass }) {
  folderId = await journeyFolder({ user, folderId, name, created }, "renumber draft");
  const stamp = String(Date.now());
  const searchToken = "RenumberProbe" + stamp;
  const templateName = `${name} ${searchToken}`;

  const createdTemplate = await call(
    user.auth,
    "POST",
    "/templates?folder_id=" + enc(folderId),
    artifactBody("template", templateName),
  );
  assert.equal(createdTemplate.status, 201, createdTemplate.text);
  const publishedId = createdTemplate.body["@id"];
  const publishedAt = "/templates/" + enc(publishedId);
  created.push({ collection: "templates", id: publishedId });

  const published = await call(
    user.auth,
    "PATCH",
    publishedAt + "/publication",
    { newVersion: "1.0.0" },
    { headers: { "If-Match": "*" } },
  );
  assert.ok([200, 201].includes(published.status), `publish failed: ${published.status} ${published.text}`);

  const createdDraft = await call(user.auth, "POST", "/command/create-draft-artifact", {
    "@id": publishedId,
    folderId,
    newVersion: "1.0.1",
    propagateSharing: false,
  });
  assert.ok([200, 201].includes(createdDraft.status), `create draft failed: ${createdDraft.status} ${createdDraft.text}`);
  const draftId = createdDraft.body["@id"];
  assert.ok(draftId && draftId !== publishedId);
  const draftAt = "/templates/" + enc(draftId);
  created.push({ collection: "templates", id: draftId });

  const rowWith = (version) =>
    page
      .locator("tbody tr")
      .filter({ has: page.getByRole("link", { name: templateName, exact: true }) })
      .filter({ hasText: version })
      .first();

  const dialog = () => page.getByRole("dialog", { name: "Renumber draft", exact: true });
  const dialogButton = (label) => dialog().getByRole("button", { name: label, exact: true });
  const dialogPart = (label) => dialog().getByRole("textbox", { name: label, exact: true });
  const menuItem = (label) => page.locator(".resource-menu").getByRole("button", { name: label, exact: true });

  async function openRenumberDialog(currentVersion) {
    await rowWith(currentVersion)
      .getByRole("button", { name: "Actions for " + templateName, exact: true })
      .click();
    const action = menuItem("Renumber draft");
    await action.waitFor();
    await action.click();
    await dialog().waitFor();
    await dialog().locator('form[aria-busy="false"]').waitFor();
    await dialogButton("Cancel").waitFor();
  }

  async function assertThreeStoresAgree(expectedVersion) {
    // 1. Document store
    const doc = await call(user.auth, "GET", draftAt);
    assert.equal(doc.status, 200, doc.text);
    assert.equal(doc.body["pav:version"], expectedVersion, "document pav:version");
    assert.equal(doc.body["bibo:status"], "bibo:draft", "document bibo:status");
    assert.equal(doc.body["pav:previousVersion"], publishedId, "document pav:previousVersion");

    // 2. Graph store (/details, /report, /versions)
    const details = await call(user.auth, "GET", draftAt + "/details");
    assert.equal(details.status, 200, details.text);
    assert.equal(details.body["pav:version"], expectedVersion, "graph /details pav:version");
    assert.equal(details.body.isLatestVersion, true, "graph /details isLatestVersion");
    assert.equal(details.body.isLatestDraftVersion, true, "graph /details isLatestDraftVersion");

    const report = await call(user.auth, "GET", draftAt + "/report");
    assert.equal(report.status, 200, report.text);
    assert.equal(report.body["pav:version"], expectedVersion, "graph /report pav:version");
    const reportVersions = report.body.versions ?? [];
    assert.equal(
      reportVersions.find((v) => v["@id"] === draftId)?.["pav:version"],
      expectedVersion,
      "graph /report versions entry for draft",
    );
    assert.equal(
      reportVersions.find((v) => v["@id"] === publishedId)?.["pav:version"],
      "1.0.0",
      "graph /report versions entry for predecessor",
    );

    const versions = await call(user.auth, "GET", draftAt + "/versions");
    assert.equal(versions.status, 200, versions.text);
    const versionResources = versions.body.resources ?? [];
    assert.equal(
      versionResources.find((v) => v["@id"] === draftId)?.["pav:version"],
      expectedVersion,
      "graph /versions entry for draft",
    );
    assert.equal(
      versionResources.find((v) => v["@id"] === publishedId)?.["pav:version"],
      "1.0.0",
      "graph /versions entry for predecessor",
    );

    // 3. Search store (OpenSearch projection, polled briefly for eventual consistency)
    const search = await poll(
      async () => {
        const res = await call(user.auth, "GET", `/search?q=${enc(searchToken)}&version=all&limit=20`);
        if (res.status !== 200) return { done: false, status: res.status };
        const resources = res.body?.resources ?? [];
        const draftHit = resources.find((r) => r["@id"] === draftId);
        const pubHit = resources.find((r) => r["@id"] === publishedId);
        return {
          done: draftHit?.["pav:version"] === expectedVersion && pubHit?.["pav:version"] === "1.0.0",
          draftVersion: draftHit?.["pav:version"],
          pubVersion: pubHit?.["pav:version"],
        };
      },
      { tries: 30, delayMs: 500 },
    );
    assert.equal(
      search.done,
      true,
      `search did not converge to draft=${expectedVersion}, published=1.0.0: ${JSON.stringify(search)}`,
    );
  }

  // Open the folder in Workspace and confirm both rows appear.
  await listed(page, base, folderId, templateName);
  await rowWith("1.0.0").waitFor();
  await rowWith("1.0.1").waitFor();

  // Published predecessor must NOT offer "Renumber draft" in its actions menu.
  await rowWith("1.0.0")
    .getByRole("button", { name: "Actions for " + templateName, exact: true })
    .click();
  await menuItem("Delete").waitFor();
  assert.equal(await menuItem("Renumber draft").count(), 0, "published row must not offer Renumber draft");
  await page.keyboard.press("Escape");

  // Open Renumber draft on the head draft (1.0.1) and verify client-side validation for <= 1.0.0.
  const versionRequests = [];
  const trackVersionRequest = (req) => {
    if (req.method() === "PATCH" && /\/version$/.test(new URL(req.url()).pathname)) {
      versionRequests.push(req.url());
    }
  };
  page.on("request", trackVersionRequest);
  try {
    await openRenumberDialog("1.0.1");
    assert.equal(await dialogPart("Major").inputValue(), "1");
    assert.equal(await dialogPart("Minor").inputValue(), "0");
    assert.equal(await dialogPart("Patch").inputValue(), "1");
    assert.equal(await dialogButton("Renumber draft").isDisabled(), true, "unchanged version disables submit");

    for (const refused of ["1.0.0", "0.9.9"]) {
      await enterVersion(page, refused);
      await dialog().getByRole("alert").filter({ hasText: "Use a version later than 1.0.0." }).waitFor();
      await dialogButton("Renumber draft").click();
    }
    assert.deepEqual(versionRequests, [], "refused client-side versions must not send PATCH /version");
  } finally {
    page.off("request", trackVersionRequest);
  }
  pass(
    "dialog-validation",
    "Renumber draft is offered on the head draft, absent on the published predecessor, and rejects versions at or below the predecessor before sending a request",
  );

  // Renumber upward: 1.0.1 -> 2.0.0 via Workspace UI.
  await enterVersion(page, "2.0.0");
  await dialog().getByRole("alert").waitFor({ state: "detached" });
  await write(
    page,
    "PATCH",
    /\/templates\/[^/]+\/version$/,
    () => dialogButton("Renumber draft").click(),
    200,
    true,
  );
  await modal(page).waitFor({ state: "hidden" });

  // Workspace row + Version tabs must show 2.0.0 immediately.
  await rowWith("2.0.0").waitFor();
  assert.equal(await rowWith("1.0.1").count(), 0, "old version 1.0.1 must no longer appear");
  await rowWith("2.0.0").locator("td").nth(1).click();
  await page.getByRole("tab", { name: "Version", exact: true }).click();
  const versionPanel = page.getByRole("tabpanel", { name: "Version", exact: true });
  await versionPanel.filter({ hasText: "2.0.0" }).waitFor();
  await versionPanel.locator(".previous-versions").filter({ hasText: "1.0.0" }).waitFor();
  await rowWith("1.0.0").locator("td").nth(1).click();
  await page.getByRole("tab", { name: "Version", exact: true }).click();
  await versionPanel.locator(".latest-version").filter({ hasText: "2.0.0" }).waitFor();

  await assertThreeStoresAgree("2.0.0");
  pass(
    "renumber-up-three-stores",
    "Renumbering a head draft upward updates Workspace and agrees across document, graph and search stores",
  );

  // Renumber downward above predecessor: 2.0.0 -> 1.1.0 via Workspace UI.
  await openRenumberDialog("2.0.0");
  await enterVersion(page, "1.1.0");
  await dialog().getByRole("alert").waitFor({ state: "detached" });
  await write(
    page,
    "PATCH",
    /\/templates\/[^/]+\/version$/,
    () => dialogButton("Renumber draft").click(),
    200,
    true,
  );
  await modal(page).waitFor({ state: "hidden" });
  await rowWith("1.1.0").waitFor();
  assert.equal(await rowWith("2.0.0").count(), 0, "previous draft version 2.0.0 must no longer appear");

  await assertThreeStoresAgree("1.1.0");

  // Confirm Workspace search UI itself displays the draft at 1.1.0.
  const searchListed = await searchUntilListed(page, templateName, { query: searchToken });
  assert.equal(searchListed.done, true, "Workspace search did not list renumbered template");
  await rowWith("1.1.0").waitFor();
  pass(
    "renumber-down-three-stores",
    "Renumbering a head draft downward above its published predecessor updates Workspace and agrees across document, graph and search stores",
  );

  // Live server refusals: published artifact, <= predecessor, missing If-Match, stale If-Match, non-owner.
  const pubRead = await call(user.auth, "GET", publishedAt);
  assert.equal(pubRead.status, 200, pubRead.text);
  const pubEtag = pubRead.headers.get("etag");
  assert.ok(pubEtag, "published artifact must return ETag");

  const pubRefusal = await call(
    user.auth,
    "PATCH",
    publishedAt + "/version",
    { newVersion: "3.0.0" },
    { headers: { "If-Match": pubEtag } },
  );
  assert.equal(pubRefusal.status, 400, pubRefusal.text);
  assert.equal(pubRefusal.body?.errorKey, "publishedArtifactCanNotBeChanged", pubRefusal.text);

  const draftRead = await call(user.auth, "GET", draftAt);
  assert.equal(draftRead.status, 200, draftRead.text);
  const draftEtag = draftRead.headers.get("etag");
  assert.ok(draftEtag, "draft artifact must return ETag");

  for (const invalidVersion of ["1.0.0", "0.9.9"]) {
    const lowRefusal = await call(
      user.auth,
      "PATCH",
      draftAt + "/version",
      { newVersion: invalidVersion },
      { headers: { "If-Match": draftEtag } },
    );
    assert.equal(lowRefusal.status, 400, `${invalidVersion}: ${lowRefusal.text}`);
    assert.equal(lowRefusal.body?.errorReasonKey, "versionNotAbovePredecessor", `${invalidVersion}: ${lowRefusal.text}`);
  }

  const missingIfMatch = await call(user.auth, "PATCH", draftAt + "/version", { newVersion: "3.0.0" });
  assert.equal(missingIfMatch.status, 428, missingIfMatch.text);
  assert.equal(missingIfMatch.body?.errorKey, "artifactPreconditionRequired", missingIfMatch.text);

  const staleIfMatch = await call(
    user.auth,
    "PATCH",
    draftAt + "/version",
    { newVersion: "3.0.0" },
    { headers: { "If-Match": '"999"' } },
  );
  assert.equal(staleIfMatch.status, 412, staleIfMatch.text);
  assert.equal(staleIfMatch.body?.errorKey, "artifactHasMovedOn", staleIfMatch.text);

  // Non-owner with manager permission is refused 403 versioningOnlyByOwner.
  const { user2 } = await actors();
  const permPath = draftAt + "/permissions";
  const origPerms = await call(user.auth, "GET", permPath);
  assert.equal(origPerms.status, 200, origPerms.text);
  try {
    const grant = await mutate(user.auth, "PUT", permPath, {
      owner: { "@id": origPerms.body.owner["@id"] },
      userPermissions: [{ user: { "@id": user2.profile["@id"] }, role: "manager" }],
      groupPermissions: origPerms.body.groupPermissions.map((g) => ({
        group: { "@id": g.group["@id"] },
        role: g.role,
      })),
    });
    assert.equal(grant.status, 200, grant.text);

    const nonOwnerRefusal = await call(
      user2.auth,
      "PATCH",
      draftAt + "/version",
      { newVersion: "3.0.0" },
      { headers: { "If-Match": draftEtag } },
    );
    assert.equal(nonOwnerRefusal.status, 403, nonOwnerRefusal.text);
    assert.equal(nonOwnerRefusal.body?.errorKey, "versioningOnlyByOwner", nonOwnerRefusal.text);
  } finally {
    const restore = await mutate(user.auth, "PUT", permPath, {
      owner: { "@id": origPerms.body.owner["@id"] },
      userPermissions: origPerms.body.userPermissions.map((g) => ({
        user: { "@id": g.user["@id"] },
        role: g.role,
      })),
      groupPermissions: origPerms.body.groupPermissions.map((g) => ({
        group: { "@id": g.group["@id"] },
        role: g.role,
      })),
    });
    assert.equal(restore.status, 200, restore.text);
  }

  // Confirm none of the refused calls mutated any store.
  await assertThreeStoresAgree("1.1.0");
  pass(
    "live-server-refusals",
    "The live resource server refuses published artifacts, versions not above predecessor, missing or stale If-Match, and non-owners without mutating any store",
  );
}
