// macOS 27 refuses Firefox its Application Support folder unless the app that started the run has
// been granted access, and Firefox then exits with "Could not find profile folder". On macOS it gets
// a home folder of its own; the profile Playwright gives it is unchanged. Firefox marks the Downloads
// and Library folders it creates there undeletable, so the home is a fixed folder beside Playwright's
// browser cache, never one a build's temporary directory would remove. Every launch in this harness
// that can start Firefox takes its options from here.
import { mkdirSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const firefoxHome = join(homedir(), "Library", "Caches", "playwright-firefox-home");
if (process.platform === "darwin") mkdirSync(firefoxHome, { recursive: true });

export const firefoxLaunch = process.platform === "darwin"
  ? { env: { ...process.env, CFFIXED_USER_HOME: firefoxHome } }
  : {};

/** The launch options for one engine: Firefox's home folder added on macOS, the rest unchanged. */
export function launchOptions(engine, options = {}) {
  return engine === "firefox" ? { ...options, ...firefoxLaunch } : options;
}
