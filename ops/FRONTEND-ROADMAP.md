# CEDAR Frontend — Roadmap

Open work for the Workspace, the Template Designer, OpenView, Monitoring, Bridging, the
embeddable editor (CEE/CEF), the embeddable designer (CED), and their TypeScript model library.
This roadmap also owns browser workflows whose completion spans a frontend and its supporting
service. The legacy Template Editor will be retired, so no item here plans work on it.

See [FRONTEND-RUNBOOK.md](FRONTEND-RUNBOOK.md) for operating procedures and
[BACKEND-ROADMAP.md](BACKEND-ROADMAP.md) for backend work outside browser workflows.
Term-picker and terminology-versioning work remains in
[TERMINOLOGY-ROADMAP.md](TERMINOLOGY-ROADMAP.md).

Item numbers are contiguous across the document and change as work leaves it.
Refer to the concrete change by name in commits.

## Features

<a id="workspace-advanced-search"></a>

### 1. Add Advanced Search UI to Workspace

Workspace's top search bar currently exposes only a free-text input, three listing filters
(`Type`, `Last modified`, `Version`), and a one-click link (`answerSearch()`) that turns a plain
search into `[pv]"..."`. The `/search` API already supports `[pv]` / `[pv]=` answer, bare code,
CURIE, IRI and synonym matching across listed and locally expanded (≤ 1,000-term) constraints,
cardinality filters (`value_count`, `min_values`, `max_values`), value-constraint `datatype`,
`publication_status`, `category_id`, `sharing`, `field:value` queries, and template-scoped Boolean
answers — and returns `valueCount` and up to three `matchedValues` snippets per hit — none of
which are surfaced interactively in Workspace.

- **Search-bar trigger and popover.** Keep the top search bar uncluttered at rest by adding a
  single sliders button (`tuning` icon) inside the right end of the search pill (`app-header.html`).
  Clicking it opens an anchored popover matching the existing `Type` and `Last modified` popover
  styling (`Reset` / `Cancel` / `Search` footer), organized into three task-focused tabs:
  - **By Answer (`[pv]`):** multi-chip input for answer labels, bare codes (`C80134`), CURIEs
    (`HP:0000006`) or IRIs; `All (AND)` / `Any (OR)` and `Exact ([pv]=)` toggles; optional exclude
    answer; **Number of answers** (`Any`, `Exact` → `value_count`, or `Range` →
    `min_values`/`max_values`); scope toggle (`Value constraints only` vs `Include bound fields`);
    and optional `datatype`, `category_id` and title filter.
  - **General & Scope:** words, exact phrase, `publication_status` (`All` / `Published` / `Draft`),
    `sharing` scope, and resource types.
  - **By Field / Instance:** field name and optional value or IRI (`field:value`, `field:`,
    `:value`), with optional template-scoped typed Boolean answer filtering.
- **Two-way query sync and contextual chips.** Show a live `Query:` preview and a link to the
  search syntax documentation (`finding-resources.md`) in the popover footer, write the compiled
  query into the search bar on submit, and parse existing queries back into the form when reopened.
  Render active advanced parameters (`Answers: 2 ×`, `Category: FHIR ×`, `Datatype: iri ×`,
  `Status: published ×`) as removable filter chips in the existing filter bar only while set.
- **Result metadata and `answerSearch()` ergonomics.** Display each hit's `valueCount` (for
  example `4 values`) and up to three `matchedValues` snippets on list rows and grid cards so
  authors can distinguish value sets without opening them. Update `answerSearch()` to emit `[pv]=`
  for pasted `https?://` IRIs and CURIEs and preserve compatible `resource_types=value-constraint`
  scoping.
