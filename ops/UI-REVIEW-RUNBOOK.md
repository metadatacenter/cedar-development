# CEDAR UI Review Runbook

Use this guide to audit a feature through ordinary tasks in a real browser. Start with
the person's goal. Capture the moment they have to make a decision, what actually happens
and whether they can finish the task.

> Audit [feature]. My goal is [what I want to accomplish]. Follow the UI review runbook.
> Change no code yet.

A feature name is enough. If no goal is supplied, infer three common tasks. For a fresh
attempt, read only through the next section before exploring. Save the worked examples,
previous findings and implementation details for the second pass.

## First attempt

Use the local test stack and disposable data. Follow the workspace environment instructions.
Identify the running build, role, starting inventory, settings and cleanup plan. Keep private
evidence and scratch scripts in a new directory under `$CEDAR_HOME/.cedar/reports/`.
Leave product code, tracked tests and visual baselines untouched during the audit.

Start at the ordinary entry point. Find the way using visible controls, labels and help.
Avoid shortcuts such as internal selectors, direct routes and API hints. Disclose any prior
knowledge of the workflow.

1. **Choose.** What do you expect to happen? Which visible clue led you to this action?
2. **Act.** Capture the first wrong turn, guess, backtrack or loss of context. Preserve
   the original attempt even when the next one succeeds.
3. **Continue immediately.** Try the most likely next action while feedback is still
   visible. Inspect the screen before automation scrolls, retries or waits for a notice
   to disappear. Record any intervention needed to continue.
4. **Return.** Leave and reopen the result. Using the interface alone, show what changed,
   who was affected and how you know it persisted. Record any question the screen leaves
   unanswered.

Keep friction on successful paths. Describe what you observed and distinguish any inference
about how a person might react. Once the first attempt is recorded, continue below.

## Map the feature

Read the code, API, tests, roadmap and earlier audits. Map every entry point, role and
permitted action. Check intentional removals and planned work before reporting new findings.
Compare the [journey inventory](e2e/journey-scenarios.json) with what the tests actually do.
A journey can set up through the API the very action you want to evaluate in the browser.

Reuse existing sign-in, preference restoration, fixture, capture and cleanup helpers where
appropriate. Inspect earlier scripts before adapting them. Record the steps, data, timing,
coverage and assertions together so the entire exploration can be replayed on another build.

## Explore in the browser

**Spend at least half the browser actions on ordinary single-user work.** Open, browse,
search, create, edit, rename, delete, cancel, correct a mistake, leave and return. Vary the
order. Combine tasks. Follow surprises far enough to see whether recovery is possible without
help. Then vary conditions across the applicable entry points.

| Condition | What to try |
| --- | --- |
| Work in progress | Change selection, navigate away, refresh, export or download, or press Back with unsaved edits (and verify Back takes a single press right after sign-in). Confirm exports or downloads either reflect current edits or warn before using saved server data; cancel leaving, verify both server data and the triggering control (select, checkbox, input, dirty flag, focus) rolled back, try choosing the same option again, then finish the edit. |
| Cross-surface and mode transitions | Combine two surfaces on the same item in one session (rename then edit Details; edit then Preview/Try out then return; switch tabs and come back; toggle read-only/edit; navigate via header menus while dirty). Verify state survives or resets cleanly without stale ETags, lost queries or full-page reloads. |
| Search and data | Add, rename and remove matches under an active filter. Try zero, one and hundreds of results, deep nesting, long, similar, duplicate and accented names. |
| Empty and degenerate data | Exercise empty trees, blank descriptions, whitespace-only edits, missing optional fields (such as a user record with only `schema:name`) and null or empty arrays. Verify empty states remain actionable, whitespace-only edits do not create phantom dirty state or save blank values, and missing fields degrade without broken labels or crashes. |
| Multi-item and duplicate bindings | Exercise two or more instances of the same field, section or row in one view (for example multi-value controlled fields, repeated elements or adjacent member rows). Verify each control writes only to its own item, keeps unique ARIA IDs, isolates its draft and error state and moves focus predictably when an item is removed. |
| Refusals | Submit invalid input, reuse a name or delete something in use. Correct the problem without losing work. Check that errors triggered inside an open dialog or popover render inside that top-layer surface rather than behind it. |
| Access | Exercise every role, loss of a role while the page is open and two people editing the same item. Check the result as the other person, and confirm ordinary non-admin browsing triggers no unexpected `4xx` responses. |
| Timing and failure | Double-click, act as soon as a control appears, switch tabs or modes rapidly (verifying embedded sub-component state survives), type or filter faster than responses return so stale responses abort or are discarded, delay a response, simulate server errors, disconnect and expire a session (including signing back in from another tab and returning to the dirty tab without a redirect wiping unsaved edits). For web components, verify same-turn initialization when properties and events bind immediately. Isolate faults to the test setup. |
| Input and layout | Use only the keyboard and follow focus, especially whenever an action removes, closes, resizes or disables the triggering control (Save, Delete, Remove row, Add at max, Close dialog, Retry). Run at least one full task pass in the longest offered language (`hu-HU`) at `320px` and `375×667`, plus laptop, large window and 400% zoom (`320×256`, `360×180`). Record actual combinations and gaps. |
| Embedded component hosts | Where a page hosts a CEDAR web component (CED, CEE, CEF, CEVCD), verify host-owned fields stay in sync with exports and previews, host shortcuts (`Cmd/Ctrl+S`, `Escape`) respect open dialogs inside Shadow DOM, and host toasts or scroll checks pierce Shadow DOM. |

