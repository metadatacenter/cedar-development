import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

// Record only the exact Playwright request a journey answers itself. The same URL and
// status from the real server, even on the same page, must still fail the journey.
const simulatedOutages = new WeakSet();

export function fulfillJourneyOutage(route, message) {
  simulatedOutages.add(route.request());
  return route.fulfill({ status: 503, json: { message } });
}

const address = value => { try { const url = new URL(value); return url.origin + url.pathname; } catch { return value; } };

/**
 * Whether an uncaught error was raised in Keycloak's session-check frame and not in a CEDAR page.
 *
 * keycloak-js embeds Keycloak's login-status-iframe.html, whose own script fetches a Keycloak
 * endpoint each time the adapter asks about the session. A page that navigates or closes meanwhile
 * cuts that fetch off, and Firefox reports the frame's unhandled rejection on the page as
 * "NetworkError when attempting to fetch resource.". The stack names the frame's document.
 */
export const identityProviderFrameError = error =>
  /\/protocol\/openid-connect\/login-status-iframe\.html/.test(String(error?.stack ?? ""));

/**
 * Whether a request reads the user directory instead of searching it. A deployment has thousands of
 * users, so a page finds a person with `GET /users?q=` and never lists them all.
 */
export function readsUserDirectory(request) {
  const url = new URL(request.url());
  return request.method() === "GET" && /^\/users\/?$/.test(url.pathname) && !url.searchParams.get("q")?.trim();
}

/**
 * Collects a page's uncaught errors into `errors`, and notes each one. An error raised in
 * Keycloak's session-check frame is noted and left out, since no CEDAR code runs there. A read of
 * the whole user directory is an error too.
 */
export function collectPageErrors(page, errors, note = () => {}) {
  page.on("request", request => {
    if (!readsUserDirectory(request)) return;
    const message = `The page read the user directory without a search: ${request.url()}`;
    errors.push(message);
    note({ type: "user-directory-read", message });
  });
  page.on("pageerror", error => {
    const provider = identityProviderFrameError(error);
    if (!provider) errors.push(error.message);
    note({ type: provider ? "identity-provider-frame-error" : "pageerror", message: error.message });
  });
}

/** The requests an application starts by itself, as opposed to the documents and assets a navigation loads. */
const BACKGROUND = new Set(["fetch", "xhr"]);

/**
 * Makes a page's `goto` and `reload` wait until the page has had no fetch or XHR request in flight
 * for `quiet` milliseconds.
 *
 * A navigation cancels the requests a page has in flight. WebKit reports a cancelled cross-origin
 * fetch as "Fetch API cannot load … due to access control checks", and the Zone.js copy bundled in
 * the embedded editors raises it as an uncaught error, although the code that made the request
 * handles the failure. A journey that reloads as soon as a marker such as "Saved" appears can reach
 * the page while the page's work is still running. The quiet period also covers a request that
 * starts after a pause. While a Version tab is open, the Designer looks up a child's versions 400 ms
 * after the last edit, which can be after the save that followed the edit. After `limit`
 * milliseconds the navigation goes ahead and the wait is noted, since a journey may keep a request
 * open on purpose.
 */
export function settleBeforeNavigation(page, note = () => {}, { quiet = 500, limit = 10000 } = {}) {
  const pending = new Set();
  let changed = Date.now();
  page.on("request", request => { if (BACKGROUND.has(request.resourceType())) { pending.add(request); changed = Date.now(); } });
  const end = request => { if (pending.delete(request)) changed = Date.now(); };
  page.on("requestfinished", end);
  page.on("requestfailed", end);
  const settled = async () => {
    if (page.url() === "about:blank") return;
    const deadline = Date.now() + limit;
    while (pending.size || Date.now() - changed < quiet) {
      if (Date.now() >= deadline) {
        const requests = [...pending].map(request => request.method() + " " + address(request.url()));
        note({ type: "navigation-unsettled", requests });
        console.warn(`Navigating after ${limit} ms although the page is still making requests` +
          (requests.length ? ": " + requests.join(", ") : ""));
        return;
      }
      await new Promise(resolve => setTimeout(resolve, 25));
    }
  };
  for (const method of ["goto", "reload"]) {
    const navigate = page[method].bind(page);
    page[method] = async (...args) => { await settled(); return navigate(...args); };
  }
}

