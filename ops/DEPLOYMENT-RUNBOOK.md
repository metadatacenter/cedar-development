# CEDAR Deployment Runbook

Use this checklist to deploy an [already-cut release](RELEASE-RUNBOOK.md) on a native server that
serves Template Editor, Workspace and Template Designer through nginx. Rehearse on staging, then
deploy the same release to production. Before pulling, review
[release-specific prerequisites and migrations](PROD-DEPLOY-RUNBOOK.md#the-sequence) for service
changes, secrets, database migrations and Keycloak upgrades.

Run commands one at a time. Stop on an unexpected failure. Keep the previous release, configuration
and any required database backups available for rollback.

## Find the Procedure

| Task | Start here |
| --- | --- |
| Run an automated staging or production deploy | [Automated deployment](#automated-deployment) |
| Connect manually and switch to `cedar` | [Connect from your Mac](#connect-from-your-mac) |
| Check host state, reset staging domains and pull `main` | [Check the host and release](#check-the-host-and-release) |
| Build Java and frontends before the outage | [Build while the services are running](#build-while-the-services-are-running) |
| Restart microservices and verify the deployment | [Restart and verify](#restart-and-verify) |
| Reload nginx after routing or TLS changes | [When to reload nginx](#when-to-reload-nginx) |
| Create and register personal macOS SSH keys | [Personal SSH key setup on macOS](#personal-ssh-key-setup-on-macos) |
| Confirm the active Keycloak schema and realm keys | [Native Keycloak baseline](PROD-DEPLOY-RUNBOOK.md#native-keycloak-baseline) |
| Run release migrations, a Keycloak upgrade or split cutover | [Production deploy migrations and cutovers](PROD-DEPLOY-RUNBOOK.md#the-sequence) |

See the [runbook index and command conventions](../README.md#find-a-runbook) for related workflows.

## Automated deployment

Run this from your Mac in an interactive terminal for an already-tested release. The CLI logs in
with your [personal SSH key](#personal-ssh-key-setup-on-macos) (`id_ed25519_staging` or
`id_ed25519_production` under `~/.local/share/cedar/ssh/`), requests a terminal and runs the
deployment as `cedar` with `sudo -iu cedar`. Enter **your own SUNet password** directly at the
remote sudo prompt. A normal deployment uses one sudo session, including progress reporting. The CLI
never asks for or stores the password, requires public-key SSH with macOS Keychain, and disables
agent forwarding and connection sharing.

If your SUNet ID is not yet configured, save just the username locally once (replace `sunid` with
your own ID), or pass `--user sunid` to each command:

```bash
mkdir -p "$CEDAR_HOME/.cedar"
printf '%s\n' sunid > "$CEDAR_HOME/.cedar/deploy-user"
```

### Staging

Preview the procedure offline, then verify access, tools, the native server profile, domains and
local checkouts. `--check` does not fetch, build or restart anything. Each separate online command,
including `--check` and `--status`, opens its own SSH session and can prompt for sudo again.

```bash
cedarcli deploy staging --plan
cedarcli deploy staging --check
```

Review the [release-specific steps](PROD-DEPLOY-RUNBOOK.md#the-sequence) and rollback plan. Use the
manual procedure below for migrations, coordinated cutovers, listener activation, infrastructure
changes and recovery. Reserve a maintenance window and avoid concurrent manual work. The build
clears the service account's Maven cache, writes live frontend files and restarts microservices.
Keep OpenView, Bridging and Monitoring out of use during the update: their committed domain points
to production until the staging override is reapplied.

To **start the deployment**, run the following once:

```bash
cedarcli deploy staging
```

The CLI sends the deployment code over SSH. A detached tmux session runs a private copy so a
checkout update or SSH disconnect cannot replace the running script. The CLI follows that run until
it finishes. Use `--detach` at launch to return after acceptance. After a disconnect or Ctrl-C, use
`cedarcli deploy staging --status` to check the latest run before retrying. Only one automated
deployment can run at a time on the host.

Every checkout must track `origin/main` on `main`. Only exact staging domain substitutions in the
three generated files are allowed. The worker fetches, checks release trees against tags and
fast-forwards to the recorded commits, attempting to restore staging domains even after a partial
update. Each CLI invocation loads the current profile. The worker checks versions and CEE pins,
builds Java with tests skipped, copies the Keycloak listener only when its built major release
matches the installed Keycloak (otherwise keeping the installed listener and recording that), builds
and configures server frontends, and verifies the three build records served by nginx at `127.0.0.1`
(staging's load balancer resets host-to-self connections) before restarting microservices. It then
rechecks health, current binaries and served records, leaving nginx and Keycloak running. Complete
[browser acceptance](#restart-and-verify) after the automated checks pass.

The worker takes the list of repositories from the fetched release, before any checkout moves. A
repository that the release dropped stays on the host as it is. The run stops if the release adds a
repository that the host does not have, and names it. Clone it on `main` and deploy again.

### Production approval

**Do not deploy 3.0.16 to production. Wait for 3.0.17.** In 3.0.16 the search permission queue can
grow without limit once the worker falls more than 30 seconds behind, and permission changes then
reach search late. The fixes are `d22722ed` and `28d21882` in `cedar-microservice-libraries`. Staging
runs 3.0.16, so the deployment command would accept that release for production.

1. Verify the successful staging run, release and browser acceptance. Staging writes the run ID,
   release version and SHA-256 of the repository commit map to `/srv/cedar/.cedar/staging-release.json`
   (readable by local users). Starting another automated staging run clears this record. After any
   manual staging change, repeat the automated rehearsal before promotion.
2. Verify SSH, sudo and server prerequisites with `cedarcli deploy production --check` before your
   first production deployment or after any host change. Both hosts need the same optional companion
   checkouts, because the commit map covers each companion that is present.
3. Run `cedarcli deploy production`. The client reads the staging success record through your
   personal staging SSH login without sudo. Confirm the intended release by typing
   `deploy production X.Y.Z` with the displayed version, then authenticate to sudo on production.
   The worker compares the fetched release and every commit with the staged release before changing
   checkouts.
4. Complete browser acceptance on production. Use `cedarcli deploy production --status` after a
   disconnect.

### Failure and recovery

As `cedar`, inspect `/srv/cedar/.cedar/deployments/<run-id>/` for `status.json`, the private
`deploy.log`, the run's `worker.py` and, after source verification, `sources.json`. Keep logs and
credentials off chat and out of Git. A failed or interrupted deployment can leave partially updated
checkouts, live assets or stopped services. Check the staging domains, service status and served
identities before recovering manually. There is no automatic rollback; use the manual steps below to
investigate or recover.

## Connect from your Mac

Replace `sunid` with your SUNet ID and choose one host:

| Target | Host | Personal SSH key |
| --- | --- | --- |
| Staging | `cedr-stg-app-07.stanford.edu` | `~/.local/share/cedar/ssh/id_ed25519_staging` |
| Production | `cedr-prd-app-07.stanford.edu` | `~/.local/share/cedar/ssh/id_ed25519_production` |

Include `UseKeychain=yes` to unlock the key from Keychain, then check the host and switch to
`cedar` with `sudo -iu cedar` (entering your SUNet password at the sudo prompt; keep passwords out
of scripts and chat):

```bash
# Staging
ssh -o UseKeychain=yes -o IdentitiesOnly=yes \
  -i ~/.local/share/cedar/ssh/id_ed25519_staging sunid@cedr-stg-app-07.stanford.edu

# Production
ssh -o UseKeychain=yes -o IdentitiesOnly=yes \
  -i ~/.local/share/cedar/ssh/id_ed25519_production sunid@cedr-prd-app-07.stanford.edu

# On the target host:
hostname -f
sudo -iu cedar
```

To combine login and account switch in one command (staging example; `-t` allocates a remote
terminal for sudo):

```bash
ssh -t -o UseKeychain=yes -o IdentitiesOnly=yes \
  -i ~/.local/share/cedar/ssh/id_ed25519_staging \
  sunid@cedr-stg-app-07.stanford.edu 'sudo -iu cedar'
```

## Check the host and release

Run the deployment inside `tmux` so it survives a disconnect:

```bash
hostname -f
whoami                         # expect cedar
tmux ls                        # attach with `tmux attach -t cedar-deploy` if one exists
tmux new -s cedar-deploy       # else start a named session
```

Inside tmux, confirm the mode, profile, host and repository state before changing any checkout:

```bash
gocedar
cedarcli env status            # native mode, server profile, intended host
cedarcli git status
cedarcli git branch
```

If a legacy host reports no mode set, run `cedarcli mode native --profile server` once (the server
profile enables certificate verification, selects served frontend payloads and refuses placeholder
secrets). Stop if the host reports `docker` or `hybrid` and handle that topology through its own
commands first.

Reconcile any unexpected local edits or hot-patches before pulling: inspect with `git diff`, retain
a copy of anything needed, and restore only reviewed paths (`git restore -- <path>`).

### Clear staging hostnames before pulling

**Staging only.** Expect one modified JavaScript file in each of `cedar-openview`, `cedar-bridging`
and `cedar-monitoring`. These generated files hold the staging domain written by the previous
deployment, which blocks checkout or pull. The CLI traces reachable imports from each payload's
`main-*.js` (including lazy/shared `chunk-*.js`), refuses missing imports or non-unique matches, and
restores each **whole file** from `HEAD`. Preserve any exceptional manual patch first, and keep
these three apps out of use until the staging domain is restored, because the committed default
points at production.

```bash
cedarcli prod reset-frontends
cedarcli git status            # all three repositories should now be clean
```

### Update the release on both hosts

Check out `main` first because `cedarcli git pull` updates each repository's current branch:

```bash
cedarcli git checkout main
cedarcli git branch            # every release repository must be on main
cedarcli git pull
cedarcli git status            # confirm clean checkouts and review all error rows
```

**On staging, immediately restore the staging domain** before the long build. Confirm
`cedarcli env status` reports the staging host and verify all three payloads update (the same three
Git modifications are expected again):

```bash
cedarcli env status
cedarcli prod configure-frontends
```

If the update fails after reset, keep the three apps out of use until the checkout is resolved or
reverted and `cedarcli prod configure-frontends` restores the staging domain.

On both hosts, verify versions and commits against the intended release before building:

```bash
cedarcli check versions --strict
```

### Environment modifier and TLS check (when needed)

Frontend builds already embed their Git commit (and modern Angular builds use content-hashed
filenames). Set `CEDAR_VERSION_MODIFIER` in `$CEDAR_HOME/set-env-internal.sh` (for example,
`export CEDAR_VERSION_MODIFIER="-2026-12-20-1"`) only when payloads from the same commit differ by
runtime or environment configuration. When changing `set-env-internal.sh`, start a fresh tmux
session (below) so the login shell re-reads it. Outside native development, certificate and hostname
verification must remain enabled:

```bash
test "${CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS:-false}" = false
```

## Build while the services are running

`cedarcli build maven clean all` removes the **entire** Maven cache for `cedar`: confirm no other
build is running and dependencies can be downloaded. Use `--skip-tests` for an already-tested
release (omit it to run Java suites here):

```bash
cedarcli build maven clean all
cedarcli build java --skip-tests
cedarcli dev copy-keycloak-listener
```

`copy-keycloak-listener` installs the provider and runs `kc.sh build`. A major-version mismatch
makes the command refuse the copy. The automated deploy records the mismatch and keeps the installed
listener. Neither copying the listener nor restarting microservices activates a new listener in a
running Keycloak process. Schedule a Keycloak restart for activation and verify the loaded version.

Both native servers use Keycloak 26.8.4, the only version the native controller starts from 3.0.15.
Preserve the host's explicit `db-url-database` in `keycloak.conf` during rebuilds and configuration
updates. Check it against the
[active schema](PROD-DEPLOY-RUNBOOK.md#native-keycloak-baseline) before any restart.
Keep provider changes separate from application deployment. A successful release receipt
does not verify the current realm keys.

Exit the single-window tmux session (`exit`) and open a fresh one (`tmux new -s cedar-deploy`) from
the outer `cedar` login shell so the updated profile, aliases and any `set-env-internal.sh` edits
take effect. Check the environment and
[CEE pins](PROD-DEPLOY-RUNBOOK.md#6--verify-and-rebuild-every-cee-host-to-the-intended-version)
before writing live files. If the release requires synchronized frontend and backend changes, run
the frontend build inside the maintenance window.

```bash
gocedar
cedarcli env status
cedarcli build server-frontends --server-payload
cedarcli prod configure-frontends   # both hosts; safe to repeat on staging
```

`build server-frontends --server-payload` builds Template Editor, Workspace and Template Designer
directly into the nginx-served trees and writes their build identities. `configure-frontends` sets
`CEDAR_HOST` in OpenView, Bridging and Monitoring. These files become visible immediately.

## Restart and verify

Start the outage only after all builds and configuration succeed:

```bash
cedarcli native stop microservices
cedarcli native status         # confirm the microservices stopped
```

Complete any required [database migrations](PROD-DEPLOY-RUNBOOK.md#7--database-migrations) before
starting Java.

```bash
cedarcli native start microservices
cedarcli native status         # every microservice healthy and BINARY current
cedarcli native health --group microservices
```

If this release changes nginx configuration or certificates, [test and reload nginx](#when-to-reload-nginx)
from a separate SUNet shell before verifying public routes.

Plain `cedarcli native health` also expects frontend development processes. On native servers,
verify the static applications through HTTPS: check each served `/config/build-info.json` against
the intended commit, sign in, open and save a disposable instance with an approved test account, and
complete the [post-deploy verification checklist](PROD-DEPLOY-RUNBOOK.md#verify) before signing off.
On failure, keep the session open for diagnosis and follow the rollback plan.

For static staging, run these unsigned checks from a workstation with `ops/e2e` dependencies
installed (`accepted_map` = JSON repository-to-commit map for the deployment; `evidence` = private
directory outside Git; `staging_key_file` = staging API key):

```bash
cd "$CEDAR_HOME/cedar-development/ops/e2e"
CEDAR_HOST=staging.metadatacenter.org CEDAR_ACCEPTED_COMMITS="$(cat "$accepted_map")" \
  node frontend-cache-smoke.mjs --skip-instance
python3 ../terminology/cedar_picker_compatibility.py --key-file "$staging_key_file" \
  --output "$evidence/picker.json"
```

The [Ubuntu staging frontend sites](../os-mirror/staging-ubuntu/etc/nginx/sites-enabled) serve the
Content Distribution entry directly and reject missing hashed bundles. Check both Content entry URLs
after any nginx reload (`nginx -t` alone does not prove which site answered). Run account-based
checks separately; these static checks do not create evidence for the native `cedarcli test e2e`
train gate.

When finished:

```bash
exit                           # leave tmux
exit                           # leave cedar (or close combined SSH)
```

## When to reload nginx

**Leave nginx running for a routine deployment.** Rebuilding JavaScript or changing a frontend's
compiled hostname does not change nginx configuration, upstream ports or certificates.

If you changed a virtual host, upstream address, routing include or TLS certificate, run the
following as your SUNet user on the target host at the planned cutover (stop if `nginx -t` fails,
and verify public routes and certificates afterwards):

```bash
sudo nginx -t && sudo systemctl reload nginx
```

No root login shell or routine `systemctl restart nginx` is needed; a reload lets existing requests
finish. For stale browser content, check
[cache invalidation](PROD-DEPLOY-RUNBOOK.md#cache-invalidation-for-cutover-and-rollback).

### Staging and Production nginx Files

[The repository's copy of staging's files](../os-mirror/staging-ubuntu/etc/nginx) holds `nginx.conf`, the
shared settings, and the sites of the services in use and of the browser applications. Puppet owns
`nginx.conf`, so make changes in `sites-enabled` and `snippets`. nginx refuses a second value for a directive
at the same level. A timeout that `nginx.conf` sets for the whole server can therefore be changed only inside
a site, which is why each service's site includes `snippets/cedar-api.conf`. That file includes the others
a service needs, so copy the whole `snippets` folder to a host at once. Production has the same
snippets and settings, and `snippets/cedar-cloudflare.conf` as well. Its
[address limits](BACKEND-RUNBOOK.md#which-limits-apply-where) are on trial, and its files are not kept here.

Test the repository's copy after a change. Set `CEDAR_NGINX_STAGING_CONFIG` to a folder holding the host's
`/etc/nginx` to test what the host serves instead:

```bash
python3 -m unittest discover -s ops/tests -p test_nginx_staging.py
```

### Compression on the Browser Sites

Each browser application's site includes `snippets/cedar-compression.conf` in its server block. nginx then
compresses HTML, scripts, stylesheets, JSON and SVG with gzip for a browser that accepts it. On both hosts on
2027-01-01, the Template Designer's editors file arrived as 772,743 bytes instead of 3,509,870, and Workspace's
main script as 229,203 instead of 811,567. Cloudflare, in front of production's OpenView, Monitoring, Bridging,
Content and Shared sites, compresses their answers itself.

No service's site may include the snippet. nginx weakens the ETag of an answer it compresses, so `"1"` arrives
as `W/"1"`, and a save is accepted only when it sends the strong ETag back as `If-Match`. nginx compresses an
answer marked `Cache-Control: no-transform` all the same. `ops/tests/test_nginx_staging.py` fails when a file
other than a browser site turns compression on, and when a service's answer arrives compressed.

To install it on a host, copy the snippet to `/etc/nginx/snippets` and add one `include` line to the server
block of each browser site. The change is to nginx alone, so it needs no release and can go in at any time. A
host's `cedar-development` checkout holds the snippet only from the first release that carries it, so before
then copy the file from a workstation. Keep a copy of each site outside `sites-enabled`, because nginx may load
every file in that folder. A site that carries Puppet's marker has to be changed in Puppet, or the next agent
run reverts it. The `perl` command adds the line after each certificate include and leaves a file that already
has it unchanged. A host can hold browser sites the repository's copy lacks, as staging does with four, and the
commands leave those alone. Staging and production have had the change since 2027-01-01. Their earlier site
files are in `/root/nginx-before-compression-20270101-180032` and `/root/nginx-before-compression-20270101-182744`.

```bash
sudo install -m 644 cedar-compression.conf /etc/nginx/snippets/   # from the folder that holds the snippet
cd /etc/nginx/sites-enabled
sites=$(echo frontend-{bridging,content,designer,main,monitoring,openview,shared,workspace}.inc.conf)
grep -il puppet $sites                       # must print nothing
sudo mkdir -p /root/nginx-before-compression
sudo cp -p $sites /root/nginx-before-compression/
sudo perl -0pi -e 's/^([ \t]*include[ \t]+)conf\.d\/letsencrypt_ssl;\n/$&$1snippets\/cedar-compression.conf;\n/mg unless /cedar-compression/' $sites
grep -c cedar-compression $sites             # 1 for each site
```

Then [test and reload nginx](#when-to-reload-nginx). The host has it when the first command prints
`Content-Encoding: gzip` and the second prints a strong ETag and no `Content-Encoding`. The second asks the
resource service's site for a file large enough to compress.

```bash
curl -s -o /dev/null -D - -H 'Accept-Encoding: gzip' \
  https://designer.staging.metadatacenter.org/components/cedar-editors.js | grep -iE '^(content-encoding|vary)'
curl -s -o /dev/null -D - -H 'Accept-Encoding: gzip' \
  https://resource.staging.metadatacenter.org/api/swagger-ui-bundle.js | grep -iE '^(content-encoding|etag)'
```

## Personal SSH key setup on macOS

Confirm that personal keys are permitted under the
[Stanford service agreement](https://uit.stanford.edu/service/sysadmin_linux/servicedescription).
Use a separate key per environment and keep both private keys outside Git. Verify the host key
independently and record it in `~/.ssh/known_hosts` before registering a key.

Choose **one** environment, replace `sunid` with your SUNet ID, and repeat separately for the other
host:

```bash
login=sunid
target=staging                     # change to production for the production key
case "$target" in
  staging)    host=cedr-stg-app-07.stanford.edu ;;
  production) host=cedr-prd-app-07.stanford.edu ;;
  *)          unset host ;;
esac
key="$HOME/.local/share/cedar/ssh/id_ed25519_$target"
printf 'Registering %s.pub for %s@%s\n' "$key" "$login" "${host:?Choose staging or production}"
```

Preserve any existing key; for a new key, choose a unique passphrase and save it in Keychain:

```bash
mkdir -p -m 700 "$HOME/.local/share/cedar/ssh"
if [ ! -e "$key" ] && [ ! -e "$key.pub" ]; then
  ssh-keygen -t ed25519 -a 100 -C "CEDAR $target" -f "$key"
fi
ssh-add --apple-use-keychain "$key"
ssh-keygen -lf "$key.pub"
```

Register only the public key on your personal account (enter your SUNet password at the SSH prompt,
and keep your existing login open until the independent check succeeds):

```bash
ssh-copy-id -F /dev/null -o StrictHostKeyChecking=yes -o UseKeychain=yes \
  -i "$key.pub" "$login@${host:?Choose staging or production}"
```

Verify with a fresh non-interactive connection using the same flags as the CLI (expect your SUNet ID
and the short hostname without a password prompt):

```bash
ssh -T -S none -F /dev/null -o StrictHostKeyChecking=yes -o BatchMode=yes \
  -o UseKeychain=yes -o IdentitiesOnly=yes -o IdentityAgent=none \
  -o PreferredAuthentications=publickey -i "$key" "$login@${host:?Choose staging or production}" 'id -un && hostname -s'
```

Once SSH succeeds, run `cedarcli deploy "$target" --user "$login" --check` and enter your own
password at the separate sudo prompt. SSH login alone does not establish permission to deploy as
`cedar`.
