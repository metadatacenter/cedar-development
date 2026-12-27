import assert from "node:assert/strict";
import { actors, call, enc, mutate } from "./rest/lib.mjs";
import { diseaseRecord } from "./metadata-journey-fixtures.mjs";
import { confirmLabel, enterVersion, listed, menu, modal, save, showInformation } from "./workspace-journey-fixtures.mjs";

// The journey publishes a template and drafts its next version through Workspace's row actions. A
// record made before publication stays based on the template it was made from, and the template's
// Version tab shows the published version and its draft from either row. The template has the
// fields the full smoke authors in Designer.
//
// A second REST actor temporarily owns the template to prove real owner-only refusals.
// Browser authentication stays with the first user. Ownership and permissions are restored in finally.
export async function publicationJourney(args) {
  const { page, base, user, name, write, pass } = args;
  const activate = args.activate ?? (target => target.click());
  const templateName = name + " published template";
  const record = await diseaseRecord(args, "publication", { template: templateName, instance: name + " published metadata" });
  const other = args.otherUser ?? (await actors()).user2;
  const checkpoint = args.checkpoint ?? (async () => {});
  const permissionPath = "/templates/" + enc(record.templateId) + "/permissions";
  async function refusedAsFormerOwner(kind, method, path, version) {
    const original = await call(user.auth, "GET", permissionPath);
    assert.equal(original.status, 200);
    const before = await call(user.auth, "GET", "/templates/" + enc(record.templateId));
    assert.equal(before.status, 200);
    try {
      const transfer = await mutate(user.auth, "PATCH", permissionPath, {newOwnerId: other.profile["@id"]}, {etagPath: permissionPath});
      assert.equal(transfer.status, 200, transfer.text);
      const grant = await mutate(other.auth, "PUT", permissionPath, {
        owner: {"@id": other.profile["@id"]},
        userPermissions: [{user: {"@id": user.profile["@id"]}, role: "editor"}], groupPermissions: [],
      });
      assert.equal(grant.status, 200, grant.text);
      const refusal = await write(page, method, path,
        () => activate(modal(page).getByRole("button", {name: confirmLabel(method, path), exact: true})), 403);
      assert.equal(refusal?.errorKey, "versioningOnlyByOwner");
      await modal(page).getByRole("alert").filter({hasText: "Only the owner"}).waitFor();
      const parts = version.split(".");
      for (const [index, label] of ["Major", "Minor", "Patch"].entries())
        assert.equal(await modal(page).getByRole("textbox", {name: label, exact: true}).inputValue(), parts[index]);
      assert.equal(await modal(page).getByRole("button", {name: "Retry", exact: true}).count(), 0);
      const after = await call(other.auth, "GET", "/templates/" + enc(record.templateId));
      assert.equal(after.status, 200);assert.deepEqual(after.body, before.body);
      await checkpoint(kind + "-refused", page);
    } finally {
      const current = await call(other.auth, "GET", permissionPath);
      if (current.status === 200 && current.body.owner?.["@id"] === other.profile["@id"]) {
        const back = await mutate(other.auth, "PATCH", permissionPath, {newOwnerId: user.profile["@id"]}, {etagPath: permissionPath});
        assert.equal(back.status, 200, back.text);
      }
      const restore = await mutate(user.auth, "PUT", permissionPath, {
        owner: {"@id": original.body.owner["@id"]},
        userPermissions: original.body.userPermissions.map(g => ({user: {"@id": g.user["@id"]}, role: g.role})),
        groupPermissions: original.body.groupPermissions.map(g => ({group: {"@id": g.group["@id"]}, role: g.role})),
      });
      assert.equal(restore.status, 200, restore.text);
    }
    pass(kind + "-refusal", "A real non-owner refusal preserves the requested version and stores no artifact changes; ownership is restored");
  }
  await listed(page, base, record.folderId, templateName);
  await menu(page, templateName, "Publish", activate);
  await enterVersion(page, "1.0.0");
  await refusedAsFormerOwner("publication", "PATCH", /\/publication$/, "1.0.0");
  await save(page, write, "PATCH", /\/publication$/, [200, 201], false, activate);
  await listed(page, base, record.folderId, templateName);
  await checkpoint("publication-recovered", page, {artifactId: record.templateId, version: "1.0.0 Published"});
  await menu(page, templateName, "Create Draft", activate);
  await enterVersion(page, "1.1.0");
  await refusedAsFormerOwner("draft-creation", "POST", "/command/create-draft-artifact", "1.1.0");
  const draft = await save(page, write, "POST", "/command/create-draft-artifact", 201, false, activate);

  assert.ok(draft["@id"]);
  assert.notEqual(draft["@id"], record.templateId);
  assert.equal((await call(user.auth, "GET", "/template-instances/" + enc(record.id))).body["schema:isBasedOn"],
    record.templateId);
  pass("metadata-template-identity", "Publish/new draft preserves metadata template identity");
  await listed(page, base, record.folderId, templateName);
  await checkpoint("draft-creation-recovered", page, {artifactId: draft["@id"], version: "1.1.0 Draft"});
  await showInformation(page, templateName, activate);
  await activate(page.getByRole("tab", { name: "Version", exact: true }));
  // The tab describes the selected version and names the other one: the draft
  // as the latest version, or the published template as a previous one.
  // Details is a tab panel too, so the panel is found by the tab that labels it.
  const panel = page.getByRole("tabpanel", { name: "Version", exact: true });
  const versionCell = panel.locator("dd").nth(1);
  await versionCell.waitFor();
  const shown = (await versionCell.textContent()).trim();
  assert.ok(["1.0.0", "1.1.0"].includes(shown), `Version tab shows ${shown}`);
  await panel
    .locator(shown === "1.0.0" ? ".latest-version" : ".previous-versions")
    .filter({ hasText: shown === "1.0.0" ? "· 1.1.0 · Draft" : "· 1.0.0 · Published" })
    .waitFor();
  await activate(page.getByRole("tab", { name: "Details", exact: true }));
  pass("version-panels", "Details and Version panels show the published/draft chain");
}
