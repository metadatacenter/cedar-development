import { dirname, join } from "node:path";
import { holderOf, lockPath, release, waitForLock } from "./split-lock.mjs";

const treeLock = join(dirname(lockPath(import.meta.dirname)), "category-tree.lock");

// The category listing spans every user and folder. Hold a stable tree from the
// first count through the last page, and only for the requests that can move rows.
export async function withCategoryTree(activity, action, { path = treeLock, ...options } = {}) {
  const holder = { ...holderOf(), activity };
  await waitForLock(path, holder, "Category tree", options);
  try {
    return await action();
  } finally {
    release(path, holder);
  }
}

export function categoryRequest(method, path, send, options) {
  if (!path.startsWith("/categories")) return send();
  const route = path.split("?", 1)[0];
  const writes = (method === "POST" && route === "/categories") ||
    (["PUT", "PATCH", "DELETE"].includes(method) && /^\/categories\/[^/]+$/.test(route));
  return writes ? withCategoryTree(`${method} category`, send, options) : send();
}

export function walkCategoryPages(get, options) {
  return withCategoryTree("page through categories", async () => {
    const first = await get(2, 0);
    const total = first.body?.totalCount;
    const seen = new Set();
    if (first.status !== 200 || !Number.isSafeInteger(total) || total < 0)
      return { seen, failure: `initial page returned ${first.status}, total ${total}` };

    // Keep at least three nonempty pages for the five fixtures. On a populated
    // stack avoid blocking writers for thousands of two-row requests.
    const limit = Math.min(100, Math.max(2, Math.ceil(total / 3)));
    for (let offset = 0; offset < total + limit; offset += limit) {
      const page = await get(limit, offset);
      if (page.status !== 200) return { seen, failure: `offset ${offset} returned ${page.status}` };
      if (page.body?.totalCount !== total)
        return { seen, failure: `offset ${offset} reported ${page.body?.totalCount} vs ${total}` };
      const rows = page.body.categories;
      const expected = Math.max(0, Math.min(total - offset, limit));
      if (!Array.isArray(rows) || rows.length !== expected)
        return { seen, failure: `offset ${offset} returned ${rows?.length} rows, expected ${expected}` };
      for (const row of rows) {
        const id = row?.["@id"];
        if (!id || seen.has(id)) return { seen, failure: `missing or repeated category at offset ${offset}: ${id}` };
        seen.add(id);
      }
    }
    return { seen };
  }, options);
}
