import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { categoryRequest, walkCategoryPages, withCategoryTree } from "./category-tree.mjs";

function fixture(t) {
  const directory = mkdtempSync(join(tmpdir(), "cedar-category-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  return { path: join(directory, "category-tree.lock"), retryMs: 5, timeoutMs: 5000 };
}

function page(total, limit, offset) {
  const length = Math.max(0, Math.min(total - offset, limit));
  const categories = Array.from({ length }, (_, i) => ({ "@id": "c" + (offset + i) }));
  return { status: 200, body: { totalCount: total, categories } };
}

test("the count, all pages and the empty last page exclude category writes across processes", async t => {
  const options = fixture(t);
  let writer;
  const events = [];
  const result = await walkCategoryPages(async (limit, offset) => {
    assert.ok(existsSync(options.path));
    if (!writer) {
      const child = spawnSync(process.execPath, ["--input-type=module", "-e", `
        import assert from "node:assert/strict";
        import { categoryRequest, withCategoryTree } from ${JSON.stringify(new URL("./category-tree.mjs", import.meta.url).href)};
        const options = ${JSON.stringify({ ...options, timeoutMs: 0 })};
        const write = () => assert.fail("write overlapped pagination");
        for (const [method, path] of [["POST", "/categories?test=1"], ["PUT", "/categories/c1"], ["DELETE", "/categories/c2"]])
          await assert.rejects(categoryRequest(method, path, write, options), /Category tree wait timed out.*PID/);
        await assert.rejects(withCategoryTree("gesture", write, options), /Category tree wait timed out/);
      `], { encoding: "utf8" });
      assert.equal(child.status, 0, child.stderr);
      writer = categoryRequest("DELETE", "/categories/c3", () => events.push("cleanup"), options);
      const immediate = { ...options, timeoutMs: 0 };
      for (const [method, route] of [["GET", "/categories"], ["PUT", "/categories/c1/permissions"], ["POST", "/templates"]])
        assert.equal(await categoryRequest(method, route, () => 42, immediate), 42);
    }
    events.push(offset);
    return page(5, limit, offset);
  }, options);
  await writer;
  assert.equal(result.failure, undefined);
  assert.deepEqual([...result.seen], ["c0", "c1", "c2", "c3", "c4"]);
  assert.deepEqual(events, [0, 0, 2, 4, 6, "cleanup"]);
  assert.ok(!existsSync(options.path));
});

test("a populated stack checks every category with bounded page sizes", async t => {
  let requests = 0;
  const result = await walkCategoryPages((limit, offset) => {
    requests++;
    assert.ok(limit <= 100);
    return page(3209, limit, offset);
  }, fixture(t));
  assert.equal(result.failure, undefined);
  assert.equal(result.seen.size, 3209);
  assert.equal(requests, 35);
});

test("unstable totals, overlapping rows, missing rows and HTTP errors still fail the walk", async t => {
  const options = fixture(t);
  for (const [response, message] of [
    [page(6, 2, 2), /reported 6 vs 5/],
    [page(5, 2, 1), /repeated category/],
    [page(5, 1, 2), /1 rows, expected 2/],
    [{ status: 503 }, /returned 503/],
  ]) {
    const result = await walkCategoryPages((limit, offset) => offset === 2 ? response : page(5, limit, offset), options);
    assert.match(result.failure, message);
    assert.ok(!existsSync(options.path));
  }
  await assert.rejects(walkCategoryPages(async () => { throw new Error("disconnected"); }, options), /disconnected/);
  assert.ok(!existsSync(options.path));
});
