import assert from "node:assert/strict";

/** A clock correction can cancel CDK's Date.now()-based drag-start check before a preview exists. */
export async function reorderOutline(page, outline) {
  const rows = outline.locator(":scope > ul > li");
  const handle = rows.first().getByRole("button", { name: "Reorder Alpha", exact: true });
  const preview = page.locator(".cdk-drag-preview");
  const artifact = () => page.locator("cedar-embeddable-designer").evaluate(el => JSON.stringify(el.currentArtifact));
  const before = await artifact();
  const clock = await page.evaluateHandle(() => {
    const state = { previous: Date.now(), backwards: false };
    const sample = () => {
      const now = Date.now();
      if (now < state.previous) state.backwards = true;
      state.previous = now;
    };
    for (const name of ["mousedown", "mousemove"]) document.addEventListener(name, sample, true);
    return { state, close: () => {
      for (const name of ["mousedown", "mousemove"]) document.removeEventListener(name, sample, true);
    } };
  });
  try {
    for (let attempt = 0; attempt < 2; attempt++) {
      await handle.hover(); // Wait for a visible, stable, unobstructed handle before measuring it.
      const from = await handle.boundingBox();
      const to = await rows.last().boundingBox();
      assert.ok(from && to, "Reorder source and destination must be visible");
      await clock.evaluate(({ state }) => { state.previous = Date.now(); state.backwards = false; });
      await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
      await page.mouse.down();
      let cancelledByClock = false;
      try {
        await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2 + 10, { steps: 3 });
        await page.mouse.move(from.x + from.width / 2, to.y + to.height - 2, { steps: 12 });
        cancelledByClock = await clock.evaluate(({ state }) => state.backwards) && !await preview.isVisible();
        if (!cancelledByClock) await preview.waitFor(); // Ordinary failures remain failures, without retries.
      } finally {
        await page.mouse.up();
      }
      if (!cancelledByClock) return;
      assert.equal(await artifact(), before, "A clock-cancelled drag must not change the artifact before retrying");
      assert.equal(attempt, 0, "Browser clock moved backwards during both reorder attempts");
      console.log("Designer reorder: browser clock moved backwards before a preview; retrying unchanged artifact once");
    }
  } finally {
    await clock.evaluate(monitor => monitor.close());
    await clock.dispose();
  }
}
