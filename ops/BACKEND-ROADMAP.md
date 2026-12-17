# CEDAR Backend — Roadmap

Cross-cutting work items for the CEDAR backend: the microservices, the shared libraries, and the
test and ops tooling. Items live here when they span repositories or when the fix belongs to a
shared library rather than to one server.

For how to run and build the system see [BACKEND-RUNBOOK.md](./BACKEND-RUNBOOK.md), whose "Dependency and Framework
State" section records what the stack currently sits on. A shared library's internal items are
here as well, rather than in that library's own repository.
Work on the main browser applications is in [FRONTEND-ROADMAP.md](./FRONTEND-ROADMAP.md), work on
the embeddable editor is in [FRONTEND-ROADMAP.md](./FRONTEND-ROADMAP.md#cee), and work on the MCP servers is in
[MCP-ROADMAP.md](./MCP-ROADMAP.md).

## Features

- **1. Let an author renumber a draft.** A draft's version is the number its publication will
  carry. The Workspace asks for it when the draft is created, starting at the next patch and
  accepting anything higher, and asks again at publication, where it accepts anything no lower.
  Between the two, nothing can change it. An ordinary update refuses any change to `pav:version`,
  `bibo:status` or `pav:previousVersion`, which lifecycle commands maintain. A verbatim write replaces
  the document but updates only the name, description and identifier on the graph node, so it
  leaves the graph's copy of the version behind. An author who decides partway through a draft that
  the change is a major one can wait for publication, delete the draft and lose its edits, or have an
  administrator follow [Renumbering a Draft by Hand](BACKEND-RUNBOOK.md#renumbering-a-draft-by-hand).

  Add a lifecycle command that renumbers the head draft of a series. Under the version lock it
  refuses anything but a draft with no successor, and requires the new version to exceed the
  published predecessor's, as creating the draft did. It writes the document's `pav:version`
  conditionally on the stored body's ETag, keeping a pre-image, then sets the graph node's
  `pav_version`, restores the document if the graph update fails, and queues the version
  projection so that search follows. Offer it on a draft in the Workspace, with the version
  validation its draft and publish dialogs already apply, and as a tool in the artifact REST MCP.

  Close the gap that makes the manual procedure necessary. A verbatim write that changes
  `pav:version`, `bibo:status` or `pav:previousVersion` should either carry the change to the graph
  or be refused, so that no route can leave the document and the graph disagreeing about an
  artifact's lifecycle. Extend `cedarcli check artifact-versioning`, which reads only the graph, to
  compare each schema artifact's document with its node on those three properties.

  Done when an author can renumber a draft from the Workspace, the document, graph and search
  agree afterwards, and the command refuses a published artifact, a draft with a successor and a
  version not above its predecessor's.

- **2. Decide who may read DOI metadata with the repository's DataCite credential, and add an e2e
  journey that creates a DOI and a draft DOI.** **Production consequence:** a narrower gate refuses
  some callers that read today. No data migration. A findable DOI is permanent, so the journey must
  never reach production DataCite.

  The DataCite metadata route (`DataCiteResource.getDOIMetadata`) asks DataCite what it holds for a
  DOI, and the request carries the deployment's DataCite basic credentials, so DataCite answers for
  the repository's drafts as well as for public DOIs. The route's only check is `LoggedIn`: any
  signed-in user can have CEDAR spend that credential on any DOI.

  Decide whether `LoggedIn` is the right gate for a route that spends repository credentials, or
  whether a caller must hold a right over the artifact the DOI was minted for, or the route should
  answer public DOIs without the credential. Done when the route enforces the chosen gate, with a
  test of a caller it refuses.

  No smoke tier creates a DOI or a draft DOI, so the gated tiers never exercise the bridge server's
  DataCite minting path. The native profile ships placeholder DataCite credentials
  (`bin/templates/set-env-external.sh`), so a journey can run only against a DataCite test account
  or against a stand-in for the DataCite API that the bridge server is pointed at. Neither exists.
  Choose between them, then add the journey to the gated tiers. Done when `cedarcli test e2e` creates
  a draft DOI and a findable DOI for an artifact and checks what the artifact and the bridge record
  afterwards.

- **3. Add a duration field.** Represent elapsed time independently of a date or time of day.
  Start with a count and unit. Support compound answers such as `1 day, 2 hours`. Decide which
  units and fractions a reusable value constraint can permit and how to handle zero, negative
  values and bounds. A month must stay distinct from a fixed number of days.

  Evaluate [`xsd:duration`](https://www.w3.org/TR/xmlschema11-2/#duration) as the stored literal.
  Specify how to preserve the entered unit when a conversion loses it, for example six weeks
  represented as `P42D`. Keep existing clock fields and answers unchanged. Test the July caDSR
  duration domain with both inline and referenced constraints.

  Done when the Java and TypeScript models, generated schemas and API agree on valid and
  invalid answers, JSON and YAML round trips preserve the agreed meaning, and a journey can
  create, bind, publish, save and reopen a compound duration without treating it as a clock.

- **4. Add a Boolean field.** Distinguish an explicit `false` from an unanswered field.
  Specify the JSON and YAML representation, including how the typed literal maps to
  `xsd:boolean`. Define requiredness, defaults and the treatment of string and numeric inputs.
  Keep existing checkboxes and coded yes/no lists intact. A third answer such as “unknown”
  must never silently become `false` or disappear during import.

  Done when both models, generated schemas and API agree on true, false, missing and null
  values. Cover optional and required fields, a default of false, repeated values and
  clearing an answer. Verify that explicit false survives a journey through publication,
  instance save, readback, search and JSON and YAML export. Check caDSR Boolean domains
  for any extra meanings before mapping them.

## Security

- **5. Deploy Keycloak 26.8.2 to staging and production.** Read the actual production Keycloak
  and MySQL versions, realm settings, `keycloak.conf` and auth nginx vhost before scheduling the
  change. Check production's redirect URIs, password-grant clients, brute-force protection and
  exposure of admin, broker and registration endpoints rather than assuming the development seed
  describes that realm. Use the [upgrade procedure](./PROD-DEPLOY-RUNBOOK.md#keycloak-22-to-2682).

  - **Run one production-data migration check.** Upgrade an isolated copy of `cedar_keycloak`
    directly from 22 to 26.8.2, preserving its database character set and collation and disabling
    SMTP and live CEDAR callbacks before starting. Compare users, credentials, identity-provider
    links and every user identifier, and have designated owners verify long-standing accounts.
    Record migration duration and errors, then delete the protected rehearsal copy. Intermediate
    release hops and a second production-data rehearsal are not required.
  - **Pass staging acceptance.** Deploy the adapter-free services against 22 first, then the new
    server, listener, theme and proxy configuration. Add nonce/session-state compatibility mappers
    and exclude the authentication-response issuer on the three existing browser clients; restart
    the services to discard cached pre-upgrade admin tokens. Follow the
    [staging acceptance checks](./PROD-DEPLOY-RUNBOOK.md#staging-acceptance): exercise every frontend
    in Chromium, Firefox and WebKit, including fresh and silent sign-in, logout, expired-session
    recovery without losing edits, and the admin lookup. Check the public HTTPS issuer on browser
    and internal tokens, unchanged login/registration screens, new-account provisioning and an
    artifact save/reopen; record the exact builds and results before promoting them.
  - **Cut over production with the original data retained.** Stop 22, copy its database into a new
    schema and start 26 against that copy. Keep the original installation and schema untouched,
    disable registration during acceptance and agree the backout criteria before the window. Pass
    the [production acceptance checks](./PROD-DEPLOY-RUNBOOK.md#production-acceptance): compare account
    counts and identifiers before new registrations, verify existing accounts through the public
    frontends, check the admin lookup and listener callback, and save/reopen an acceptance artifact.
    Require healthy microservices and valid TLS before reopening registration, then verify one
    designated new account and its CEDAR home. Subsequent defects must be repaired on 26 because a
    backout would orphan accounts already provisioned in CEDAR.
  - **Deliver the matching image.** Build and exercise the pinned 26.8.2 Keycloak image with the
    listener from the same captured Maven source, including both existing-realm migration and a
    fresh seed import, before promoting it through the Docker delivery route.

- **6. Protect `main` in every repository, and give the release an identity of its own.** `main` is
  unprotected in all forty-two repositories, so a commit can land there without ever reaching a
  train, which captures `develop`. The next release then replaces it: the work leaves the branch
  that held it and nothing says so afterwards. A hotfix and the unit test guarding it came within
  one reading of an advisory line of going that way. The release gate refuses such a source now, and
  `cedarcli check main` answers the same question between releases, but neither prevents the push.

  **The goal is that no ordinary push lands on `main`.** A protection rule written around whoever
  runs the release protects nothing against the case that prompted this. `cedarcli release start`
  pushes to `main` in thirty-nine repositories as that person, so granting them the bypass reopens
  the hole the rule closes. The release therefore needs credentials of its own.

  **Give the release a GitHub App, and let only the app bypass the rule.** Register an app owned by
  the `metadatacenter` organization with read and write access to repository contents, and install
  it on the forty-two repositories. Its private key stays with the release operator, outside every
  repository. The release writes refs with plain `git push` in two places, `_push` and the deletion
  of superseded branches (`release_support/integration.py`), and both would authenticate through a
  credential helper that mints an installation token. A token lasts an hour and a release runs
  longer, so the helper mints one for each push rather than one per run. Commit authorship does not
  change. Only the pusher does.

  Apply two rulesets to `main` in each repository. Organization rulesets need the Team plan, and the
  organization is on Free. Free does support rulesets on public repositories, which all forty-two
  are, so a script applies them one repository at a time through the repository rulesets API. The
  first ruleset restricts updates, creation and deletion of `main`, and lists the app as its only
  bypass actor, so a push by anyone else is refused, an administrator's included. The second blocks
  force pushes and has no bypass actors at all, because a bypass skips every rule in its ruleset.
  The release never needs to force. It pushes `main` only while the remote still holds the
  integration commit's first parent, so every push is a fast-forward. Leaving `develop`, the tags
  and `release/*` unprotected means the bypass covers `main` alone, so no other ref the release
  writes can be refused after its Maven and frontend builds have run.

  The TypeScript model library, CEE, CED and CETP reach `main` through a pull request that
  `cedarcli release npm` merges as the operator, and a restriction on updates would refuse that
  merge. Give each repository whose npm release works that way a ruleset that requires a pull
  request with no approvals instead, until the route can merge as the app.

  **Fix the release preflight before any ruleset lands.** The preflight checks that each remote
  accepts every ref the release writes by running `git push --dry-run`
  (`release_support/preflight.py`). A dry run never sends the ref updates, so GitHub never evaluates
  its rules against them. The check proves write access and nothing more, although its remedy names
  branch protection. A repository whose ruleset lacks the app would therefore pass the preflight and
  refuse the real push after the builds have run. Make the preflight ask GitHub instead.
  `GET /repos/{owner}/{repo}/rules/branches/main` returns the rules in force on the branch, and
  reading each ruleset shows whether the app is among its bypass actors.

  **The rule stops an accidental push, not a deliberate one.** The app's key sits where the release
  runs, so an operator who means to push to `main` still can. What the rule prevents is the accident
  that has already nearly happened: an ordinary `git push` of a hotfix to `main`. Separating the two
  would require the push step to run where the operator cannot reach the key, such as a GitHub
  Actions workflow holding it as a secret. That is a much larger change to the release.

  **A pull request opened by the release is the alternative, and it costs more than it buys.** Each
  repository would get its integration commit on a branch, a pull request and a merge through the
  API. GitHub's merge produces a commit other than the one the release prepared, so the ledger's
  `expectedCommit` check would have to verify `main` by the tree it records beside that commit
  (`release_support/integration.py`). If the release may merge its own pull requests, the route buys
  an audit trail rather than a review. If an approval is required, a person approves forty-two pull
  requests mid-release, since GitHub refuses self-approval. A pull request can also be closed or
  merged out of order by someone else, which weakens the guarantee that a resumed run reproduces the
  refs it recorded.

  Prove the rulesets on one repository first. Confirm that an operator's push to `main` is refused,
  that the app's push succeeds, and that the new preflight reports a ruleset without the app, then
  apply them to the rest by script. Extend `cedarcli check main` to report any repository missing
  either ruleset. Until every repository carries them, run `cedarcli check main` on a schedule, so
  divergence is found the next morning rather than mid-release. Done when every repository refuses
  an ordinary push to `main`, a release lands `main` as the app, and the preflight refuses a
  repository whose rules would refuse the release.

- **7. Rotate the exposed Keycloak keys, confirm Keycloak TLS, and take the BioPortal key out of
  source.**

  **Keycloak provider rotation.** The 2023-07-05 development realm export carried its RSA
  token-signing key, HS256 secret and AES secret, and both committed copies sat in public
  repositories, so those providers must be treated as publicly known. Stripping the seed protects
  only realms created after it. Keycloak stores providers in MySQL, so every realm that ever
  imported the old seed still signs tokens with the exposed key, and a token it verifies proves
  nothing. That includes production, staging and long-lived local stacks. In each such realm,
  create fresh signing, HMAC and AES providers, delete the imported ones, and only then treat the
  installation as trusted. Rotation invalidates outstanding tokens, so users sign in again. The
  keys also remain recoverable from git history, which is why rotation, not the strip, is the fix.
  Done when every deployed realm's providers postdate 2026-08-26, the date the production
  deployment runbook's pre-flight checks.

  **Keycloak TLS.** Confirm that staging and production leave `CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS`
  absent or `false`, trust the Keycloak issuer CA, and pass both a JWKS-backed token verification and
  a read-only admin operation. Never solve a failed trust check by enabling the development flag.

  **BioPortal service credential.** `Constants.BP_PUBLIC_API_KEY` in
  `cedar-terminology-server` holds a literal BioPortal key, and `Cache` sends it on every call that
  populates the ontology and value-set caches (`findOntology`, `findAllOntologies` and
  `findAllValueSets`). Those are the server's own calls rather than calls made for a signed-in user,
  so production runs on that key at every start and every cache refresh. The configured path already
  exists and is used elsewhere: `CEDAR_BIOPORTAL_API_KEY` reaches `BioPortal.getApiKey()` through
  `cedar-main.yml`. Read the key from there and delete the constant. `Cache` is static, so the
  configuration has to be threaded in, which is why this belongs to the terminology rewrite rather
  than ahead of it. Until then the suite holds the literal key to those reads: `FakeBioPortal`
  accepts it beside the configured test key, and `BioPortalSuccessPathsTest.onlyTheCacheSendsThePublicKey`
  fails if any other request carries it. Deleting the constant takes the fake's `PUBLIC_API_KEY` and
  that test with it, and leaves the fake accepting the configured key alone.

  BioPortal does not offer regeneration for this key, so rotation is not an actionable code or
  operations step. Treat the existing value as a fixed exposed credential: remove it from source,
  supply it only through deployment configuration, and avoid multiplying copies. Replacing it would
  require external coordination with BioPortal rather than another CEDAR endpoint. BioPortal
  rate-limits per key, and a burnt quota surfaces to users as controlled terms silently not existing,
  because the picker latches its empty cache for the life of the page.

- **8. Rate limit the edge in every environment, and turn the authenticated user quotas on.** An
  anonymous caller can spend the deployment's third-party quota, and only the development host
  bounds how fast. The `/ext-auth/*` routes are the clearest case: they proxy seven registries,
  three of them on credentials the deployment holds, and they carry none of their own. Four
  terminology routes answer an anonymous caller and belong in the same limit, since each spends the
  deployment's BioPortal key: `GET /bioportal/search`, the class-descendants route, `POST
  /bioportal/integrated-search` and `POST /bioportal/integrated-retrieve`. So does `POST
  /bioportal/validate-term`, which asks BioPortal on that key whenever the local store does not
  hold the vocabulary.

  A limit rather than a credential is deliberate, and those routes stay anonymous. The embeddable
  editor calls integrated search, and the embeddable designer calls search and integrated search,
  from a browser with nothing to send and nowhere in `CeeConfig` to keep a key. A gate would break
  every host that embeds them, and a key shipped to a browser is not a secret and would stop nobody
  who wanted to relay through CEDAR. Descendants was opened for OpenView in 2019. No CEDAR client
  calls integrated retrieve without a key, but every release since 2024 has served it
  anonymously, and a gate could break callers outside CEDAR.
  `TerminologyServerApplicationSmokeTest.theIntegratedRetrieveRouteIsReachable` asserts
  reachability rather than a status, to match.

  Three things remain. Staging is not covered: only its `sites-enabled` directory is mirrored here,
  and `limit_req_zone` is valid only in the `http` context, so the zone has to be added on that
  host. A per-address limit still multiplies for a caller holding many addresses, so a deployment
  that cares about the quota needs a ceiling on the total as well as on each source. And the two
  terminology routes named above spend the same kind of credential with no limit at all, and they
  want the same treatment.

  **The authenticated half admits requests and refuses none.** A signed-in user's own traffic is
  bounded by a second mechanism, inside the applications rather than at nginx, and it covers what
  the edge limit cannot address by source address. Every route on a shared
  `CedarMicroserviceResource` acquires two token buckets — the user's total, and the bucket for the
  method's class, reads or writes — in one atomic Lua evaluation against the persistent Redis, keyed
  by a hash of the user identifier. The check runs where the resource builds its request context
  from the authenticated user, so an anonymous handler never spends a quota and no header can carry
  one. A refusal answers 429 with `Retry-After`, now on the CORS exposed-header list, and a body
  naming the policy. An unreachable Redis fails open for reads and, once enforcement is on, closed
  for writes. The artifact server marks a verified internal service call exempt, so a proxied hop
  does not charge the user twice.

  Nothing is refused yet, and the numbers are guesses. `cedar-main.yml` ships `mode: observe`, so
  every decision is counted through the `cedar.rateLimits.*` meters and every request proceeds, and
  the rates counted against — 720 requests a minute in total, 600 reads and 120 writes — were
  chosen without traffic to choose them from. So collect those meters from a deployment carrying
  real traffic and set the rates from what they show. Decide the mode per environment, since
  `set-env-internal.sh` carries the overrides commented out and no profile sets one. Then prove a
  refusal end to end: no environment has run under `enforce`, so the 429, its `Retry-After` and the
  write bucket's closed failure mode have passed their unit tests and nothing else.

  **The same buckets already reach the anonymous terminology routes, and only the key is missing.**
  `UserRateLimitFeature` registers its admission filter on every resource assignable from
  `CedarMicroserviceResource`, and `AbstractTerminologyServerResource` is one, so `prepare()` runs on
  `integrated-search` and `integrated-retrieve` and stashes a bucket the request then never spends.
  `UserRateLimits.check` has one call site, `CedarMicroserviceResource`, and it passes the
  authenticated user, which those handlers do not have. `QuotaStore.acquire` takes a string it
  hashes, so the identity it charges need not be a user.

  What that buys is a ceiling on the total, which is the half a per-address limit cannot give: one
  bucket for all anonymous traffic to these routes bounds the deployment's whole BioPortal spend.
  Keying by client address instead would restate the edge limit inside the application and need a
  trust decision about forwarded addresses that nothing here makes today. The edge limit stays as
  the fairness half, because a shared bucket refuses whoever arrives when it is empty rather than
  whoever emptied it. Three details decide whether such a bucket is safe. Both routes are POST, so
  `prepare()` files them under writes: the wrong rate, and the wrong failure mode, since a closed
  failure breaks every page embedding the editor where an open one spends the credential the bucket
  exists to protect. A constant key applied to every shared resource would pool unrelated anonymous
  traffic, so it has to be scoped to these routes and `/ext-auth/*`. And `VERIFIED_INTERNAL_SERVICE`
  already exempts a verified internal hop, which wants confirming for the resource server's own
  calls into terminology.

  **A request is not a call, so the rate cannot be read off CEDAR's meters alone.** The bucket counts
  requests to CEDAR; the quota belongs to BioPortal. One `integrated-search` carries a set of value
  constraints rather than a fixed number of upstream lookups, and `RoutingTerminologyService` answers
  some ontologies from the local store without reaching BioPortal at all, so the multiplier between
  what is metered and what is spent varies per ontology. It also shrinks by design as ontologies pass
  the equivalence gate, which moves the denominator any rate is calibrated against. The deeper limit
  is that the bucket is open-loop: nothing observes the key's remaining allowance, so a rate tuned by
  the minute can still pass a cap measured by the day, and the deployment learns that from BioPortal
  rather than from `cedar.rateLimits.*`. Establish what the BioPortal key is actually allowed, by
  what period, before choosing a rate; if the binding limit is a daily one, spend accounting is the
  instrument and a token bucket only bounds the burst. A 429 to a browser with nothing to
  authenticate also invites a retry loop, so the editor has to honour `Retry-After` for the refusal
  to reduce spend rather than reshape it.

  Done when every environment serving an unauthenticated third-party proxy carries a limit, every
  environment states the mode and rates its authenticated quotas run at, both are recorded where the
  deployment is documented rather than only in the config, and a probe shows each taking effect.

- **9. Put the MySQL connections on TLS, and make the timezone a setting rather than a constant.**
  **Production consequence:** server certificates and client trust have to exist before rollout, and
  messaging, monitor and worker restart into the change. No schema migration.

  Both shipped connection blocks hardcode the same three properties: `useSSL: "false"`,
  `allowPublicKeyRetrieval: "true"` and `serverTimezone: "America/Los_Angeles"`
  (`cedar-main.yml:82` for messaging, `:104` for the log store). The first two together permit
  public-key substitution on an unencrypted authentication channel, which is the part to fix.

  The timezone is a different matter. The comment beside it says that the aggregator is
  self-consistent under the connection timezone, and that forcing UTC would make the connection
  misread the years of existing rows in `log_request`, `log_cypher` and their `_pre284`
  predecessors. The first claim no longer holds. Hibernate 6 writes each `Instant` as UTC wall-clock
  time whatever the connection timezone is. On the local stack on 2026-10-20 the newest `log_request`
  row read 04:24 while the server clock read 21:54 PDT. The logging library's native SQL reads and
  binds `DATETIME` values in the connection timezone, so it places every row written since the
  Hibernate 6 upgrade 7 or 8 hours after it happened. The aggregator still folds each row exactly
  once, so its counts are right. But each day it settles runs from 17:00 to 17:00 UTC (16:00 in
  winter), and the hourly rollups and the log explorer read 7 or 8 hours ahead.
  `LogQueryDAO.normalize` records the shift in the explorer. An embedded MariaDB under the servers'
  settings shows it in the aggregator, where a request logged at 10:01 UTC reads back as 17:01.

  The second claim still holds for rows stored before the upgrade in Los Angeles time, so the tables
  can hold both forms, and no single setting reads all of them correctly. Converting those rows is
  its own piece of work with its own evidence, starting with where the UTC rows begin, so this item
  only moves the value out of the constant and into the profile.

  Make all three profile-controlled, ship TLS on and public-key retrieval off everywhere but a
  developer machine, and record the developer exception where the profile is documented. Done when
  no deployment reads the hardcoded values, a non-development stack refuses an untrusted server
  certificate, and the timezone is set by the profile that owns the data it was chosen for.

- **10. Decide the CORS contract per deployment instead of defaulting to `*`.** **Production
  consequence:** a browser application fails cross-origin unless its exact origins are configured
  first, so every environment needs its list before the default changes.

  `resolveCorsAllowedOrigins` falls back to `DEFAULT_CORS_ALLOWED_ORIGINS`, which is `"*"`, whenever
  `CEDAR_CORS_ALLOWED_ORIGINS` is unset or blank
  (`CedarMicroserviceApplication.java:56`, `:316`). Credentials are then allowed unless an entry
  equals exactly `*` (`:339`), so a pattern Jetty's `CrossOriginFilter` accepts —
  `https://*.example.org` — receives credentialed access while the bare wildcard does not.

  **The decision is which origins each deployment serves, and whether a wildcard pattern may ever
  carry credentials.** It has one complication worth settling with it. The embeddable editor is
  hosted by third parties and calls `POST /bioportal/integrated-search` from origins CEDAR does not
  know, which is one reason item 8 keeps that route anonymous. A deny-by-default list closes it
  unless the policy names it.

  Default to no CORS headers rather than to `*`, require the allow-list in each deployment profile,
  refuse credentials for any origin expression containing a wildcard rather than only for the bare
  one, and state what the third-party-embedded routes get. Done when no deployment relies on the
  fallback, each environment's origins are recorded where it is documented, and tests cover blank,
  exact, multiple and wildcard configurations.

- **11. Take stored API keys out of cleartext, and retire the keys minted before random minting.**
  **Production consequence:** this is a production credential migration. It rewrites stored Neo4j
  data and invalidates keys people and integrations hold, so it needs a rotation plan,
  rollback and operator communication. A backup taken before it still contains usable keys and has
  to be protected or expired accordingly.

  A presented key is matched against the cleartext list property: `getUserByApiKey` is
  `WHERE {api_key} IN user.apiKeys` (`CypherQueryBuilderUser.java:128`), and `updateUserApiKeys`
  writes that list plus an `apiKeyMap` object keyed by the key value itself
  (`CypherParamBuilderUser.java:137`). Minting is random now, 32 bytes from a `SecureRandom`
  (`CedarUserUtil.java:19`), but keys created by deployments that predate that change were derived
  and are still valid. No server holds the salt that derived them. It survives only as an optional
  input to `cedarcli dev generate-api-key`, which reproduces such a key.

  **The decision is the verifier and the lookup, because they are one choice.** A hashed list cannot
  be matched with `IN`, so authentication needs either a deterministic keyed digest that can be
  looked up directly or an index from a key identifier to its record. Decide that, the hash or KDF,
  the migration window and the rollback, and whether every key rotates or only those that can be
  identified as derived.

  Then inventory the existing key records, store a versioned non-reversible verifier, provide an
  administrative migration and rotation command, revoke the legacy keys, retire the salt input of
  `cedarcli dev generate-api-key`, and confirm no backup or log carries a key. Done when no user node holds
  a key that can be read, authentication verifies without reversing one, and the rotation is
  recorded against the deployments it covered.

## Maintenance

- **12. Upgrade the persistence and infrastructure servers.** These versions are pinned in the Docker
  build manifest, while the client libraries have moved on. The
  [Docker roadmap](./DOCKER-ROADMAP.md) owns the shared build and deployment lock. This item owns the
  remaining server upgrades except Keycloak's, which item 5 owns. Order them by risk, lowest first.
  Rehearse each upgrade on a copy of production data and gate on the end-to-end smoke.

  Containerizing the production data stores needs each image pin moved up to at least the version
  already running, because an older engine cannot open existing data files, so this item unblocks
  the persistence migration tracked in the Docker roadmap.

  Production and the image pins disagree. On 2026-12-09 production (`cedr-prd-app-07`, Ubuntu
  24.04.5, kernel 6.8.0) ran the servers below, the same versions as on 2026-11-22, and staging
  runs the same three behind their pins. The pins are those in
  `cedar-docker-build/bin/cedar-images-base.sh`. MongoDB 8.0.38 and Neo4j 5.26.32 are absent because
  their pins match production. nginx is absent because it holds no data: production runs 1.30.8,
  one patch ahead of its 1.30.7 pin.

  | Server     | Production | Image pin | Work                       |
  |------------|------------|-----------|----------------------------|
  | MySQL      | 8.0.46     | 8.4.11    | Upgrade production to 8.4  |
  | Redis      | 7.0.15     | 7.2.7     | Upgrade production to 7.2  |
  | OpenSearch | 2.15.0     | 2.19.1    | Upgrade production to 2.19 |
  | Keycloak   | 22.0.4     | 22.0.4    | Item 5                     |

  MongoDB constrains which Linux kernel any host may move to. Linux 6.19 changed how restartable
  sequences behave, which breaks the tcmalloc allocator MongoDB 8.0 uses, and kernels 7.0.14 and
  7.1.0 restore the old behaviour. MongoDB 8.0.30 and later refuse to start on a kernel between
  6.19.0 and 7.0.13 ([SERVER-125742](https://jira.mongodb.org/browse/SERVER-125742)). The same
  check refuses Ubuntu's 7.0.14-based kernels, because `uname -r` reports them as 7.0.0
  ([SERVER-136848](https://jira.mongodb.org/browse/SERVER-136848)). That matters to any Linux host
  that moves to Ubuntu 26.04, production included, and to CI. The embedded MongoDB the suites start
  is 8.0.16, which predates the refusal and is listed as crashing after about a minute on the
  affected kernels. It ran for two minutes under load on a 7.0.12 kernel without a fault, so the
  listing describes a risk the GitHub runners may or may not meet.

  The three servers production runs behind the pins are upgrades of production itself. MySQL 8.0
  lost upstream support in April 2026, and Ubuntu's package is what keeps it patched. Its target is
  8.4, the LTS line the images pin, supported until about 2032, rather than a 9.x release. Keycloak
  decides this. Its realm lives in this MySQL, and Keycloak's supported configurations list only
  MySQL 8.0 and 8.4, so stay on 8.4 until a Keycloak release CEDAR runs supports a 9.x LTS. The
  client is ready either way, since Connector/J 9.7.0 supports MySQL 8.0 and later. Ubuntu 24.04
  ships MySQL 8.0 and Redis 7.0 only, so each upgrade comes from its vendor's own APT repository.
  The OpenSearch upgrade to 2.19 needs `search.request_stats_enabled=false` with it, as the
  [production runbook](PROD-DEPLOY-RUNBOOK.md#opensearch-request-statistics) describes. Staging ran
  production's OpenSearch 2.15.0 on 2026-11-10, so it can rehearse that upgrade.

  Production is the part this item owns for every store: each version rehearsed on a copy of
  production data and gated on the end-to-end smoke. Where the order above and the Docker roadmap
  disagree, the Docker roadmap governs, since it sequences the remaining work.

- **13. Make database schema evolution an explicit, privileged release operation.** On a server,
  messaging, monitor and worker validate their relational schemas at startup and change nothing, so
  schema changes reach production only as SQL run by hand. The production runbook says to run a
  release's migration set, and the one such set that exists,
  `cedar-logging-operations-library/db-migrations/2026-07-29-log-capture-phase1.sql`, was written
  because `update` adds columns but not reliably their indexes. There is no versioned mechanism and
  no gate that requires one. Years of `update` have also left drift behind: a removed or retyped
  field leaves its column behind, a rename creates a second column, and a local log database holds
  `hibernate_sequence` beside `log_request_SEQ` and `log_cypher_SEQ`, the generator tables of two
  Hibernate generations. The tests do not exercise upgrades. They create a fresh empty MySQL or
  embedded MariaDB schema and rely on `update` to build it.

  **Where the schemas live.** Each deployment has two relational schemas on two servers.
  `cedar_messaging`, which messaging uses, is in MySQL 8.0 on the deployment's own app host. The log
  schema, which worker writes and monitor reads, is in MariaDB 10.6 on `cedr-prd-db-01`, which
  holds both `cedar_log_staging` and `cedar_log_production` despite its name. A change
  to either deployment's log schema or log account is therefore made on `cedr-prd-db-01`, and load
  staging puts on its log schema competes with production's.

  **Make staging's schemas match production's.** Staging cannot rehearse a schema change or a grant
  change for production until its schemas have the same structure, and today neither schema does.
  The differences, from both deployments' `mysqldump --no-data` output on 2026-12-10:

  - Staging's five messaging tables are MyISAM in `latin1`. Production's are InnoDB in `utf8mb3`
    and carry four foreign keys. MyISAM accepts a foreign key and discards it, so every messaging
    start under `update` rebuilds staging's tables to add the four keys and keeps none of them.
  - Staging's `message` and `user_message` tables carry five indexes twice, once under the names
    the entities have declared since 2019 and once under their earlier names, such as
    `IDX_creationDate` beside `IDX_message_creationDate`.
  - `message.creationDate` and `message.expirationDate` are `datetime` on staging and `datetime(6)`
    on production.
  - In the log schemas the precision runs the other way. The eight timestamp columns of
    `log_request` and `log_cypher` are `datetime(6)` on staging and `datetime`, whole seconds, on
    production.

  Validation accepts both sides of every difference, so neither deployment fails at startup, but
  locking, foreign-key checks, character handling and stored precision all differ. Bring staging to
  production's structure: check for orphan rows the foreign keys would refuse, convert the messaging
  tables to InnoDB in production's character set, add the four keys, drop the duplicate indexes and
  match the column precision. Decide separately whether production's log timestamps should gain
  microseconds, and have staging follow whichever production keeps. Compare the two dumps again
  afterwards, and keep that comparison as a check run before any staging rehearsal.

  **Take the DDL grants away from the application accounts.** Validation stops a service from
  asking for DDL, but its account can still run it. Every application account holds `ALL
  PRIVILEGES` on its schema: `cedar_mssgng_usr@localhost` on `cedar_messaging` in each app host's
  MySQL, and `cedar_log_usr@<app host>` on that deployment's log schema on `cedr-prd-db-01`. The
  services need only `SELECT`, `INSERT`, `UPDATE` and `DELETE`, and no service code issues DDL. An
  account holding only those connects with `createDatabaseIfNotExist=true` and passes validation on
  MySQL 8.4 and MariaDB 11.4. A plain `CREATE DATABASE IF NOT EXISTS` is refused on MariaDB, but
  Connector/J checks for the database before creating it. Under the narrowed grant, a 3.0.5
  messaging server on staging logs its refused foreign-key `ALTER`s and starts normally.

  Once staging matches production, narrow one deployment at a time, staging first, and both of its
  accounts together. In the app
  host's MySQL, as root, revoke `ALL PRIVILEGES` on `cedar_messaging` from `cedar_mssgng_usr` and
  grant the four. In MariaDB on `cedr-prd-db-01`, as its administrator, do the same for
  `cedar_log_usr` at that deployment's app host, and leave the other deployment's account alone.
  Then restart messaging, monitor and worker, since an open connection keeps the privileges it
  had, and confirm their health and that log rows still arrive. Hand-run migrations keep using
  those two administrative accounts. A configuration regression then fails at startup rather than
  rebuilding a live table.

  **Widen it past the relational schemas.** Mongo's unique `@id` indexes and Neo4j's index and
  constraint declarations are the same kind of statement: something that has to be true of a store
  before the code depending on it runs. Each is written down twice today, in a container's
  first-boot script and in an admin-tool task a person runs, and neither copy is applied again once
  a store is up, so a changed definition reaches no existing installation. `cedarcli check stores`
  reports the artifact collections' indexes and the artifact server logs them at startup, which
  makes a gap visible but leaves the definition in two places the release does not own.

  Introduce one versioned, forward-only migration mechanism for each CEDAR-owned relational schema.
  `dropwizard-migrations` sits on the Dropwizard line `cedar-parent` already manages. Baseline
  existing installations, the hand-run log-capture SQL included, and make its immutable migrations
  part of the release. Run them once, under an administrative account and a migration lock, before
  applications start. Prefer
  expand/contract changes that remain compatible with the old and new binaries. Any large-table DDL
  must state the MySQL algorithm and lock behavior and must use an evaluated online-schema method or
  an explicit maintenance window rather than inheriting whatever Hibernate chooses.

  Put the policy in the build and release gates. A change to a persistence mapping, Hibernate schema
  setting or migration directory must carry the target database and table, generated or expected
  DDL, compatibility window, production row-count and size evidence, expected algorithm and locking,
  timing, execution order and recovery plan. CI should reject automatic DDL outside test resources
  and reject a persistence-model change with neither a migration nor an explicit no-schema-change
  declaration. `cedarcli release start` should refuse a train whose required migrations are absent or
  unverified, and the production deploy should record exactly which migration checksums it applied.

  Test upgrades rather than only installations: build the previous schema with representative data,
  apply every pending migration, start the new applications in validation mode, and prove the data
  remains readable. Rehearse large changes against a recent sanitized production copy or a table with
  equivalent size and indexes on the production MySQL version; a small staging table is not evidence
  that a table-copy operation is safe. Done when no production application credential can execute
  DDL, no application startup can request it, each owned schema has an auditable migration history,
  and both CI and the release controller enforce the migration contract.

- **14. Move the build and runtime to Java 21.** The stack is locked to Java 17 — the zsh profile pins it
  and the build enforces it. 21 is the next LTS and the natural target, but the lock exists for a
  reason: newer JDKs (23/25) crash Keycloak (`getSubject … security manager`) and OpenSearch will not
  start under them. So this is not a blind bump — verify Keycloak and OpenSearch run on 21 first, then
  move the toolchain, the profile pins, and the build enforcement together, gated on the end-to-end
  smoke. Low urgency while 17 is supported; parked at the end of the list for that reason.

  **Tighten the pins as part of it, because there are three of them and they disagree.** The estate
  pins Java in three places at three different strengths, and nothing compares them:

  - the **build JVM**, `[17,18)` in `cedar-parent`'s enforcer — major only;
  - **CI**, `distribution: temurin` with `java-version: "17"` — major only, so whatever 17 the
    runner has that week;
  - the **CEDAR runtime JRE**, `eclipse-temurin:17.0.20_8-jre-ubi9-minimal` — exact, to the build
    number, and the most precisely pinned thing in the estate;
  - **Keycloak's own JVM**, `dnf install java-17-openjdk-headless` in its image — major only, and a
    different vendor from everything else.

  So the thing that runs the servers is pinned harder than the thing that compiles them, which is
  backwards. Measured 2026-10-19: the build JVM on the development workstation is **Oracle
  17.0.14** against a runtime image on **Temurin 17.0.20_8** — a different vendor, six patches
  apart, and both are "17" as far as every check in the estate is concerned.

  Moving to 21 touches all four, so it is the natural moment to make them agree rather than merely
  move together: pin the enforcer and CI to the same exact version the runtime image ships, and give
  Keycloak's JVM the same treatment when its own upgrade lands. Maven is not part of this problem:
  repository builds use the wrapper, while container jar-fetch stages use a separately pinned Maven
  builder image that never enters the runtime.

- **15. Let the application-log consumer keep up, and give incomplete requests a way out.** The
  application log queue stops at a ceiling and counts what it sheds, as the
  [log queue runbook](LOG-QUEUE-RUNBOOK.md#4c--shed-messages) describes, so a busy period no longer
  grows Redis without limit. It loses log messages instead. On the native stack the worker drains
  about 2,450 messages a second, and the 50-user soak produces about twice that, so about half the
  messages are shed under that load. Old rows have a way out, in the prune job the log
  aggregation work brought with it, but it ships disabled.

  Each shed fragment also leaves its request incomplete for good. Live aggregation takes only rows
  that carry both filter timestamps, `requestTime` and `endTime`, and the prune deletes only
  aggregated rows. A request that lost its filter START or END therefore stays in `log_request`, and
  the hourly rollups never count it. The 2026-12-07 soak added 67,630 rows without `requestTime` and
  126,980 without `endTime`. The local store already held about 24,000 of each before that run, left
  by queue deletions during earlier testing and by the enqueue path's own drop when no Redis
  connection comes free.

  The database now holds the drain down. A batch of 200 messages takes a handful of statements, and
  most of the consumer's remaining time is the server maintaining indexes on every row it writes:
  eighteen declared on `log_request` and fourteen on `log_cypher`, on tables too large to keep them
  cached. Production pays about 7 ms for each statement on top of that.

  The message count is larger than the usual request-filter START, request-handler and request-filter
  END triplet, because `AbstractNeo4JProxy` also emits a `CYPHER_QUERY` message for every graph query.
  `CypherLogFilter` leaves out the two authentication lookups, which ran once per request and made up
  about one message in four, and keeps every other query, because the hourly rollups, the query
  catalog and the outlier tables read them. `CEDAR_LOG_CYPHER_EXCLUDED_METHODS` names the excluded
  methods.

  Deliver:

  - Establish a bounded replay horizon and receipt-retention policy before expiring durable log
    receipts. Inventory and reconcile pre-upgrade rollup discrepancies before enabling raw pruning;
    a missing receipt cannot prove whether an old message's database write already committed.
  - A rule for incomplete requests. A row still missing a filter timestamp once the replay horizon
    has passed can no longer be completed, so it is either aggregated as incomplete or deleted with
    its window, rather than kept for good.
  - A retention window chosen and turned on. `LogPruneJob` deletes aggregated rows past a window in
    bounded batches, defaulting to thirty days, and stays off behind `CEDAR_LOG_PRUNE_ENABLED`
    because deletion is the irreversible step. What remains is trusting the rollups enough to
    enable it, and saying which window each environment keeps.

  **Production database migration — a separate, explicitly controlled workstream.** Reducing the
  `log_request` index set is not an annotation cleanup and must not ride silently inside the consumer
  change. First inventory the physical production indexes with `SHOW INDEX`: the entity declares
  eighteen indexes as well as a unique constraint on `localRequestId`, and the actual structures can
  differ from the annotations after years of `hbm2ddl.auto=update`. Use the real `LogQueryDAO`,
  `LogExplorerDAO`, aggregation and prune queries with `EXPLAIN`; treat
  `sys.schema_unused_indexes` only as supporting evidence because its counters reset. Then prepare
  explicit forward and rollback DDL, establish the algorithm/lock behavior and disk headroom, and
  rehearse both directions against a production-sized copy. Deploy the index migration separately,
  during a named production window with a backup, observable progress, abort criteria and post-change
  query-plan and latency verification. Removing `@Index` annotations is not a migration, and no index
  is to be dropped merely because its name looks redundant.

  Done when the 50-user soak runs without shedding, incomplete requests leave the table under a stated
  rule, and each environment keeps a stated retention window. The item is not complete until any
  production index changes have also passed the separately staged migration and rollback procedure
  above; a green Java build is not evidence that a live-table DDL change is safe.

- **16. Ship INFO as the default log level, and bound what a log file can grow to.** **Production
  consequence:** diagnostic detail drops after rollout, so choose the size limits against production
  capacity before deploying. Nothing migrates.

  Eleven shipped `config.yml` files set `org.metadatacenter: DEBUG`, and the artifact server sets
  `org.metadatacenter.config: DEBUG` beside it. Every console appender takes `threshold: ALL`, and
  every file appender archives by day with no size limit: `maxFileSize` and `totalSizeCap` appear in
  no configuration in the estate. A busy day therefore writes one file that nothing bounds, and
  request-path DEBUG buys I/O that nobody reads. Archive depth already disagrees, measured
  2026-09-10: nine services keep `archivedFileCount: 30`, and messaging, monitor and worker keep
  5.

  Nothing connects these files to the Redis queue of item 15. `AppLogger` hands every message to
  `AppLoggerQueueService.enqueueEvent`, which pushes it to Redis without consulting a log level, so
  shipping INFO takes nothing off that queue and a ceiling on the queue takes nothing off these
  files. What bounds each differs as well: a queue is bounded by what its consumer can keep up with,
  a file by what the disk can hold.

  Ship INFO with an environment-controlled override for a service under investigation, put
  `maxFileSize` and `totalSizeCap` on every file appender, and use one retention policy across
  services rather than one per configuration file. Done when no shipped configuration sets DEBUG for
  a whole package, every file appender carries both limits, and the retention policy is recorded
  where the deployment is documented.

- **17. Choose the response timeouts from the durations the request log now carries, and give a
  user-facing call a deadline.** Outbound calls are bounded by what the call is: an interactive
  class for a hop to the next CEDAR service, a batch class for a job nobody waits on, and an
  external class for a registry CEDAR does not operate, each with its own three timeouts and pool,
  all of them configurable under `http:` in `cedar-main.yml`. What remains is the part that needed
  data rather than code.

  **Production's durations show the interactive timeouts are far larger than any hop needs.** Every
  response timeout in force is still the value the estate ran on before any of it was configurable.
  Each server logs access lines ending in `%D`, the duration in milliseconds, to
  `$CEDAR_HOME/log/<server>/access.log` and keeps 30 days. Production's logs for 1–7 December 2026,
  excluding healthchecks and the uptime monitor, give these durations:

  | Server | Requests | p99 | Max |
  |---|---|---|---|
  | Artifact | 20,171 | 21 ms | 1.4 s |
  | Repo | 6,552 | 75 ms | 166 ms |
  | User | 7,066 | 20 ms | 129 ms |
  | Messaging | 17,282 | 12 ms | 2.1 s |
  | Terminology | 22,660 | 1.1 s | 49 s |

  The artifact server was expected to be the outlier, since a large instance write with validation
  is the plausible slow case. Its slowest request in the week took 1.4 s, against the 20-second
  `servers.artifact.timeouts` that exists to take a measured value. Set that override and the
  interactive response timeout from these figures, with headroom. Then re-measure after a busier
  period. Production carries about 4,000 resource-server requests a day, which is too few large
  writes to establish the tail of the write path.

  **A hard user-facing bound needs a deadline rather than per-hop values.** Updating an artifact
  makes two proxied calls in series, and three when compensation runs, so the client's worst case is
  the sum of whatever each hop is allowed. Only a budget stamped on `CedarRequestContext` and
  decremented across the hops can say that the second call gets what is left of fifteen seconds.
  Worth doing when a response-time guarantee is promised, not before. The terminology server shows
  the case a per-hop value cannot bound. In the same week it took 20 s or more on 9 requests, nearly
  all `POST /bioportal/integrated-search`, and the slowest took 49 s before ending in a 503. That
  exceeds the 20-second external timeout, so those requests probably made more than one BioPortal
  call in series. The code has not been checked to confirm it.

  **That deadline is also what a lease-timeout retry is waiting for.** A GET repeats once on a
  connect failure or a connection closed before any response, and a PUT or DELETE carrying
  `If-Match` does the same; a response is never repeated, whatever its status, and neither is a
  response timeout. A lease timeout is the one answerless failure deliberately left un-repeated: the
  pool is saturated by definition, so an immediate repeat queues against the same full pool and
  doubles the wait the call site was promised. With a budget to come out of it becomes safe, and the
  rule can be revisited then.

  **Find why the resource server held searches for minutes until a restart.** From 8 November 2026,
  the oldest retained log, until the resource server restarted at 20:26 Pacific time on 3 December,
  an external monitor's `GET /search?resource_types=template&limit=1`, sent about every 5.7
  minutes, took 150–170 s on every request and returned 200. Its median rose from 154 s on 8
  November to 167 s on 3 December. Since the restart the same request takes about 220 ms. On 3
  December an Android webview's 21 `GET /search?q=*&limit=1` requests were each held 5.6 to 10 hours
  before a 500. Other searches in the period had a p50 of 30 ms and a p99 of 1 s. The steady rise
  suggests state accumulating in the server, which the restart cleared, but the cause is unknown.
  Watch that monitor's duration in the access log, and find what accumulates if it climbs again. The
  10-hour requests also show that nothing bounds a request arriving from outside, which a deadline
  would.

- **18. Take the dependency upgrades that need code changes.** The versions that could move without
  consequence have moved, or arrive through Renovate once they pass its fourteen-day release age.
  What stayed behind stayed deliberately, and it separates into work to do, versions that follow
  something else, and versions whose newest release is not a final.

  **The upgrades that need code or test changes.** Each of these is a change to make rather than a
  version to raise, which is why none of them rode along with a sweep.

  - **OWLAPI 4.5.16 to 5.5.1.** Ontology semantics, where a behavioural difference does not show up
    in a compile. The terminology ingest is the only remaining user. The caDSR tools and the search
    operations library dropped OWLAPI when the CDE import moved to the caDSR XML export and the
    legacy `CADSR-VS` catalog reader moved to XML streaming. Even 4.5.29, the newest release on the
    current line, is more than a patch. It replaces the Sesame 2.7.16, Semargl and
    `jsonld-java-sesame` parsers with RDF4J 3.7.7, and the ingest's `SourceOrder` installs its own
    copies of OWLAPI's RDF/XML, Turtle and OBO parsers and of Sesame's Turtle parser. It needs the
    same testing against ingested ontologies as the major. Renovate has a pull request open for
    4.5.29, and it stays unmerged until that testing is done. OWLAPI is also the only dependency
    that still brings jsonld-java into CEDAR, to the terminology ingest alone. The parent's
    jsonld-java entry and its HttpClient 4 caching pin stay until the move shows whether OWLAPI's
    new parsers still need them.
  - **Jedis 5.2.0 to 8.1.0.** Every release from 6.0 supports Redis 7.2 and later, so the deployed
    server can stay. The majors since 5.x removed deprecated APIs, and 7.0 also dropped
    `JedisSharding` and renamed the pipeline and transaction base classes. CEDAR uses only `Jedis`,
    `JedisPool`, `JedisPoolConfig` and two exception types, in ten main source files across the
    queue, logging, search, rate-limit and monitor code. On 2026-10-20 the four libraries holding
    them and the monitor server compiled against 8.0.2 unchanged, main and test sources alike. The
    embedded Redis the queue and quota suites start is 6.2, below what Jedis 6 and later
    support, so those suites stop being evidence for this change and the real-stack smoke against
    Redis 7.2 decides it.

  - **Apache POI 5.5.1 to 6.0.0.** The Java 17 minimum fits the estate, but removed APIs and
    changed formula-cell formatting defaults need the Excel and TSV renderers checked against
    representative workbooks before the major moves.

  **Versions that follow a locked server or framework.** Five sit here: the Neo4j driver 5.28.16 to
  6.5.0, MySQL Connector/J 9.7.0 to 26.10.0, the OpenSearch client 2.19.9 to 3.10.1, the Lucene pin
  9.12.3 to 10.6.1, and the Neo4j test harness 5.26.32 to 2026.11.0.
  The harness runs the Neo4j release the deployments run, and the 2026 line requires Java 21. The move
  would clear the one test-scope advisory left against the harness, a low-severity query-log escaping
  defect that only Neo4j 2026.01 fixes.
  Client libraries are free to move in general, but a driver crossing a major has to be proven
  against the pinned server it talks to, so these are sequenced behind item 12 rather than taken on
  their own. RESTEasy 6.2.21 to 7.0.7 needs a separate compatibility check against the Keycloak admin
  client; the Keycloak server rollout in item 5 does not require that framework move.

  HttpClient 5.7 and HttpCore 5.5.1 follow Dropwizard's Metrics. HttpClient 5.7 removed the
  `PoolingHttpClientConnectionManager` constructor that `metrics-httpclient5` 4.2.40 calls, so every
  Jersey client `dropwizard-client` builds fails with a `NoSuchMethodError`. The messaging server's
  suites showed it on 2026-12-16. The pair moves when a Metrics release is built against 5.7.

  Maven 3.9.16 to 3.10.0 is a sweep rather than a version. Each of the 26 repositories carries its
  own wrapper, so the move is one change across all of them, gated on the full build and a train
  dry run and made just after a release.

  The CI workflows of six repositories still install `libssl1.1` before their embedded Mongo
  suites. The suites now run MongoDB 8.0 through Flapdoodle 5.0.0, so a CI run without that step
  shows whether the runners still need it.

  Logback 1.6 belongs here rather than among the upgrades to make. SLF4J does not hold it back,
  since the newest 1.6 release, 1.6.8, builds against slf4j 2.0.19 and the estate carries 2.0.20.
  Dropwizard holds it back. Raising logback to 1.6 fails before a test runs —
  `LogbackAccessRequestLayout` reads
  `DEFAULT_CONVERTER_MAP`, which logback 1.6 removed, so every Dropwizard-booting suite dies in a
  class initializer. `mvn test -Dlogback.version=1.6.3` in a server module reproduces it, and an
  enforcer rule in `cedar-parent` now fails the build there rather than inside a test JVM, where
  the error names a logback-access class for a field that lives in logback-classic.

  Upstream now calls the 1.5 line legacy. Track the fixes arriving on 1.6 while resolving the
  Dropwizard API incompatibility; raising the version ceiling alone does not resolve it.
  logback-access is held by its own builds rather than by that rule. Its 2.0.13 release is the last
  built against logback-core 1.5, and 2.0.14 is the first built against 1.6. Both wait on Dropwizard
  shipping a line built against 1.6.

  Dropwizard also holds the Jakarta EE 11 generation. Hibernate 6.6.59 to 7.4.17 and Jersey 3.1.12
  to 4.0.3 have finals, as do the Jakarta Persistence 3.2.0, Servlet 6.1.0, Validation 3.1.1,
  RESTful Web Services 4.0.0 and Annotations 3.0.0 APIs, against the 3.1.0, 6.0.0, 3.0.2, 3.1.0 and
  2.1.1 the parent manages. Dropwizard 5.0.2 pins the Jakarta EE 10 line of every one of them, so
  they move together when Dropwizard ships a line built on EE 11. Raising one alone would put two
  generations on one classpath.

  **Versions that follow whatever pulls them in.** The transitive block exists so that every module
  resolves one version of an artifact nothing here depends on directly, which makes these three
  nobody's choice to raise: HK2 locator 3.0.6 to 4.0.3, which follows Jersey; protobuf-java 4.31.1
  to 4.36.2, which follows Connector/J, the newer of its two users; and Reactor Core 3.7.19 to 3.9.0, which follows OpenSearch with the Lucene pin.
  Each moves to the version its owner's POM names when that owner moves. Raising one on its own
  would pin a version its owner does not expect, and the Renovate config offers none of them.

  Netty, 4.1.142 to 4.2.22, is held for a different reason. The Neo4j driver 5.28.16 is built
  against Netty 4.2.22, and the 4.1 pin exists for neo4j-harness 5.26.32, which declares 4.1.138 and
  runs its embedded Bolt server on it. A test dependency therefore sets the Netty every production
  server runs the driver on. Ending the hold needs the harness proved on 4.2, or replaced as the
  parent POM's harness note anticipates.

  **Versions whose newest release is not a final.** These have no final to move to: HttpClient
  5.7-beta1, SLF4J 2.1.0-alpha1, Log4j 3.0.0-beta3, Angus Activation 2.1.0-M1, and the Jakarta
  activation and XML binding milestones. The old javax jaxb-api's only newer version is a 2018 build
  that was never finalized, so it stays too. HttpCore 5.5 is a final, but it waits with HttpClient:
  HttpClient 5.6 is built against HttpCore 5.4, and 5.7 is the first line built against 5.5.

  Read that list with suspicion, because the report it came from hides releases.
  `versions:display-property-updates` names only the newest version an artifact has, so a
  pre-release at the head conceals every stable release behind it. Seven Maven plugins sat in this
  group behind 4.0.0 betas, and Site behind a milestone, until each was checked against the
  published metadata and turned out to have a current stable release — which is how the compiler
  plugin reached 3.16.0 from a 2018 build, and Site 3.22.0. Every version this item names was
  rechecked against the published metadata on 2026-11-10, with pre-releases set aside. Read an
  artifact's `maven-metadata.xml`, or `versions:display-plugin-updates`, which reports the newest
  release a given Maven version can actually use, before concluding that something cannot move.

  Verifying any of this locally is unreliable, and the cause is worth knowing before an upgrade is
  blamed for it. Some suites depend on timing under load, several of them in the resource server.
  Each shows up in one full run and not the next, which makes an unrelated version look guilty.
  Prefer the suites of the modules a change actually touches, and treat a single red full build as
  a question rather than an answer.

  Done when each upgrade above has either landed or been recorded as refused with its reason, and
  the estate no longer carries a dependency held back only because nobody looked at it.

- **19. Resolve the remaining production artifact defects, review semantic migrations, and decide
  what happens to existing instances when a draft template changes.**
  Classify the remaining invalid instances by their actual schema declarations, then repair only
  transformations whose meaning is established. A missing `@id` in a controlled-term field is a
  missing entered term, not an element identity to mint. Multiple populated occurrences cannot be
  reduced to one without a decision. Empty representations and populated data need separate rules,
  each with a narrow invariant and validation of the complete candidate.

  Refresh the broader retained 561-instance/211-template inventory against current stored templates
  before reporting a current total. Distinguish instance defects from noncanonical declarations against
  Java's model. Reconcile any TypeScript disagreement with Java and preserve entered information
  when a stored representation must migrate; check every dependent instance before changing a
  template declaration.

  These counts cover the flagged subset, not the corpus. An instance clean on both axes at the last
  full walk is not in them, and neither is anything created since.

  **Decide what happens to the 467 documents no workspace entry reaches.** Comparing every graph
  artifact with Mongo on 2026-12-09 found 467 current documents with no graph node: 69 templates,
  306 elements, 84 fields and 8 instances, none with a revision history. No user can open them, and search never lists them. They
  span 2016 to June 2026, with 286 elements and fields from 2022, and 15 changed since 2024, so
  whatever leaves them may still happen. Find which write path leaves a document without its node
  before deciding whether to attach them to their owners' workspaces or remove them. Both lists and
  the read-only queries that produced them are under
  `$CEDAR_HOME/.cedar/audits/2026-12-09-graph-mongo-reconciliation/`.

  **Preserve dependent instances when normalizing twelve draft templates.** Reading these templates
  is supported; canonical rewriting can still strengthen their constraints. Nine leave a
  container's `@context` open to further IRIs without an attribute-value child, which
  `settle-context-openness` closes. Three leave children out of `required`, which
  `complete-child-required` lists as both writers do. A template is closed only when no instance
  becomes invalid or gains an error, and in each of the twelve some instance would. In the nine,
  every blocking instance holds entered values under names the template no longer declares, and 60
  of them are among the 93 instances a re-save of their template would invalidate. Each owner decides whether to declare those fields,
  which `declare-instance-field` can do from a reviewed plan, or to move or drop the values. In the
  three, the blocking instances are already invalid for other reasons and lack the children the
  closure would require. Production refuses to store an invalid instance, so they cannot be
  completed until their owners fix the other errors. Do not delete values or mappings, invent
  declarations or infer renames to make a template closable. All twelve are drafts. Each blocking
  instance and the errors closing would add are under
  `$CEDAR_HOME/.cedar/repairs/2026-10-26-close-templates/`.

  | Template | Shape | Instances | Would turn invalid | Already invalid, would gain errors |
  | --- | --- | ---: | ---: | ---: |
  | Nigeria HMIS Out-Patient Register (`f41c7e34…`) | open `@context` | 39 | 39 | 0 |
  | email message template (`72c8818b…`) | open `@context` | 12 | 8 | 4 |
  | message template (`707d3573…`) | open `@context` | 112 | 5 | 0 |
  | test2 (`f2050007…`) | open `@context` | 36 | 3 | 0 |
  | Template dementia care (`60977e4d…`) | open `@context` | 4 | 1 | 1 |
  | RNASeq (`0c1d3813…`) | open `@context` | 1 | 1 | 0 |
  | HLINK Metada (Social/Behavioral Sciences) (`14e11f2b…`) | open `@context` | 2 | 1 | 0 |
  | ROSS_TEST_TEMPLATE (`537589f6…`) | open `@context` | 3 | 1 | 0 |
  | Electrophysiology Metadata (`7258beb9…`) | open `@context` | 1 | 1 | 0 |
  | Expression (`ef0c9760…`) | children missing from `required` | 16 | 0 | 14 |
  | Cell (`4531fee7…`) | children missing from `required` | 893 | 0 | 4 |
  | SWATH-DIA Experimental Specifications (`f9b77a2e…`) | children missing from `required` | 7 | 0 | 3 |

  Require property IRIs for ordinary child fields and elements in both Java and TypeScript JSON
  and YAML readers. First complete [MCP property-IRI authoring](./MCP-ROADMAP.md#property-iri-authoring)
  so exchange artifacts have their mappings before another tool reads them, and recheck production
  coverage before enabling enforcement. Keep static fields and attribute-value groups exempt;
  actual dynamic attributes carry their IRIs in instance contexts. Prove authoring, cross-library
  round trips and repository creation together.

  Classify source-to-output normalizations and losses before asserting preservation. Pairwise
  converter agreement is insufficient: compare each result with its stored source as well. Preserve
  every array's order, check generated JSON key order separately from JSON content, and require
  byte-identical YAML. Turn each further proven library defect into a regression fixture. Keep this
  audit GET-only and distinguish key-visible search coverage from authoritative store/index parity.
  The retained corpus, per-artifact evidence and full issue list are under
  `$CEDAR_HOME/.cedar/audits/2026-09-25-schema-matrix-rerun/`; the
  [backend runbook](./BACKEND-RUNBOOK.md#comparing-both-schema-libraries-over-the-full-stored-corpus)
  describes how to resume and recheck it after a library change.

  **Resolve the remaining production instance sources and pipeline findings.** The retained
  findings and checked repairs leave 27 affected instances under the latest libraries.
  Consistent reader rejection of an invalid source still requires a source repair.

  | Remaining issue | Instances |
  | --- | ---: |
  | Stored multiple-datatype literals; narrow repairs blocked by other template errors | 3 |
  | Stored mixed `@id`/`@value` fields | 5 |
  | Malformed/empty stored URI is the first Java rejection | 10 |
  | Malformed annotation objects | 7 |
  | Numeric JSON literals | 2 |

  Verify Unicode field-IRI support in remaining browser/editor consumers. Resolve the production
  terminology HTTP 403 access restriction before claiming live lookup compatibility. Preserve
  Unicode term identifiers verbatim; percent-encoded spellings and different vocabulary versions
  are not interchangeable. Library and production migration evidence is under
  `$CEDAR_HOME/.cedar/repairs/2026-09-26-unicode-iri-library/` and
  `$CEDAR_HOME/.cedar/repairs/2026-09-27-repeatable-source-hyperlink/`.

  Reconcile the remaining library behavior without silently discarding data.
  Thirteen instances have narrow source corrections prepared but still fail validation for other
  reasons; resolve those blockers before writing. Preserve conflicting populated values and ambiguous
  URI spellings until the intended replacement is established. The GeoExposure CASTNET link fields
  can lose their exact duplicate `@value`, but unrelated template errors block the complete write.
  Plans, validation errors, backups and readbacks are under
  `$CEDAR_HOME/.cedar/repairs/2026-09-25-instance-values/REPORT.md`.
  All seven remaining malformed-annotation instances retain other validation defects. Recheck
  their narrow proposals after those blockers are resolved. Retained proposals and conversion
  evidence are in `$CEDAR_HOME/.cedar/repairs/2026-09-26-annotation-instance-cleanup/`.

  Obtain the actual codebook and measurement-scale URLs for CA-CORD
  `1835f14f-1894-4f41-ae0f-df2507b2ae02`. Both fields remain empty despite the template's
  `requiredValue: true` authoring constraints. This is a missing-content follow-up, separate from
  the remaining pipeline failures; do not invent URLs to satisfy the authoring requirement.

  Investigate already-invalid sources without a pipeline
  discrepancy separately from library disagreements. Revalidate against actual templates before
  any source repair. Retained replay evidence is under
  `$CEDAR_HOME/.cedar/audits/2026-09-25-instance-strict-shapes-replay/`; the
  [instance pipeline runbook](./BACKEND-RUNBOOK.md#full-production-instance-matrix) describes coverage.

  **Prioritize the largest remaining groups.** These retained measurements need a fresh check
  before planning more repairs; they are not a current census. Repeated names identify distinct
  templates; ID prefixes distinguish them.

  | Template | Invalid instances |
  | --- | ---: |
  | Migrant-Interviews (`ad459f36…`) | 34 |
  | LINCS DSGC Dataset Submission (`70b010f2…`) | 26 |
  | Adverse Events V2 | 25 |
  | VODAN-COVID-Migrants-Tunisia (`1988902f…`) | 22 |
  | causal pathway | 21 |
  | PGHD_BP_template | 15 |
  | Expression | 14 |
  | LINCS DSGC Dataset Submission (`f4034b6f…`) | 11 |
  | GeoExposure_Data_1.5.1_Template (`ce1436c0…`) | 11 |
  | MyFirstTemplate | 10 |
  | Updated week X | 8 |
  | UPDATED HEAL Study Core Metadata (`a91e12b0…`) | 8 |
  | MiAIRR V1.1.0 | 7 |
  | Human Cognitive Neuroscience Data | 7 |
  | Citation | 7 |
  | COVID Project Content | 6 |
  | COVID-19_Project-Admin_V4 (`337cb6f3…`) | 6 |
  | File Metadata | 6 |

  Another 190 templates carry 1–4 invalid instances each, 286 between them: 131 have one, 34 have
  two, 13 have three, and 12 have four. These groups include *Cell*, with four remaining instances:
  resolve ontology assertions in the text-only `Reporter_type`/`Mod_type` fields and the undeclared,
  malformed `Publication_title` structure without discarding populated data.

  **Resolve MiAIRR V1.1.0's legacy representations.** Seven of its instances are invalid. Review old BioSample field names and property mappings,
  ontology-valued `Sex` against its text declaration, release dates containing `NA`, and unexplained
  numeric strings or URI-shaped values in text fields. Matching property IRIs support several
  renames; `Cell Processing Protocol` → `Processing Protocol` and `Related Subjects` →
  `Relation to Other Subjects` also change the predicate and need a semantic decision. Do not infer
  meanings for numbered values or treat `NA` as empty without an applicable owner decision.

  **Reconcile previous semantic changes with the saved bodies and recorded decisions.** Review
  removed fields against the assertions still present, not merely equal literal values; the property
  IRI matters. Review historical context alignment as a semantic migration. Use the existing
  preimages to recover a proven lost value into its established destination, preserving subsequent
  edits. Where the template no longer declares a destination, obtain a schema decision rather than
  inventing a field, moving the value to an unrelated equal-valued field, or replacing the entire
  artifact with an old body. The `SCAA_posneg` values removed from the *Updated week X* template
  need this decision. Recorded mappings to null must remain distinguishable from heuristic renames.

  **Regenerate the decision sheet under the conservative rules.** Similar spelling and shared values
  can suggest a pairing but cannot settle it. `ops/repairs/rename_sheet.py` must present unconfirmed
  proposals for review, and a many-to-one mapping must resolve competing populated values explicitly.
  Keep named exceptions for cases where the historical template or an owner's meaning cannot be
  recovered. The rules and current measured scope are in the backend runbook's production repair
  section; old residual counts and inferred mappings are not a fresh inventory.

  **Rerun the full inventory before claiming a corpus-wide result.** Targeted revalidation measures
  the reviewed IDs only. Include creations and edits since the last complete walk. Record validator, script and template
  inputs so a verdict is reproducible.

  **The schema artifacts that remain cannot be repaired, only decided.** The last full
  template and element audit, 2026-09-12, left 8 templates and 1 element invalid. They are
  structurally broken rather than drifted: a child inside `properties` is missing `@type`, `title`,
  `_ui`, `_valueConstraints`, `schema:schemaVersion` and its provenance members outright, which no
  field-preserving repair can synthesize without inventing content. A separate seven templates are
  refused by the server with `doiCanNotBeAltered`, and they carry what is left of the title,
  model-version and object-shape findings. Decide what each group gets: a repair path that does not
  go through the ordinary update, an owner's edit, or a recorded exception. The enforcement below
  waits on that answer, because those artifacts are why three classes cannot reach zero by repair.

  **Find templates that demand instance shapes the editors cannot produce.** Decide whether the
  element meta-schema should restrict the remaining entries of `required` after its first two tuple
  entries, so an element occurrence cannot demand root-instance provenance or `schema:isBasedOn`.

  Two further demands of this kind are measured only where they turned up, and each wants a
  corpus-wide count before a rule. A static field can carry a `required` naming `_content`, which no
  static field declares; `canonicalise-field-required` clears it, but production has never been
  counted for it, because the condition that names targets looks for a value or an address rather
  than for whatever a static field was given. Separately, a literal field can carry a vocabulary
  constraint: the constraint calls for a term while the field declares `@value`, so the two halves
  of the field disagree about what an instance may hold. Production has not been counted for the
  fields of this shape that require nothing. Settling one means choosing which half is wrong, and
  rewriting `properties` invalidates any instance already holding the other shape, so neither is a
  repair a lookup answers. `apply-canonical-term-fields` writes a field as the controlled-term field
  the libraries read it as, where no instance holds a literal.

  **Require every literal field's value.** `literal-field-meta-schema.json` lets a literal field omit
  `required`, so an instance of the field may leave its value out. It requires the field's
  `properties` to declare `@value` or `@id`, so a literal field that declares only `@id` gives an
  instance no slot for a literal value. Both libraries write `["@value"]`, adding `@type` for a
  numeric or temporal field, and restore the list when they read a field without it.
  The walk of 2026-09-29 found 77,006 literal fields without the list, and the
  `complete-literal-required` repair writes it wherever a field is unambiguously literal. Tighten the
  meta-schema to demand both the list and the `@value` slot of every literal field once three things
  hold:

  - Each remaining field has a decision. Two templates cannot take the list without invalidating
    instances that omit a value: in one, 72 of 893 instances leave `@value` out, and in the other, 3
    of 7 omit `@type` in a numeric field. Two csv2caDSR fields, HR Pos and race_id, declare both
    `@value` and `@id` in nine export templates, and their instances hold both. HR Pos lists only a
    "Negative" term, so 528 of its 888 values are literal codes, and 8 of race_id's values are codes
    with no term.
  - The validator sends a controlled-term field to the IRI meta-schema. `CedarValidator.isIRIField`
    chooses by `_ui.inputType` alone, and a controlled-term field is a `textfield`, so today it is
    checked against the literal meta-schema. That meta-schema therefore admits `@id` beside `@value`,
    and it cannot demand `@value` without refusing every canonical controlled-term field. Three
    changes settle it. `isIRIField` adopts the rule `cedar-artifact-library` reads fields by: a
    `textfield` carrying an ontology, value-set, class or branch constraint, or declaring `@id` and
    not `@value`, is a controlled-term field. `iri-field-meta-schema.json` accepts `textfield`, since
    its input-type enum names only `link` and the `ext-*` types. And before the changed validator
    ships, a validation audit run with it finds the stored controlled-term fields the IRI meta-schema
    refuses: HR Pos and race_id among them, and any legacy shape the literal meta-schema has let
    through. The literal meta-schema can then drop `@id` from the slots it admits.
  - The writers that still omit the list produce it. A generator of openMINDS-derived templates and
    elements wrote 67 affected artifacts in 2025 and 2026, and the RADx CSV2CEDAR generator was still
    in use in 2025. Neither lives in the estate, so their maintainers have to change them.

  The tightening is done when `cedar-model-validation-library` refuses, as a standalone field, as a
  field in an element and as a field in a template, both a literal field without the `required` list
  and a literal field that declares `@id` in place of `@value`, with a test of each of the six cases
  that fails against today's meta-schemas. The library's suite holds none of them now: the three tests
  of a field without its `@value` slot pass because the fixture they alter declares no `@id`, and the
  three of a field without its `required` list were deleted while the list stays optional. A
  controlled-term field must still pass at each of the three positions, under the IRI meta-schema.

  **Make the model version explicit.** Decide what an artifact carrying no `schema:schemaVersion`
  gets, should one appear. The deployed population has never forced the question and the readers
  now refuse a stale version and an absent one alike, so the case arises only for an artifact
  written outside them. A version cannot be stamped on faith, because `schema:schemaVersion` asserts that the
  artifact conforms to the model it names, so writing the current version into an artifact that
  does not conform replaces a detectable defect with an undetectable one. Write it only where the
  artifact already satisfies the current model, and report the remainder for a scoped repair.

  **Make terminology sources explicit.** A controlled-term constraint may name the system serving its
  vocabulary, and both model libraries read an absent `sourceSystem` as BioPortal —
  [the value-constraint shape](TERMINOLOGY-ROADMAP.md#6-the-value-constraint-shape) defines the field
  and that default. The default is correct for production today, because every deployed constraint
  resolves through BioPortal. It stops being correct as soon as the versioned terminology store
  serves a second system: a constraint authored before the field existed and one that deliberately
  names BioPortal are then indistinguishable, while routing has to honour the rule that a
  non-BioPortal source is never proxied to BioPortal. Writing the default explicitly while it still
  holds turns silence into evidence, so afterwards a constraint carrying no `sourceSystem` marks an
  artifact the sweep never reached. Measured 2026-09-12 across templates and elements, 4,039
  artifacts carry 28,046 such constraints; the 2026-09-08 corpus audit, standalone fields included,
  counted 72,393 over 46,937 artifacts.

  The same entries hold two more noncanonical values, measured across the seven GDMT templates on
  2026-09-24 and unmeasured beyond them: 43 of 57 constraint entries record `source` as a
  `bioportal.bioontology.org` browse URL rather than the display string, and 50 give `name` the
  acronym again instead of the term's label. Both are this item's business rather than a repair of
  their own, and a rule for either wants the corpus-wide count first.

  The serving system cannot be derived from the term IRI, which is the tempting shortcut and a wrong
  one. The 51 HuBMAP assay templates carry 504 branch constraints whose targets sit under
  `https://purl.humanatlas.io/vocab/hravs#`, and every one of them resolves through BioPortal, which
  serves that vocabulary as HuBMAP Research Attributes Value Set under the acronym HRAVS. The
  acronym, paired with a system, is what addresses a source. So the rule writes `BioPortal` where the
  constraint's acronym resolves in BioPortal, and reports the remainder for review instead of
  guessing.

  Add it to `cedar_artifact_patch.py` as its own rule, under that tool's existing discipline: report
  by default, write only under `--apply`, no change when rerun, refuse any constraint whose system it
  cannot establish. It needs no library change, since both model libraries already read the field and
  write it whenever a constraint carries one, so a patched artifact round-trips through the strict
  readers unchanged. Keep the scope to this one field. The canonical ontology identity (`iri`,
  `sourceIri` in YAML) is absent from 3,973 artifacts over 27,485 constraints and needs the
  terminology catalogue rather than a string rule, and the free-text `source` display string is
  separately noncanonical — 497 of those 504 HuBMAP branch constraints record `"undefined (HRAVS)"`
  where BioPortal has the real name — so each wants a rule of its own rather than a ride on this one.
  Background work with no deadline of its own. Its value lands at the terminology cutover, which
  means it has to be finished before a second source system is served, not before anything else.

  **Resolve the remaining CCP and HEAL instance properties.** Five instances of *CCP Digital
  Object* (`62c8b5f2…`) and eight of *UPDATED HEAL Study Core Metadata* (`a91e12b0…`) remain
  invalid in the flagged subset. Review populated undeclared fields, cardinality and conflicting
  context predicates individually. A dynamic attribute member remains meaningful when a group
  names it, even if its value is null; deleting it is not a substitute for reconciling the group
  declaration with the canonical model. Revalidate after each repair because an earlier failure
  can hide another defect.


  **Decide what seven pasted constraints were meant to constrain.** Seven templates constrain a
  `mimeType` field to the whole of the GDMT vocabulary, because someone pasted a BioPortal browse
  URL into the entry. The address is repaired and confirmed against BioPortal, but the URL's
  `conceptid` names one class in that ontology, `https://w3id.org/gdmt/MIMEType`, so the author may
  have meant a single class rather than every term GDMT serves. Changing an `ontologies` entry into
  a `classes` entry narrows what an instance may say, which is a decision about the template's
  meaning and not one a lookup answers. Ask the owner, or record that constraining to the whole
  ontology is intended.

  **Decide what happens to existing instances when a draft template changes.** An instance
  names its template by identifier rather than by version, and is validated against whatever that
  template says now. A template's schema lists every child in its top-level `required` and sets
  `additionalProperties` to false, so most edits to a draft invalidate the instances already stored
  against it. Adding a field leaves every instance without a property it now requires. Removing or
  renaming one leaves every instance carrying a key the template rejects. Published templates are
  frozen, and Update Bubbling refuses a published target, so only drafts are affected. Nothing
  decides today what should happen to those instances, and nothing tells the author.

  A save with no edit can have the same effect on a template stored in an older shape, because the
  library writes it as the current model renders it. Every numeric and temporal value must then
  state `@type`, every child is required, a container left open without an attribute-value child is
  closed, and `@context` admits only terms for declared children. Instances on 12 production
  templates still depend on the older shape, 93 in all. 91 hold entered values under names their
  template does not declare, which its legacy open schema admits and the written template rejects.
  None of the names resembles a renamed field, so each owner decides whether to declare the fields,
  which `declare-instance-field` can do from a reviewed plan. The other 2 keep a context term
  because a value in them spells the term's name. Saving any of the 12 templates, even unchanged,
  invalidates these instances, and without an impact check in authoring nothing tells the author.

  **Choose a policy for each kind of edit.** Three answers are available, and different edits may
  deserve different ones:
  - **Warn only.** The author sees which instances the edit invalidates and saves anyway.
  - **Migrate dependents.** An added field is mechanical to supply: an empty entry, `{"@value":
    null}` for a literal or `{}` for an IRI, and the child's `@context` mapping. The server or a
    repair job can write it on save. A removal or rename is not mechanical, because the instance
    holds data under the old key; `ops/repairs/rename_sheet.py` drafts mappings for an owner to
    confirm, and without one only a warning is honest.
  - **Complete on read.** Accept that stored instances lag their template, and have every reader
    and editor complete an instance against its current template. The server already completes a
    YAML instance against its template before a write.

  **Build the impact check into authoring.** Every policy needs to know which instances an edit
  affects. `ops/artifacts/cedar_template_impact.py` makes that comparison GET-only, under the exact body a
  save would store, including save-time normalization. Choose warning versus blocking, and define
  what to do for unreadable dependencies, a template changed during the check, large populations and
  instances the caller cannot see. A permission-scoped result cannot certify the whole dependent
  population; an incomplete check must not mean “no impact.” Surface the affected instance
  identifiers and validation errors without treating already-invalid instances as damage done by
  this edit.

  **Keep the save-time changes that remain, and say why.** Ordinary saves supply identifiers that
  authoring clients ask for, discard unfinished editor state and maintain derived metadata. Removing
  any of them needs a replacement contract for clients rather than treatment as a legacy repair.
  The changes that remain are these:

  | Remaining behavior | Why it remains |
  | --- | --- |
  | Mint missing element-instance IDs and property IRIs | Clients rely on the repository to assign stable identities when an occurrence ID is absent/null or a property mapping is absent; existing identifiers remain unchanged. |
  | Remove blank unnamed attribute rows | These rows represent unfinished editor input and cannot name a stored property. |
  | Prune unused repository-generated attribute context mappings | Deleting an attribute can leave its generated mapping behind; template-declared mappings and author-supplied vocabulary IRIs must remain. |
  | Derive schema `title` and `description` from the artifact name | Renames must keep generated schema metadata consistent while preserving generator attribution. |
  | Add ordinary child mappings to `@context.required` | The save path follows the canonical renderer's declaration. It invalidates instances on its own only where a legacy template never declared a child it already requires. |

  Verbatim writes bypass these changes and remain strictly validated.

  **Possible approach: update eligible artifacts through the canonical Java model.** For artifacts
  whose meaning can be preserved, consider reading them with `cedar-artifact-library` and writing
  its canonical rendering back to the store. This could normalize contexts, complete empty fields
  and align stored representations with the Java/TypeScript libraries. Treat it as an optional
  update strategy within this repair work, not a commitment to rewrite the entire corpus or a
  prerequisite for narrow repairs such as supplying missing context mappings.

  Evaluate the approach with a dry run against fresh sources. Compare each rendering with its
  source, classify every difference and fix any library loss before selecting artifacts for a
  rewrite. Cross-library agreement does not prove preservation. Use RDF-graph equivalence where
  applicable, together with explicit checks of schema constraints, field and array order, labels,
  language tags, identifiers, provenance and other content that RDF equality alone may not protect.
  Validate each complete candidate against its actual template or meta-schema and check dependent
  instances before changing a schema. Artifacts requiring an owner's semantic decision stay out
  of the automatic rewrite population.

  If the evidence supports canonical updates, approve the permitted difference categories and
  proceed in bounded batches through `repairs/cedar_artifact_repair.py`, using conditional verbatim
  writes, saved preimages and exact readbacks. Refresh the scope and operational cost first: a full
  corpus rewrite would involve roughly 300,000 writes, each with a new revision and indexing work.
  Record exceptions explicitly and retain targeted transforms wherever their narrower invariant
  provides a clearer preservation guarantee.

  Done when every enumerable artifact is valid or recorded as a named exception, the rename sheet is
  answered or explicitly abandoned for its tail, no constraint lacks a `sourceSystem` the sweep could
  have written, each kind of draft-template edit has a stated policy for the instances it affects,
  and an author sees that effect before the save lands.

- **20. Withdraw the first-generation terminology routes when the legacy Template Editor retires.**
  **Production consequence:** none while the routes stay. Withdrawing them breaks any caller still on
  them, so it waits for the editor's retirement and for the anonymous search caller to be known.

  The terminology server carries two generations of API. `GET /bioportal/search` overlaps
  `POST /search`, `GET /bioportal/property-search` overlaps `POST /properties/search`, and
  `/bioportal/ontologies/{o}/properties/*` overlaps `/properties`, `/properties/hierarchy` and
  `/properties/roots`. The legacy Template Editor is the only CEDAR client of the first-generation
  routes. Its controlled-term search, autocomplete and property browser use them. That editor will be
  retired, so it is not moved onto the newer routes. Those read only the local versioned store, which
  on 2026-11-24 lacked 141 BioPortal ontologies, CADSR-VS and CEDAR's provisional content, so moving
  the editor would also lose results its users get today.

  The change that retires the editor deletes the first-generation search and property routes.
  Identify the other caller before withdrawal: production answered at least 3,700 anonymous
  `GET /bioportal/search` calls between July and November 2026, while the editor always sends a
  credential. Use the request log to establish which embedding host depends on that route.
  Item 8 keeps it anonymous for embedding hosts, so any successor must answer those callers on
  the same terms.

  Done when the anonymous caller is known and migrated, and the first-generation search and
  property routes are gone with the editor.

- **21. Extend automated verification with upgrade rehearsals, adversarial API fuzzing, real-stack
  fault injection, and property coverage.** **Production consequence:** none
  at runtime. These checks target the remaining bug classes that empty-volume smoke, read-only
  fuzzing, and ordinary unit/integration suites do not reach.

  - **In-place upgrade and migration rehearsal.** Every hosted Docker smoke run boots from empty
    volumes, and embedded persistence does not exercise real-engine migrations. Add an automated
    Docker rehearsal (pre-release or scheduled) that boots release *N-1*, seeds representative
    state (users, groups, folders, templates, instances, shares, categories and version chains),
    upgrades containers in place to *N* while preserving volumes, applies real-engine DDL/index
    migrations, and verifies existing data alongside `cedarcli test e2e`.
  - **Stateful mutation fuzzing and adversarial security checks.** The nightly Docker Schemathesis
    pass currently exercises read-only methods (`GET`/`HEAD`/`OPTIONS`) as a single user. Extend
    ephemeral-stack verification with a `--include-mutations` Schemathesis pass (safe because the
    containers are discarded afterward), a cross-tenant BOLA/IDOR replay check (mint identifiers as
    one user and replay every route as a second user and anonymously), and an OWASP ZAP baseline
    against the NGINX and frontend routes for security headers, CSP and path-normalization edge
    cases.
  - **Real-stack fault injection.** In-process forced-interleaving tests and search `--maintenance`
    do not test real multi-container outages. Add a lightweight fault-injection script on the
    ephemeral Docker stack (`docker pause` / `docker kill` against dependencies such as
    `artifact-server` or `opensearch` for 5–10 seconds during live writes and deletes) that resumes
    the dependency and asserts outbox relays converge with zero Neo4j/Mongo split-brain or stuck
    jobs.
  - **Java property tests.** Add seeded shrinking property tests (`CEDAR_FUZZ_SEED` /
    `CEDAR_FUZZ_RUNS`) for `cedar-artifact-library` JSON/YAML round-trip invariants; evaluate
    `jqwik` for JUnit 6 once item 14 moves the build to Java 21.

  Done when each adopted check runs reproducibly against disposable environments or CI without
  bloating ordinary inner-loop builds, and its entry point is recorded in
  [TESTING-RUNBOOK.md](./TESTING-RUNBOOK.md).

## Shared artifact provenance

- **22. Define a common RDF-based provenance model for all CEDAR artifacts.** Use one JSON-LD
  context and a shared set of rules for templates, elements, fields, value constraints and
  metadata instances. Preserve the PAV and OSLC record of who created or updated each revision.
  Record scientific authorship, editing, curation, review, endorsement and publication separately.
  An importer may create a CEDAR revision on behalf of a research group without being its author.

  Represent people, organizations and research resources as typed RDF nodes. Use ORCID iDs for
  people, ROR IDs for research organizations and RRIDs for registered resources such as software
  and core facilities. Store persistent IRIs as `@id`, with explicit `@type`, display names and
  affiliation links. Support registry lookup and identifier validation. Allow named contributors
  without a registry ID and preserve recorded identities when a resolver is offline.

  Use Schema.org for people and organizations, Dublin Core Terms for sources and rights, and
  PROV-O for activities, participants and their roles. Link each import, transformation, review
  or approval to the affected revision, its inputs, the tools used and the date. Support CRediT
  roles where applicable, DOI links to evidence, license IRIs, purpose, review and approval dates
  and periods of applicability. Keep identifiers for participants and inputs distinct from the
  artifact's own identifiers.

  Done when shared fixtures for every artifact kind round-trip through JSON-LD and YAML in Java
  and TypeScript with the same RDF meaning and validation verdict. Include a revision imported by
  one account, authored by an ORCID-identified researcher affiliated with a ROR organization and
  generated using RRID-identified software. Verify that export preserves each role and link and
  that existing artifacts remain readable without new provenance assertions.

### Value constraint example in YAML and JSON-LD

Group scientific provenance under `provenance` in YAML and `_provenance` in JSON-LD. Keep
repository-managed creation and modification fields at the root. Make the group optional on
every artifact type and keep it outside the rules that determine which values a field accepts.

Use [JSON-LD 1.1 property nesting](https://www.w3.org/TR/json-ld11/#property-nesting) as for
`_annotations`. Define `"_provenance": "@nest"` so the author, license and generation activity
are properties of the constraint itself. The group adds no RDF node or predicate. Define
`"@nest": "_provenance"` on each of those terms so compaction restores the group. Keep the
affiliation on the person and the software link on the activity.

The proposed examples extend the epithelial cell fixture. The attribution, license and release
pin are illustrative. The version `1.7.0` identifies the base fixture. Choose the model version
for this extension before accepting either document in CEDAR.

#### Proposed CEDAR YAML

```yaml
type: value-constraint
name: Epithelial cell types
description: Cell Ontology branch used for epithelial cell typing.
id: https://repo.metadatacenter.org/value-constraints/10000000-0000-4000-8000-000000000003
status: published
version: 1.0.0
modelVersion: 1.7.0
datatype: iri
values:
  - type: branch
    sourceAcronym: CL
    sourceName: Cell Ontology
    sourceSystem: bioportal
    termBaseIri: http://purl.obolibrary.org/obo/CL_0000066
    termBaseLabel: epithelial cell
    termMaxDepth: 0
    version:
      id: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
      effectiveDate: "2026-07-01"
      declaredVersion: "2026-07-01"

provenance:
  authors:
    - type: person
      id: https://orcid.org/0000-0001-2345-6789
      name: Alex Example
      affiliations:
        - type: organization
          id: https://ror.org/00f54p054
          name: Stanford University
  license: https://creativecommons.org/licenses/by/4.0/
  generatedBy:
    type: activity
    name: Curate the epithelial cell branch
    used:
      - type: software
        id: https://scicrunch.org/resolver/RRID:SCR_002713
        name: BioPortal
```

#### Corresponding CEDAR JSON-LD

```json
{
  "@id": "https://repo.metadatacenter.org/value-constraints/10000000-0000-4000-8000-000000000003",
  "@type": "https://schema.metadatacenter.org/core/ValueConstraint",
  "@context": {
    "@version": 1.1,
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "pav": "http://purl.org/pav/",
    "bibo": "http://purl.org/ontology/bibo/",
    "oslc": "http://open-services.net/ns/core#",
    "schema": "http://schema.org/",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "schema:name": { "@type": "xsd:string" },
    "schema:description": { "@type": "xsd:string" },
    "skos:prefLabel": { "@type": "xsd:string" },
    "skos:altLabel": { "@type": "xsd:string" },
    "pav:createdOn": { "@type": "xsd:dateTime" },
    "pav:createdBy": { "@type": "@id" },
    "pav:lastUpdatedOn": { "@type": "xsd:dateTime" },
    "oslc:modifiedBy": { "@type": "@id" },
    "prov": "http://www.w3.org/ns/prov#",
    "dcterms": "http://purl.org/dc/terms/",
    "_provenance": "@nest",
    "schema:author": { "@nest": "_provenance", "@container": "@set" },
    "dcterms:license": { "@nest": "_provenance", "@type": "@id" },
    "prov:wasGeneratedBy": { "@nest": "_provenance" },
    "schema:affiliation": { "@container": "@set" },
    "prov:used": { "@container": "@set" }
  },
  "schema:name": "Epithelial cell types",
  "schema:description": "Cell Ontology branch used for epithelial cell typing.",
  "pav:createdOn": null,
  "pav:createdBy": null,
  "pav:lastUpdatedOn": null,
  "oslc:modifiedBy": null,
  "pav:version": "1.0.0",
  "bibo:status": "bibo:published",
  "schema:schemaVersion": "1.7.0",
  "_valueConstraints": {
    "datatype": "iri",
    "values": [
      {
        "type": "branch",
        "sourceAcronym": "CL",
        "sourceName": "Cell Ontology",
        "sourceSystem": "bioportal",
        "termBaseIri": "http://purl.obolibrary.org/obo/CL_0000066",
        "termBaseLabel": "epithelial cell",
        "termMaxDepth": 0,
        "version": {
          "id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          "effectiveDate": "2026-07-01",
          "declaredVersion": "2026-07-01"
        }
      }
    ]
  },
  "_provenance": {
    "schema:author": [
      {
        "@id": "https://orcid.org/0000-0001-2345-6789",
        "@type": "schema:Person",
        "schema:name": "Alex Example",
        "schema:affiliation": [
          {
            "@id": "https://ror.org/00f54p054",
            "@type": "schema:Organization",
            "schema:name": "Stanford University"
          }
        ]
      }
    ],
    "dcterms:license": "https://creativecommons.org/licenses/by/4.0/",
    "prov:wasGeneratedBy": {
      "@type": "prov:Activity",
      "schema:name": "Curate the epithelial cell branch",
      "prov:used": [
        {
          "@id": "https://scicrunch.org/resolver/RRID:SCR_002713",
          "@type": "schema:SoftwareApplication",
          "schema:name": "BioPortal"
        }
      ]
    }
  }
}
```

#### Checks for the shared model

- Expand the JSON-LD twice, once as shown and once with the three properties moved to the
  root. Require the same graph. Compact with the supplied context and check that the group
  returns, the license remains an IRI and single authors, affiliations and tools remain arrays.
- Verify the ORCID → ROR affiliation and the activity → RRID link through both model libraries.
  Test the constraint rules and release pin separately through the CEDAR readers and writers.
  JSON-LD expansion alone drops unmapped keys such as `_valueConstraints`.
- Define how to preserve author order when it matters. `@set` keeps the array shape during
  compaction but gives the graph no ordering. Specify predicates for approval, review,
  endorsement and purpose, including how to associate a role with a particular revision.

## Value constraint transition

- **23. Cut over caDSR CDEs and migrate all legacy `valueSets` to first-class value constraints,
  then retire BioPortal value sets from JSON Schema and YAML.** **Prerequisite:** first-class value
  constraints must be deployed and enabled on staging and production. **Production consequence:**
  removing `valueSets` from the schemas before migration would invalidate stored artifacts — the
  2026-11-16 production snapshot holds 40,741 artifacts with non-empty `valueSets` (40,606 fields,
  112 templates and 23 elements), comprising 41,086 `CADSR-VS`, 48 `CEDARVS` (37 acronym + 11 full
  IRI) and 12 `NLMVS` occurrences. Existing BioPortal value sets are broken and superseded by
  first-class CEDAR value constraints (a set of terms is a value set).

  - **Delete and reingest caDSR CDEs.** Delete the legacy `CADSR-VS`-backed caDSR CDEs and recreate
    them through the updated `cedar-cadsr-tools` ingestion backed by first-class CEDAR value
    constraints containing explicit term lists (and numeric/text rules where applicable), per
    [TERMINOLOGY-ROADMAP.md](./TERMINOLOGY-ROADMAP.md). Rehearse on staging first and verify
    existing answers remain valid before repeating on production.
  - **Convert remaining legacy `CEDARVS` and `NLMVS` value sets.** Inventory every template,
    element and field still holding `CEDARVS` or `NLMVS` `valueSets`, convert each value set into a
    first-class CEDAR value constraint with its list of terms, and migrate the referencing schemas
    (rehearsed on staging, then applied to production).
  - **Verify zero legacy usage before schema removal.** Confirm on a fresh post-cutover snapshot
    (staging and production) that zero stored templates, elements, fields or value constraints
    carry `valueSets`.
  - **Retire `valueSet` / `valueSets` across schemas, libraries and UI.** Once stored usage is
    zero, remove `valueSet` / `valueSets` from JSON Schema meta-schemas
    (`value-constraint-meta-schema.json`, `template-meta-schema.json`, `element-meta-schema.json`,
    `iri-field-meta-schema.json`, `multi-instance-field-meta-schema.json`,
    `literal-field-meta-schema.json`), YAML readers, writers and documentation (`cedar-mkdocs`,
    `cedar-artifact-library`, `cedar-model-typescript-library`, `cedar-model-validation-library`),
    terminology and term-picker code (`cedar-terminology-server`, `cedar-embeddable-term-picker`,
    `cedar-embeddable-designer`), and update the remaining `CADSR-VS` / `CEDARVS` fixtures in
    `cedar-test-artifacts` and the Designer corpus.

  Done when staging and production run on first-class value constraints with zero stored `valueSets`
  references, all caDSR CDEs have been deleted and recreated on the new model, and `valueSet` /
  `valueSets` support is removed from JSON Schema, YAML and the terminology/UI stack.
