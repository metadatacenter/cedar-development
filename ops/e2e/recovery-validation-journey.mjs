import assert from "node:assert/strict";
import {call, enc} from "./rest/lib.mjs";
import {journeyFolder} from "./journey-fixtures.mjs";
import {
  designerShows, draftIdSent, editAddress, hasNotes, keep, removeUsedField, versionCommand,
  versionedTemplate, versionsOf,
} from "./uncertain-create-journey.mjs";

/**
 * A new version whose reply was lost cannot be settled when another client has changed what the
 * check reads. The check then keeps the edit and the save guard, sends no version command and
 * adopts nothing. The changes are a real edit of the new draft after a committed version, and a
 * real publication of the source after an uncommitted one.
 */
export async function unresolvedVersionJourney(args) {
  const {page, designer, user, created, pass} = args;
  const folderId = await journeyFolder(args, "unresolved version");
  const read = async (path, status = 200) => {
    const result = await call(user.auth, "GET", path);
    assert.equal(result.status, status, `GET ${path}: ${result.text.slice(0, 600)}`);
    return result;
  };
  for (const outcome of ["changed-draft", "published-source"]) {
    const committed = outcome !== "published-source";
    const {templateId} = await versionedTemplate(user, folderId, `${args.name} unresolved ${outcome}`,
      (collection, id) => keep(created, collection, id));
    const sourcePath = "/templates/" + enc(templateId);
    const sent = [];
    const count = request => {
      if (request.method() === "POST" && versionCommand(new URL(request.url())))
        sent.push(draftIdSent(request));
    };
    page.on("request", count);
    try {
      await removeUsedField(page, designer, templateId);
      let draftId, failure;
      const lose = async route => {
        if (draftId || route.request().method() !== "POST") return route.fallback();
        try {
          draftId = draftIdSent(route.request());
          keep(created, "templates", draftId);
          if (committed) {
            const response = await route.fetch();
            assert.equal(response.status(), 201, await response.text());
          }
        } catch (error) { failure = error; }
        return route.abort("failed");
      };
      await page.route(versionCommand, lose);
      try {
        await page.locator("#save").click();
        const dialog = page.locator("#version-dialog");
        await dialog.waitFor();
        await dialog.getByRole("button", {name: "Create new draft", exact: true}).click();
        await page.locator("#message").filter({hasText: "cannot tell whether it was stored"}).waitFor();
      } finally { await page.unroute(versionCommand, lose); }
      assert.equal(failure, undefined, failure?.stack);
      const draftPath = "/templates/" + enc(draftId);

      if (outcome === "changed-draft") {
        const draft = await read(draftPath);
        const changed = await call(user.auth, "PUT", draftPath, {...draft.body, "schema:description": "Changed by another client"},
          {headers: {"If-Match": draft.headers.get("etag")}});
        assert.equal(changed.status, 200, changed.text.slice(0, 600));
      }
      if (outcome === "published-source") {
        const published = await call(user.auth, 'PATCH', publicationPath(templateId), { newVersion: "0.0.1"}, { headers: { 'If-Match': '*' } });
        assert.equal(published.status, 200, published.text.slice(0, 600));
      }
      const sourceBefore = await read(sourcePath);
      const draftBefore = committed ? (await read(draftPath)).body : (await read(draftPath, 404), null);

      await designerShows(page, "#check-save");
      await page.locator("#check-save").click();
      await page.locator("#message").filter({hasText: "The stored version could not be reconciled with your save. Your edits have been kept; saving remains blocked."}).waitFor();
      await page.locator("#state").filter({hasText: /^Save status unconfirmed$/}).waitFor();
      assert.equal(await page.locator("#save").isDisabled(), true, "an unresolved version keeps saving blocked");
      assert.equal(await hasNotes(page), false, "the edit stays in the designer");
      assert.ok(editAddress(new URL(page.url()), "templates", templateId), "the designer stays on the source");
      await designerShows(page, "#check-save");
      const source = await read(sourcePath);
      assert.deepEqual([source.body, source.headers.get("etag")], [sourceBefore.body, sourceBefore.headers.get("etag")],
        "the check leaves the source as the other client left it");
      if (committed) assert.deepEqual((await read(draftPath)).body, draftBefore, "the check leaves the changed draft alone");
      else await read(draftPath, 404);
      assert.equal(await versionsOf(user, templateId), committed ? 2 : 1, "nothing creates a second successor");
      assert.deepEqual(sent, [draftId], "the check does not send the version again");
    } finally { page.off("request", count); }
    pass(outcome, `Designer Create new draft: a check that finds ${outcome === "changed-draft" ? "the committed draft changed by another client" : "the uncommitted source published by another client"} keeps the edit and the save guard, adopts nothing and sends no version`);
  }
}

function publicationPath(id) {
  const parts = String(id).split('/');
  return '/' + parts.at(-2) + '/' + encodeURIComponent(parts.at(-1)) + '/publication';
}