## Inspect each step

Take and inspect a screenshot. Check whether the result is visible without scrolling, a message
tells the person what to do next, the next control is usable and focus is sensible (piercing
Shadow DOM so `document.activeElement` never drops to `document.body`, an off-screen node or a
destructive button after a control disappears, closes, resizes or becomes disabled). Check
`scrollWidth <= clientWidth` at `320px` and `375px` in both English and `hu-HU` on the viewport,
every open `<dialog>` and popovers, check toast and tooltip non-overlap (piercing Shadow DOM) up
to 400% zoom (`320×256` and `360×180`), and look for overlap, clipping, misalignment, confusing
order, console errors and unexpected `4xx`/`5xx` network responses on happy paths. Compare the
interface with a fresh server read. Verify that canceling or being refused left both the server
data and the triggering UI control unchanged.

**Review a sequence around a decision.** Put the task above the images. Show the starting
state, immediate response and next attempted action. Include the reopened result when persistence
matters. Retain an interaction trace for timing problems.

For example, a message saying “Permissions saved” can be accurate and still cover **Done**.
A later screenshot can look perfect. Check whether the person can finish while the message
is on screen. An eventual successful click can hide the wait.

### Use the existing capture catalog

After the first attempt, use the catalog to compare related screens, languages, layouts and
builds. Start with a specific question such as “Which group now has access, and what on the
screen proves it?” Inspect the relevant images in order. Capture any missing transition in
the live browser. Keep exploratory evidence separate from immutable review packets.

- Inspect the current catalog for the application with, for example,
  `cedarcli test ui-review --app workspace --plan`.