- **Product choices to agree before building.**
  - Default tab when opening the popover (context-sensitive to `[pv]` or `Type: Value constraint`,
    or always **General & Scope**).
  - Whether **Category** lives inside the popover (with an active chip when set) or becomes a
    permanent fourth pill beside `Type`, `Last modified` and `Version`.
  - Whether embeddable designer pickers (CED's *Use published value constraint…* and *Import fields
    and elements*, and CEVCD's *Reference value constraint…*) reuse a compact answer-chip and
    cardinality subset of this UI or update their name-only placeholders and syntax hints. Their
    inputs advertise lookup by name alone (`Search value constraints by name`, `Enter a name to find
    reusable fields.`, `Value constraint name`) and mention neither `[pv]` nor a cardinality filter.
    Either way the pickers stay visually consistent with the rest of each designer.
  - Whether revisions of one value constraint, or near-duplicate caDSR and FHIR families sharing
    one answer set, group into a single result row, and whether an ordinary search without `[pv]`
    should ever match answers. Both change what `/search` returns, so the backend carries out
    whichever is decided.

Verify end-to-end browser journeys and accessibility (keyboard operation, focus return, narrow and
mobile reflow, and WCAG labels/contrast) for multi-answer `[pv]=` queries, exact `value_count`,
CURIE/IRI lookup, category + datatype filters, removable chips, and rendered `valueCount` /
`matchedValues` rows, in Workspace and in the CED and CEVCD pickers. Record the grouping decision
in the backend runbook's [Answer Search](./BACKEND-RUNBOOK.md#answer-search) section.

<a id="artifact-category-controls"></a>

### 2. Manage Categories and Artifact Assignments in Workspace

#### Attach and remove categories on artifacts

Details lists an artifact's categories, and only a REST client can change them. Let someone who can
edit an artifact attach and remove its categories in Workspace.

- **Interaction.** Agree where the controls sit, and how a person finds a category in the tree,
  before building them. Someone who cannot edit the artifact, or has no role on any category, sees
  Details without them.
- **Categories offered.** `GET /categories/tree` states the reader's capabilities on each category.
  Offer to attach a category only with `attachCategory`, and to remove one only with
  `detachCategory`. Name each category by its path, since two can share a name. An artifact can
  carry a category together with its subcategory, so attaching one must neither replace nor hide
  the other.
- **Saving.** Send each change to `POST /command/attach-categories` or
  `/command/detach-categories`. A change creates no new version and must preserve an unsaved
  description. The reply describes the artifact before the change, so read its report again to
  show the result. After a refusal, show the server's reason, then read the tree and the report
  again before accepting another change.
- **Wording and tests.** The Categories page directs people to the REST API to attach or remove a
  category. Reword it when the controls arrive. Extend the `category-tagging` and `category-kinds`
  journeys to use the controls.

Verify that a Classifier can attach and remove categories on every kind of artifact, a viewer
sees neither control, and a refused change leaves the list matching the server.

<a id="categories"></a>

#### Category hierarchy and assignment history

- **Deleting non-empty categories and branches.** Today a category can be deleted only when it has
  no subcategories and no attached artifacts. Decide whether a whole branch should ever be deletable
  in one step and how an administrator should clear a category blocked by artifacts they cannot read.
- **Moving a category to a different parent.** Neither the Categories page nor the REST API can
  change a category's parent. Managers already hold a `moveCategory` capability that no endpoint
  uses. Add a move that requires it on the category and the right to add subcategories to the new
  parent. Refuse a move beneath the category itself or to a parent that already has a child of the
  same name. Because roles are inherited, a move can change who may tag with every category in the
  branch. The search index stores each artifact's categories with their ancestors, so a move must
  also reindex the artifacts in the branch. Agree how the page offers the move and explains the
  change in roles before adding the control.
- **Recording who added a category to an artifact, and when.** The stored link between a category
  and an artifact carries neither the user nor the time. Store both when a category is added. Decide
  what a new draft records for the categories it takes from the published version, and how links
  made before the change are reported, since their user and time are unknown. Agree whether
  Workspace's Details shows this information.

<a id="pull-version-management"></a>

### 3. Complete Pull-Based Reusable Artifact Version Management

- **Richer compatibility proofs and impact.** Recognize safe schema widenings beyond
  validation-shape equality. Assess the actual invalidated record count when schemas
  differ, including records the author cannot read, without exposing their content.
  Keep universal compatibility, stored-instance impact and semantic changes distinct.
  Extend final-write protection to permit proven safe widenings without weakening its
  concurrency fence. The existing `check-update-template` delta is not a universal proof.
- **Continuing reusable drafts and recovery across tabs.** Make continuing work on a
  saved reusable draft possible without silently turning the embedded copy into a mutable
  link. Define retrieval of confirmed but unattached results after the original tab closes,
  and deliberate cleanup of reusable artifacts whose parent edits were discarded. Once a
  reusable creation is unconfirmed, editing the child refuses every further Save as reusable
  draft, although the message asks the author to retry. A retry should settle the identity
  first sent.
- **Source revisions and descendant identity.** Record which revision of a mutable draft
  was copied, with a retrievable baseline if future comparison requires it. Resolve the
  identity scope of editable inline descendants before changing detachment: retaining
  their identifiers can leave different definitions under the same identifier. Preserve
  published descendant references and parent property IRIs. Do not rewrite stored
  published artifacts or infer provenance for legacy copies.
- **Version families and candidate choice.** Resolve a stable version family across
  releases and deletion so duplicate uses at different versions can be recognized. The
  resource server's version history lists every release to anyone who can read the version
  asked about, so the Version tab names a newer release the author cannot read and offers no
  readable release between the two. List only readable releases, and offer the latest of
  them. Agree what Upgrade does with a release deleted after its assessment. Today it attaches
  the assessed content, and Save stores a link to the deleted artifact. Agree the
  interaction for selecting an older or latest compatible release, and for reviewing
  meaningful changes and local divergence, before adding controls.
- **Existing reuse and retirement of bubbling.** Inventory older embedded drafts with
  shared stored identifiers and missing derivation. Agree an honest unknown-origin state
  and a deliberate association workflow. Add a read-permission-filtered usage endpoint.
  Retire bubbling's REST mutation and preview endpoints once the replacement workflow and its
  existing-data path are usable.
- **Further journey gates.** Add a journey for cross-tab outcome retrieval once retrieval of
  confirmed but unattached results is defined. Once version histories list only readable
  releases, extend `version-source-access` to a readable release between the author's and an
  unreadable newest one, which the tab should then offer. Verify untouched screens separately
  from failure paths and keep exceptional controls absent without their triggering condition.

<a id="doi-minting-recovery"></a>

### 4. Make DOI Minting Recovery-Safe

The backend runbook's [DOI Records](BACKEND-RUNBOOK.md#doi-records) describes the bridge's
recovery behavior, which the work below verifies and completes.

Keep the DataCite wizard out of Workspace resource menus until its user-facing flow has been
reviewed against that recovery behavior. Before reintroducing an entry point, verify the behavior
end to end on a deployed stack, against DataCite's test API with the deployment's credentials.

Establish how historical document/graph DOI disagreements arose; do not assume they prove a
minting timeout. Find the DOIs published at DataCite before the bridge kept records that no artifact
carries, and attach or report each, since nothing reconciles them automatically.

For a missing graph attachment, follow the
[recovery procedure](BACKEND-RUNBOOK.md#recovering-an-existing-doi-attachment).

<a id="cee"></a>

### 5. Whole-Component Runtime Theme Overrides

Define host-facing CSS properties for brand, surface, text, muted and border roles beyond the
compact-control API in `STYLING.md`. Wire them through the M3 adapter to every affected control
and overlay, keeping Material internals private. Specify how related tints respond to a host's
brand override and which semantic status colors must remain invariant. Add browser tests that
set custom role values and check rendered foregrounds, backgrounds and focus states before
documenting the properties as supported.

### 6. Authoring Feedback for Unsupported Markup

Expose CEE's rendering policy to authors in CED's markup input, which is a plain text area with
no preview or sanitization. Configure the input to produce supported markup and warn when CEE's
sanitization would remove content. Verify the authoring-to-CEE round trip for both supported
formatting and rejected markup.

CEE exports only `sanitizeTemplateMarkup()`. The allowlists in its `template-markup-policy.ts`
are private to that module, so authoring tools need new public surface either way. Decide
whether they obtain the policy from a public embedding API built from the sanitizer's own
configuration, or from a supported description kept in sync with editor configuration and
tests. An API built from the configuration cannot drift from the sanitizer, and a description
can.

Either form must carry every rule the sanitizer enforces beyond its tag, attribute and URL
allowlists. It drops `ng-*` and `on*` attributes. It removes from `style` each declaration that
can load an external resource or run script, and each fixed or sticky position, and drops the
attribute when no declaration remains. It admits `data:` images only for raster types, and it adds
`rel="noopener noreferrer"` to a link that opens another browsing context.

<a id="ced"></a>

### 7. Revisit Cross-Reload Work Preservation and Unexpected Validation Failures

**Current state (not in the UI).** Tab-reload draft retention (`sessionStorage` drafts, the
component `captureDraft()` / `restoreDraft()` APIs, and the **Restore changes** / **Discard
changes** and **Restore draft** / **Discard recovery draft** banners) has been removed from
Template, Element, Field, and Value Constraint Designer and from the Workspace Metadata Editor.
The reload-recovery banners and restore/discard prompts proved confusing during ordinary editing
and reloading.

In-session recovery controls remain in place while the page stays open: **Check whether it saved**
/ **Check save status**, **Recheck access**, **Sign in again**, **Reload designer** / **Reload
metadata**, and unsaved-change leave/discard confirmations.

**Direction going forward.**

- **Cross-reload work preservation:** Do not reintroduce tab-reload draft-recovery banners or
  `sessionStorage` restore/discard prompts without a simpler, user-tested design that cannot
  confuse ordinary reloading or leave stale/read-only restored states. If cross-reload work
  preservation is needed later, evaluate clearer product models—such as explicit server-side
  drafts or unobtrusive autosave with unambiguous saved-state semantics—rather than local
  browser-tab recovery envelopes.
- **Unexpected validation failures:** Evaluate a fallback for a document CED considers saveable
  but the server rejects for a structural problem the author cannot repair through Designer
  controls. Treat this as a possible generation or validation defect: CED must produce valid
  artifacts, and server validation must remain strict. An injected server finding tests the
  fallback; it does not establish that ordinary editing produces invalid documents. Keep
  already-invalid imported artifacts a separate case.

  For a confirmed reproducible case, consider offering a user-reviewed diagnostic download or bug
  report that includes the submitted document, server validation response, component/build
  versions and reproduction steps where available, while excluding credentials and letting the
  user review artifact content before sharing it. Explain that the failure needs investigation
  without asking the author to repair internal JSON Schema structures or implying that an
  unsaved draft has been saved as a valid artifact.

Use a real reproducible case to decide whether either facility is needed and how much to build.
Agree its interaction before implementation; this proposal does not authorize a permanent
diagnostic or recovery button, banner or file picker on ordinary editing screens. Any confirmed
defect should lead to a generation or validation fix and a regression test.

## Testing

<a id="modern-frontend-performance-gates"></a>

### 8. Calibrate Browser Performance Gates

**Review date — January 6, 2027, after the daily UTC measurements.** This is the earliest
date for 14 comparable Designer controls on Node 24.24.0. Count distinct successful dates
in the [readiness review](https://github.com/metadatacenter/cedar-development/actions/workflows/frontend-performance-review.yml).

- Review blocking time and layout shift for Designer and its equivalent component page.
  Check the per-CPU results for false warnings and inconclusive comparisons before deciding
  whether to enforce either limit. Keep machine-dependent timings out of local builds.
- Monitor the [frame-based Designer measurement](FRONTEND-RUNBOOK.md#designer-cold-load-timing-investigation)
  for a return of the cold-load split. Review a full window once one CPU and suite combination has
  14 dates. Keep the previous measurements separate and estimate false warnings with paired
  controls before proposing full-stack limits for modern applications.

<a id="accessibility"></a>

### 9. Complete Accessibility Verification

Close the remaining Fails, Partial and Unverified ratings in the
[conformance report](FRONTEND-RUNBOOK.md#accessibility-conformance), against all 55 WCAG 2.2 A/AA
criteria for CED, CEE, the term picker, Workspace, OpenView, Bridging, Monitoring and the Template
Designer host. Keep legacy Template Editor and legacy code outside this work. Verify complete
host/component journeys: a component's Host rating assigns responsibility to its embedding page,
and does not exempt that page. Keep justified N/A ratings distinct from missing evidence.

- Run the [screen-reader protocol](FRONTEND-RUNBOOK.md#ced-screen-reader-protocol) and
  [Monitoring protocol](FRONTEND-RUNBOOK.md#monitoring-screen-reader-protocol) with VoiceOver/Safari
  and NVDA/Firefox, and fix what they find. Cover editing, validation, saving, dialogs, query results
  and failures, row/cell names, trace entry and focus return, and quiet unchanged polling. Verify
  actual speech, order and interruption; DOM semantics and separate green component suites do not
  establish the integrated experience.
- Add an explicit CEE author/host declaration of personal input purpose, with scoped autocomplete
  tokens for covered current-user fields. Preserve the existing default for generic metadata and
  fields about other people; verify repeated/nested instances and browser autofill before enabling
  it. Verify the fix in CEE and its three affected hosts; these ratings share one underlying defect.
- Complete the [native zoom protocol](FRONTEND-RUNBOOK.md#browser-coverage-and-native-zoom)
  across all eight frontends and supported browsers: intermediate levels through 200%, text-only
  zoom where supported, and 400% page zoom for reflow. Check ordinary editing, long values, nested
  content, menus and errors. Reduced viewports and one checked screen do not settle whole workflows.
- Verify each host's real sign-in, password-manager/paste use, session expiry and in-session
  save/access recovery. Identity-provider fixtures and functional smoke do not settle accessible
  authentication or timing; record the real journey and its accessibility outcome. Resolve the
  deployed Keycloak findings retained in `ui-review/automatic/20261210T201017Z-721f59ff` under
  the local reports root: two link-contrast groups at 3.87:1, a missing document language, a
  500px page in a 375px viewport, and a video link extending beyond that viewport. Establish
  whether source or deployment drift causes each finding, preserve the agreed design, and verify
  the real sign-in/recovery states.
- Review actual template-authored media, including caption accuracy, transcripts or alternatives,
  audio description, live captions and player keyboard operation. Record the video, language,
  alternatives and deployed player outcome; stubbed iframe checks cannot settle the five media
  criteria. Include the wider content surface when a host permits trusted rich text.
- Close the remaining Partial ratings with criterion-level evidence across components and hosts:
  complete keyboard paths, integrated focus order, visible and unobscured focus, programmatic names
  and states, color-independent cues, headings, instructions and error suggestions. Review error
  prevention for DOI creation, Designer saves and Workspace destructive actions, and finish
  Workspace timing, moving-content and drag-alternative verification.
- Have a competent Hungarian reviewer assess translated labels, instructions, errors and spoken
  announcements in real journeys. Layout coverage does not establish translation quality or speech.

For each closure, record the affected criterion and surface, source/build identity, browser and
assistive-technology versions where relevant, journey/state, expected and observed outcome, and
retained evidence in the runbook. Add reproducible regressions to the appropriate existing browser
projects, preserving measured thresholds and the guard against new unreviewed exceptions. Leave a
rating Partial or Unverified wherever evidence is incomplete; green automated checks alone do not
justify a complete conformance claim. Remove finished sub-parts from this item as they close.

### 10. Extend Meaningful State Coverage and Reviewer Calibration

- Extend publication/version failure coverage beyond owner-only refusal. Establish whether
  an import-preview failure is reachable before treating it as a missing capture.
  Hold each addition to the implemented screens and surface inventories, rather than component counts.
- Inventory remaining account-wide authentication routes, password reset, registration and cross-tab
  isolation, plus Monitoring, Bridging and supported legacy-editor fallback paths. The current catalog
  and component census are not denominators for the whole frontend estate.
- Identify Chromium's underlying compositor failure if `Page.captureScreenshot: Unable to capture
  screenshot` recurs. Correlate the retained first-error/recovery timestamps and browser version
  with host resource pressure; a recovered screenshot does not establish the native cause.
  Preserve the original `state-coverage-touch-20261127/workspace` evidence and any new operator
  diagnostics outside reviewer packets.
- Add semantic change selection for review prioritization. Raw image-byte changes include dynamic
  fixture text and do not establish meaningful layout changes. Any assessment reuse must identify
  the exact evidence, reviewer/model and prompt version, and keep unreviewed states explicit.
- Maintain a held-out reviewer benchmark with acceptable controls and known defects, track misses
  and false positives across reviewer/model versions, and periodically review an unchanged sample.
  Improved model scores must not silently turn historical or partial evidence into acceptance.

## Maintenance

### 11. Finish Frontend Cache Delivery

A deployment should make a new code revision visible without a hand-set token, and no browser
should reuse a file that an earlier build served. Neither holds on staging or production yet.

Staging and production serve OpenView, Monitoring and Bridging with no `Cache-Control` header. A
browser then judges from a file's age how long its copy stays fresh, and can reuse an un-hashed
file for weeks without asking the server. OpenView's folder page showed raw translation keys for
this reason, because browsers held the June 2024 `en.json`. Production's Workspace and Designer
already answer their entry pages, deep links and `/config/` with `no-store`, but their other
stable-name files are uneven. The Designer's scripts and every origin's `favicon.ico` carry no
header.

The canonical policy is in the `os-mirror` vhosts, with
`staging-centos/etc/nginx/sites-enabled/frontend-openview.inc.conf` as the model. Until 2026-10-07
every mirrored copy failed `nginx -t`, so it could not have been installed. The staging mirror has
no vhost for Workspace or the Designer yet; add both.

`CEDAR_VERSION_MODIFIER` exists to tell apart two builds of one source commit, and no cached file
needs it. Every file whose bytes depend on the deployment is written under `app/config/` and served
from `/config/` with `no-store`, and Workspace's cache keys already contain the source commit.
Production still sets one. Release 2.9.29 carries `-2026-10-03-1`, the modifier chosen for 2.9.23.
Once every stable-name file revalidates, remove it from Workspace's build tooling, the Designer's
host script, the native build-info writer, the three Docker build entrypoints, the microservices
Compose file, the config library's environment descriptor and `CedarBuildInfo`, Monitoring's deploy
matrix, every repository's CI environment block, and the production runbook's step that chooses a
modifier. Workspace's Settings page loses its "Version modifier" row with it, as agreed on
2026-10-07. The legacy Template Editor's build refuses to start without the variable, so the
variable can leave the deployment only after that editor is retired. Operators read a build's source
commit from `/config/build-info.json` and from Monitoring's deploy matrix.

Apply the policy on staging (`cedr-stg-app-07`) first, then on production (`cedr-prd-app-05`), to
each frontend vhost, as root:

1. Find the vhost with `grep -l -E "openview|monitoring|bridging|workspace|designer|cedar" /etc/nginx/sites-enabled/*`.
   If `grep -il puppet <vhost>` finds Puppet's marker, make the change in Puppet, or the next agent
   run reverts it. alexskr edits these vhosts, so let alexskr know.
2. Back the file up outside `sites-enabled`, for example to `/root/`. nginx may load every file in
   that directory, so a copy there becomes a second server block.
3. List existing headers with `grep -rn add_header /etc/nginx/nginx.conf /etc/nginx/conf.d <vhost>`.
   An `add_header` in a `location` replaces the ones it would inherit, so repeat any `http`- or
   `server`-level header, such as HSTS, inside each new location.
4. In the HTTPS `server` block, add these locations above `location / {`:

   ```nginx
   location = /index.html { add_header Cache-Control "no-store" always; }
   location ^~ /config/ {
       add_header Cache-Control "no-store" always;
       try_files $uri =404;
   }
   # esbuild names a hashed file name-XXXXXXXX.js, the hash being eight upper-case base32 characters.
   location ~ "-[A-Z2-7]{8}\.(js|css)$" {
       add_header Cache-Control "public, max-age=31536000, immutable" always;
       try_files $uri =404;
   }
   ```

   Then add `add_header Cache-Control "no-cache" always;` as the first line of the existing
   `location / {` block, and keep the rest of it. The quotes around the regular expression are
   required. `=404` keeps a request for a deleted bundle from receiving `index.html`, which the
   browser would otherwise cache for a year under the bundle's name. The hashed-bundle location
   matches only files a build names `name-XXXXXXXX.js`, so it changes nothing on an origin that
   has none.
5. Run `nginx -t`, and reload with `systemctl reload nginx` only if it passes.
6. Check the headers. On every origin, the entry page and a deep link must answer `no-store`,
   stable-name files `no-cache`, and hashed bundles `immutable`. For OpenView:

   ```bash
   H=https://openview.staging.metadatacenter.org; for p in /index.html /folders/x /assets/img/logo/cedar-open-view-logo.png /node_modules/cedar-embeddable-editor/cedar-embeddable-editor.js "/$(curl -s $H/index.html | grep -o 'main-[A-Z0-9]*\.js')"; do echo "$p: $(curl -sI "$H$p" | grep -i '^cache-control')"; done
   ```

Production OpenView, Monitoring and Bridging sit behind Cloudflare, which adds `max-age=14400` to
JavaScript and caches static files at its edge. After the reload, purge
`openview.metadatacenter.org`, `monitoring.metadatacenter.org` and `bridging.metadatacenter.org`
there. If the CEE bundle that OpenView and Bridging serve still carries `max-age=14400`, set
Cloudflare's Browser Cache TTL to "Respect Existing Headers".

Run the cache-delivery smoke, `npm run smoke:frontend-cache` in `ops/e2e`, on staging and then
production after rebuilding every frontend from recorded commits. Name the host in `CEDAR_HOST`, the
recorded commits in `CEDAR_ACCEPTED_COMMITS`, and a browser profile in `CEDAR_CACHE_SMOKE_PROFILE`
that loaded the old payload before the deployment.

The item is complete when both hosts pass the header check on every frontend origin, two
consecutive code deployments need no modifier, and a rollback works by restoring payloads and
routing without inventing one.

### 12. Take the Held Frontend Dependency Upgrades

The legacy Template Editor's npm dependencies are frozen. The other frontends take routine
releases as they appear, and the upgrades below are held. Most of them wait on an upstream
release, one waits on CEDAR's choice of Node runtime, one is held by a design decision, one failed
its trial and the Keycloak realm compatibility shims wait on retiring the legacy Template Editor.
The upstream figures were measured on 2026-12-29.

**Waiting on upstream.**

- **TypeScript 7.** TypeScript 7.0 ships without the JavaScript compiler API, and Angular's
  compiler, ts-jest and typescript-eslint are all built on that API. None accepted TypeScript 7 on
  2026-12-29.
  - Angular's compiler 22.3.4, `@angular/build` 22.3.2 and ng-packagr 22.3.0 accept only
    `>=6.0 <6.1`, and so do the 22.4.0 pre-releases. Every Angular project builds with them.
  - ts-jest 29.4.16, the newest release, accepts only `>=4.3 <7`. The model library, which has no
    Angular, runs its tests through it.
  - typescript-eslint 8.79.0 accepts only `>=4.8.4 <6.1.0`. CEE, CED, CEVCD, Workspace, the Angular
    demo and the model library lint with it.

  TypeScript 7.1 restores a compiler API, and 7.1.2 is the current stable release
  ([iteration plan](https://github.com/microsoft/TypeScript/issues/63703)). Angular closed the request to widen the 22.x range as not planned. The team is
  [writing a compiler front end](https://blog.angular.dev/an-update-on-angulars-typescript-7-powered-compiler-9619a35e2b0a)
  that uses the 7.1 API for type-checking, and has named no release for it. The post expects
  breaking changes, so the likely release is Angular 23, listed for about June 2027. The model
  library can move once ts-jest and typescript-eslint each release against the 7.1 API, and neither
  has announced one. The library's webpack build uses ts-loader 9. Version 10 accepts only
  TypeScript 7.1.2 or later, so it moves with TypeScript. Measure the three ranges again before
  acting on any of these dates.
- **Sass 2.** `@angular/build` 22.3.2 pins Sass 1.108.2 exactly, its 22.4.0 pre-releases pin
  1.109.0, and Vite 8.4.6 accepts only `^1.70.0`. The design tokens and OpenView declare Sass
  themselves and stay on 1.x, so that the tokens are tested with the major version that compiles
  them. Under Sass 2.3.0 every stylesheet
  in the tokens' `css`, `scss` and `surfaces` directories compiled to the same CSS as under
  1.109.0, apart from the spaces around a slash. The applications' own stylesheets were not all
  tried. Move when Angular's build tool accepts Sass 2.
- **ESLint 10 and Babel 8 in the Ember demo.** The two move together. The demo's lint
  configuration parses JavaScript with `@babel/eslint-parser`, whose 7.x releases accept nothing
  newer than ESLint 9 and whose 8.x releases require `@babel/core` 8. The newest releases of
  ember-cli-babel (8.3.2), `@rollup/plugin-babel` (7.2.1) and Embroider's core and compat packages
  accept only Babel 7, so both upgrades wait until those accept Babel 8. `@eslint/js` 10 moves with
  ESLint, and `@babel/plugin-proposal-decorators` and `@babel/plugin-transform-runtime` 8 move with
  Babel.

**Waiting on CEDAR's choice of runtime.**

- **`@types/node` 26.** The types follow the supported runtime's major, and the projects target
  Node 24 (`toolchain.json` pins 24.24.0, and the `engines` fields require `^24.15.0`). Node 26 has
  been the active LTS line since 2026-10-28, while Node 24 is in maintenance. Angular 22 accepts
  Node 26 (`^22.22.3 || ^24.15.0 || >=26.0.0`), so nothing upstream holds this. The types move in
  the same change as the runtime, under [Move the Node Runtime to 26](#node-26).

**Held by design.**

- **lucide-static past 1.69.0** in the design tokens, which pin 1.69.0 exactly. Between
  1.69.0 and 1.96.0, three of the icons the registry draws were redrawn: `help` (`circle-help`),
  `field-link` (`link`) and `move` (`folder-input`). Seven others have rewritten paths that trace
  almost the same shape. Release 1.72.0 redrew the question mark of `help` as a wider, flatter arc
  whose tail drops more steeply into the stem. The
  release notes do not mention the change, which arrived with
  [lucide-icons/lucide#5184](https://github.com/lucide-icons/lucide/pull/5184), a pull request that
  adds new question-mark icons. The redraw rewrites 49 of CEE's pixel baselines, and on 2026-11-25
  the icon was kept as it is. Compare each new Lucide release's drawings of the registry's icons
  with 1.69.0, since the release notes cannot be relied on to list a redrawn icon. Move the pin
  when a release brings an icon CEDAR needs or the redrawn question mark is accepted, and review
  every changed baseline as a design change.

**Held after a trial.**

- **`@axe-core/playwright` 4.14** in the browser and visual suites of every application, which pin
  4.13.0 exactly. Under 4.14.1, axe no longer measures the colour contrast of text inside the
  shadow roots of the term picker and CEE. It reports the text's background as covered by another
  element and leaves the check undecided, and the suites fail on an undecided result. The term
  picker fails twelve Chromium scans at 375 and 1280 px, and CEE fails its open calendar in
  Firefox. Under 4.13.0 the same elements measure and pass. Find out whether 4.14 detects a real
  overlap or misreads shadow-root layering before the pin moves, rather than recording the
  undecided checks as exceptions. Monitoring's exception for its user menu no longer reproduces
  under 4.14.1, so it leaves with the move, and any new finding goes in the
  [Accessibility](#accessibility) item.

**Retire the legacy Keycloak realm compatibility shims.**

- **Remove legacy-adapter shims once the legacy Template Editor is retired.** Every modern
  frontend (Workspace, Template Designer, Bridging and Monitoring) now ships keycloak-js 26 with
  S256 PKCE, leaving only the legacy Template Editor's vendored `app/scripts/keycloak/keycloak.min.js`.
  Once the legacy Template Editor is retired, remove the nonce/session-state compatibility mappers
  and `exclude.issuer.from.auth.response` from the realm seeds, Docker initializer and existing clients, then verify
  silent sign-in, login, logout and refresh in Chromium, Firefox and WebKit. The issuer-response
  exclusion is deprecated in Keycloak 26.8.2 and must not become a permanent dependency. Update the
  [existing realm clients](PROD-DEPLOY-RUNBOOK.md#existing-realm-and-server-changes) on staging
  first, then repeat the browser checks in production.

<a id="node-26"></a>

### 13. Move the Node Runtime to 26

Node 26 has been the active LTS line since 2026-10-28. Node 24, on which every frontend builds and
tests, moved to maintenance then, and its support ends in April 2028. One Node version serves the
whole estate. `toolchain.json` in `cedar-cli` pins 24.24.0 with the checksums nodejs.org publishes
for it, and `cedarcli` downloads exactly that version on any machine that lacks it, staging and
production included. The move is therefore a change to CEDAR alone, and no host needs a package
installed.

The pin appears in these places, which move together:

- `toolchain.json`, with the checksums of the new version's four archives, and the Homebrew
  `node@24` search paths in `cedar-cli`'s `policy.py`.
- `.nvmrc` in six repositories, which the CLI's `NodeBuildCheck` holds to the pin.
- The `engines` range `^24.15.0` in the package manifests of eleven repositories.
- `node-version` in the CI workflows of sixteen repositories, seven of them in `cedar-development`.
- `NODE_VERSION` in `cedar-docker-build/bin/cedar-images-base.sh`.

Upstream already accepts Node 26. Angular 22 requires `^22.22.3 || ^24.15.0 || >=26.0.0` and
ember-cli `>=22.22.0`. The legacy Template Editor builds on the same Node, and its dependencies are
frozen, so confirm that it builds and passes its tests on 26 before the move. If it does not,
decide whether it stays on 24 as a recorded difference. `@types/node` 26 moves in the same change.

Done when every frontend, the component demos and the legacy Template Editor build and pass their
tests on Node 26, `cedarcli build frontends` and `cedarcli test e2e` pass, a train builds on it, and
no pin names Node 24.
