import assert from "node:assert/strict";
import { journey, optInRefusal } from "./journey-registry.mjs";

export const ENGINES = Object.freeze(["chromium", "firefox", "webkit"]);
// These exercise browser storage, authentication, tabs, focus and native keyboard behavior. The
// type filter is among them because pressing a checkbox in its popover moves focus out of the
// popover in Safari. Journeys run on macOS, where WebKit does the same.
// Backend-only permutations remain in the full Chromium inventory.
export const CROSS_BROWSER_JOURNEYS = Object.freeze([
  "metadata-navigation", "designer-navigation", "keyboard-metadata",
  "keyboard-repeated-metadata", "designer-keyboard", "workspace-keyboard-folders",
  "workspace-keyboard-selection", "workspace-type-filter", "workspace-more-filters",
  "workspace-resource-filters", "workspace-answer-filters",
  "metadata-return-context", "reusable-changed-draft",
]);

export function execution(name, defaultEngine = "chromium") {
  const [key, engine = defaultEngine, extra] = name.split("@");
  assert.ok(!extra && ENGINES.includes(engine), `Unknown browser in ${name}: ${engine}`);
  const entry = journey(key);
  // A disabled opt-in journey asked for by key is refused, never skipped.
  assert.ok(entry, optInRefusal(key) ?? `Unknown journey: ${key}`);
  return { entry, engine, name: engine === "chromium" ? key : `${key}@${engine}` };
}

export function expandedJourneys(journeys) {
  return journeys.flatMap(entry => [
    { ...entry, name: entry.key, browser: "chromium" },
    ...(CROSS_BROWSER_JOURNEYS.includes(entry.key) ? ENGINES.slice(1).map(browser =>
      ({ ...entry, name: `${entry.key}@${browser}`, browser })) : []),
  ]);
}