- Follow [Independent UI Review](FRONTEND-RUNBOOK.md#independent-ui-review) for capture
  profiles, source identity, fresh review, sealing, calibration and the review board.
  Keep the implementation narrative and proposed answers away from the independent reviewer.
- Report automated checks, independent review and observed task outcomes separately.
  A successful capture establishes which states were collected.

## Confirm, clean up and report

1. **Confirm each suspected defect** with a separate minimal reproduction at a human pace.
   Isolate injected failures and rule out script artifacts. Check the same expectation on
   sibling surfaces. Group related failures when one decision would resolve them.
2. **Restore the starting state**, even after failure. Release simulated faults, remove only
   this run's fixtures and restore settings. Verify owned IDs and compare counts with the
   starting inventory. Explain unrelated drift. Report residual changes promptly.
3. **Show the relevant screens inline** in the order encountered. Include the first point
   of confusion. Keep the full sequence, replay instructions and cleanup evidence locally.
4. **Give one numbered list, worst first.** For each finding give the user impact, shortest
   reproduction, screen reference, expected and observed outcome, evidence and proposed fix.
   Distinguish confirmed defects from usability concerns. Describe the visible before and
   after for every proposed design change. Separately list anything left alone, unconfirmed
   or untested.
5. **Stop for approval.** Ask once which fixes and visible changes to make.

## After approval

An example follow-up request is

> Fix 1, 3 and 5. Approve the visible change in 3. Verify, commit, push and wait for CI.

- Fix only approved items. Preserve the existing design elsewhere. Add a regression for
  each fix at the lowest layer that can catch it. Demonstrate failure before and success
  after where feasible.
- Follow the [testing runbook](TESTING-RUNBOOK.md) and the
  [frontend reactor procedure](FRONTEND-RUNBOOK.md#the-reactor). Replay the **entire
  exploration** on the verified new build, including ordinary, unchanged and recovery states.
  Explain every difference. Resolve unintended changes and recheck.
- Run the full applicable suites in every supported browser, including automated assertions for
  horizontal overflow (`scrollWidth <= clientWidth` at `320px`/`375px` in English and `hu-HU`),
  toast and tooltip non-overlap through 400% zoom, focus placement after remove/disable/close/resize
  and zero unintended `4xx`/`5xx` responses. Run design-token adoption (`check_adoption.py --strict`),
  formatting (`prettier --check`) and production build checks (with zero bundle or stylesheet
  budget warnings) where configured. Compare visual baselines and
  inspect the new screens. Retain the first failure, repeat each failing test once and
  establish the cause before calling it intermittent. A passing retry alone is insufficient.
  Complete applicable capture and independent review procedures.
- Separately propose the smallest journey extensions that would have caught issues earlier.
  Include the setup, actions, decisive assertion and missed coverage. Say when a focused
  regression already covers the risk.
- Repeat cleanup. Show the new screens, test evidence, gaps and anything else left alone.
  When explicitly requested, commit and push only approved files, wait for CI and report
  the checked revisions and results.

## Worked CEDAR journeys

Use the bold goals for a first attempt. Save the setup and assertions for the second pass.
These are candidate extensions. Check current coverage before implementing them.

### Who did I actually give access to?

**Let the members of one small lab edit this template. Make sure the rest of the
organization still cannot see it.**

Create a temporary group with a name similar to a broader group. Add one colleague.
Keep a second person outside both groups, with no other access. Grant Editor through the
phone UI. While the acknowledgement is visible, check the target under **Done** and try
to finish immediately. Have the member edit, save and reopen. Have the outsider try a
fresh read. Verify the stored group ID and the absence of a broader grant.

The [group access journey](e2e/group-access-journey.mjs) creates a group through the UI
and installs its grant by API. The [template sharing journey](e2e/template-sharing-journey.mjs)
exercises a direct grant. Connect the actual group choice in Permissions to effective access
for both people. The [Permissions browser tests](https://github.com/metadatacenter/cedar-workspace/blob/develop/browser/tests/permissions.spec.mjs)
already check notification overlap across viewport sizes.

### Did I lose my work?

**Find a category far down the tree, rename it and show a colleague exactly where to find it.**

Find it by an unaccented spelling. Start renaming it to something that no longer matches
the filter. Try to navigate away, cancel leaving and finish the edit. Give the link to
another authorized person. Verify in separate sessions that the same category ID opens,
the new name persisted once and the parent stayed the same.

The [page tests](https://github.com/metadatacenter/cedar-workspace/blob/develop/browser/tests/category-page.spec.mjs)
cover search, navigation and edit protection. The [category journey](e2e/category-journey.mjs)
exercises management and classification. Check the transition from a filtered edit to a
fresh session on the real stack.

### What will I lose if I leave?

**You are leaving one study but staying in another. Leave the first group and keep working
on the second study.**

Use two temporary groups. Give the first group access to one template and give both
groups Editor on another. Ensure the member has no other grants. Begin leaving the first
group, cancel and verify that access remains unchanged. Then confirm departure. Reopen
both templates in a fresh session. Verify the first is inaccessible and the second remains
editable through the other group.

The [Groups page tests](https://github.com/metadatacenter/cedar-workspace/blob/develop/browser/tests/groups-page.spec.mjs)
check self-service departure. The [group access journey](e2e/group-access-journey.mjs)
deliberately removes membership with no fallback grant. This variation protects access
that should survive.