/** One journey owns every context it opens. Closing them removes routes, storage, listeners and pages together. */
export function journeyBrowser(browser, { directory, capture = async () => {} } = {}) {
  const original = browser.newContext;
  const webkit = browser.browserType().name() === "webkit";
  const contexts = [], errors = [], teardownErrors = [], events = [], files = [];
  const captured = new Set();
  const note = event => { events.push({ at: new Date().toISOString(), ...event }); if (events.length > 250) events.shift(); };
  const teardownFailure = (entry, type, error) => {
    const message = `context-${entry.index} ${type}: ${error.message ?? error}`;
    teardownErrors.push(message);
    note({ type, context: entry.index, message });
  };
  const snapshot = async ({ context, index }) => {
    for (const [pageIndex, page] of context.pages().entries()) {
      if (captured.has(page)) continue;
      captured.add(page);
      const prefix = join(directory, `context-${index}-page-${pageIndex + 1}`);
      try { await page.screenshot({ path: prefix + ".png", timeout: 3000 }); files.push(prefix + ".png"); } catch {}
      try { writeFileSync(prefix + ".txt", await page.locator("body").innerText({ timeout: 1000 })); files.push(prefix + ".txt"); } catch {}
      // The editors use shadow roots: body.innerText omits their controls and typed values.
      try { writeFileSync(prefix + ".aria.yml", await page.locator("body").ariaSnapshot({ timeout: 1000 })); files.push(prefix + ".aria.yml"); } catch {}
    }
  };
  mkdirSync(directory, { recursive: true });
  browser.newContext = async function(options) {
    const context = await original.call(browser, options);
    const index = contexts.length + 1;
    const entry = { context, index, traceStarted: false, traced: false, closed: false };
    contexts.push(entry);
    context.setDefaultTimeout(25000);
    const stop = async () => {
      if (!entry.traceStarted || entry.traced) return;
      entry.traced = true;
      const path = join(directory, `context-${index}.zip`);
      try { await context.tracing.stop({ path }); files.push(path); }
      catch (error) { teardownFailure(entry, "trace-error", error); await snapshot(entry); }
    };
    entry.stop = stop;
    const close = context.close.bind(context);
    context.close = async (...args) => {
      await stop();
      try { await close(...args); entry.closed = true; }
      catch (error) {
        teardownFailure(entry, "close-error", error);
        await snapshot(entry);
        throw error;
      }
    };
    context.on("close", () => { entry.closed = true; });
    context.on("page", page => {
      collectPageErrors(page, errors, note);
      // Chromium and Firefox cancel a fetch without an uncaught error, so only WebKit needs the wait.
      if (webkit) settleBeforeNavigation(page, note);
      page.on("requestfailed", request => note({ type: "requestfailed", method: request.method(), url: address(request.url()), error: request.failure()?.errorText }));
      page.on("response", response => {
        const status = response.status();
        if (status < 400) return;
        const url = address(response.url());
        const simulated = status === 503 && simulatedOutages.has(response.request());
        note({ type: "http", status, url, ...(simulated ? { simulated } : {}) });
        if (simulated) return;
        // Dashboard refreshes can overlap another lane removing its own fixtures. Losing access
        // or finding a deleted resource is expected. A server error must fail the journey even
        // when the page handles the failed read and renders everything else.
        if (status >= 500 && response.request().method() === "GET" &&
            /\/(?:templates|template-fields|template-elements|template-instances|value-constraints)\/[^/]+\/report$/.test(url))
          errors.push(`GET artifact report returned ${status}`);
      });
    });
    // Install cleanup before initialization: capture/tracing can fail after the context exists.
    await capture(context);
    await context.tracing.start({ screenshots: true, snapshots: true, sources: true });
    entry.traceStarted = true;
    return context;
  };
  return {
    errors,
    async finish({ failure = null, scenarios = [], cleanupErrors = [] } = {}) {
      const initialFailure = failure;
      try {
        if (failure || errors.length || teardownErrors.length)
          for (const entry of contexts) await snapshot(entry);
        for (const entry of contexts) {
          await entry.stop();
          // close() records its failure and captures the still-open page. Continue with other contexts.
          if (!entry.closed) await entry.context.close().catch(() => {});
        }
        const browserFailure = teardownErrors.length ? "Browser teardown failed: " + teardownErrors.join("; ") :
          errors.length ? "Uncaught browser errors: " + errors.join("; ") : null;
        failure ??= browserFailure;
        if (failure) {
          const path = join(directory, "failure.json");
          writeFileSync(path, JSON.stringify({ failure, scenarios, cleanupErrors, teardownErrors, browserErrors: errors, events, files }, null, 2) + "\n");
          const evidence = { directory, files: [...files, path] };
          // Throw so an otherwise-passing caller cannot silently ignore failed cleanup. Keep the
          // original assertion in failure.json, even if a journey caught an earlier close rejection.
          if (teardownErrors.length || (!initialFailure && browserFailure))
            throw Object.assign(new Error(browserFailure), { evidence, teardownErrors: [...teardownErrors] });
          return evidence;
        }
        rmSync(directory, { recursive: true, force: true });
        return null;
      } finally { browser.newContext = original; }
    },
  };
}
