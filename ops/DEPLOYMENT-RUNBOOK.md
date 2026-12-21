# Releasing CEDAR on staging or production

Use this checklist for an [already-cut release](RELEASE-RUNBOOK.md) on a native server that
serves Template Editor, Workspace and Template Designer through nginx. Rehearse on staging,
then deploy the same release to production. Before pulling, review the
[release-specific steps](PROD-DEPLOY-RUNBOOK.md#the-sequence) for service retirements, secrets,
database migrations and Keycloak changes. Some steps require the **old** CLI.

Run commands one at a time. Stop on an unexpected failure. Keep the previous release, configuration
and any required database backups available for rollback.

## Automated deployment

Run this from your Mac in an interactive terminal for an already-tested release. The CLI
logs in with your personal SSH key, requests a terminal and runs the deployment as
`cedar` with `sudo -iu cedar`. Enter **your own SUNet password** directly at the remote
sudo prompt. A normal deployment uses one sudo session, including progress reporting.
The CLI never asks for or stores the password. No separate deployment account, passwordless
sudo grant, SSH server change or preinstalled deployment command is needed.

### Personal access

Use your [personal staging key](#personal-ssh-key-setup-on-macos) at
`~/.local/share/cedar/ssh/id_ed25519_staging`. Production uses a separate personal key at
`~/.local/share/cedar/ssh/id_ed25519_production`. Verify the SSH host key independently
for each host and save it in your known hosts. The CLI requires public-key SSH, uses macOS
Keychain and disables agent forwarding and connection sharing. Each operator needs their
own authorized login and permission to run commands as `cedar`.

If your SUNet ID is not yet configured, save just the username locally once.
Replace `sunid` with your own ID. Alternatively, pass `--user sunid` to each command.

```bash
mkdir -p "$CEDAR_HOME/.cedar"
printf '%s\n' sunid > "$CEDAR_HOME/.cedar/deploy-user"
```

### Access verification

On December 14, 2026, key-only SSH login succeeded on both hosts from the operator's
Mac. The staging check also passed with interactive sudo. The production login verified
only the SSH identity and host. Run `cedarcli deploy production --check` in a terminal
before the first production deployment to verify sudo and server prerequisites. These
access checks did not deploy a release. Each operator should check their own access.

### Staging

Preview the procedure offline. For the first run or after a host change, check access,
tools, the native server profile, domains and local checkouts. The check does not fetch,
build or restart anything. Each separate online command, including `--check` and
`--status`, opens its own SSH session and can prompt for sudo again.

```bash
cedarcli deploy staging --plan
cedarcli deploy staging --check
```

Review the release-specific steps and rollback plan. Use the manual procedure below for
migrations, coordinated cutovers, listener activation, infrastructure changes and recovery.
Reserve a maintenance window and avoid concurrent manual work. The build clears the service
account's Maven cache, writes live frontend files and restarts microservices. Keep OpenView,
Bridging and Monitoring out of use during the update. Their committed domain points to
production until the staging override is reapplied.

To **start the deployment**, run the following once.

```bash
cedarcli deploy staging
```

The CLI sends the deployment code over SSH. A detached tmux session runs a private copy
so a checkout update or SSH disconnect cannot replace the running script. The CLI follows
that run until it finishes. Use `--detach` at launch to return after acceptance. After a
disconnect or Ctrl-C, use `cedarcli deploy staging --status` to check the latest run before
retrying. Only one automated deployment can run at a time on the host.

Every checkout must track `origin/main` on `main`. Only exact staging domain substitutions
in the three generated files are allowed. The worker fetches, checks release trees against
tags and fast-forwards to the recorded commits. It tries to restore the staging domains
even after a partial update. Each CLI invocation loads the current profile. The worker
checks versions and CEE pins and builds Java with tests skipped. It copies the Keycloak
listener only when the listener is built for the installed Keycloak's major release.
Otherwise the installed listener stays, as in the
[manual procedure](PROD-DEPLOY-RUNBOOK.md#5--stop-services-and-configure-frontends), and the
run records that it kept it. The worker then builds and configures server frontends and checks
the three build records this host's nginx serves before restarting microservices. It asks nginx
at 127.0.0.1, because staging's load balancer resets connections from the host to itself.
It checks health, current binaries and the served records again. It leaves nginx and Keycloak
running. Complete [browser acceptance](#restart-and-verify) after the automated checks pass.

### Production approval

1. Verify the successful staging run, release and browser acceptance. Staging writes just
   the run ID, release version and SHA-256 of the repository commit map to
   `/srv/cedar/.cedar/staging-release.json`, readable by local users. Starting another
   automated staging run clears this record. After any manual staging change, repeat the
   automated rehearsal before promotion.
2. Verify production access with `cedarcli deploy production --check`. Both hosts need
   matching repository inventories, including optional companion checkouts.
3. Run `cedarcli deploy production`. The client reads the success record through your
   personal staging SSH login without sudo. Confirm the intended release by typing
   `deploy production X.Y.Z` with the displayed version, then authenticate to sudo on
   production. The worker compares the fetched release and every commit with the staged
   release before changing checkouts. The confirmation is an operator check in the CLI.
4. Complete browser acceptance on production. Use `cedarcli deploy production --status`
   after a disconnect.

### Failure and recovery

As `cedar`, inspect `/srv/cedar/.cedar/deployments/<run-id>/` for `status.json`, the private
`deploy.log`, the run's `worker.py` and, after source verification, `sources.json`.
Keep logs and credentials off chat and out of Git. A failed or interrupted deployment can
leave partially updated checkouts, live assets or stopped services. Check the staging
domains, service status and served identities before recovering manually. There is no
automatic rollback. Use the manual steps below to investigate or recover.

## Connect from your Mac

Replace `sunid` with your SUNet ID. Choose one host.

| Target | SSH login |
| --- | --- |
| Staging | `ssh sunid@cedr-stg-app-07.stanford.edu` |
| Production | `ssh sunid@cedr-prd-app-07.stanford.edu` |

For manual login with a [personal key](#personal-ssh-key-setup-on-macos), choose the
command for the intended host. Include `UseKeychain=yes` to unlock the key from Keychain.
The example printed by `ssh-copy-id` can prompt for the key passphrase.

```bash
# Staging
ssh -o UseKeychain=yes -o IdentitiesOnly=yes \
  -i ~/.local/share/cedar/ssh/id_ed25519_staging sunid@cedr-stg-app-07.stanford.edu

# Production
ssh -o UseKeychain=yes -o IdentitiesOnly=yes \
  -i ~/.local/share/cedar/ssh/id_ed25519_production sunid@cedr-prd-app-07.stanford.edu
```

### Switch to the service account

After logging in as your SUNet user, check the host and switch accounts on the server.

```bash
hostname -f
sudo -iu cedar
```

To combine the staging login and account switch in one command from your Mac, use the
following shortcut instead. The `-t` option gives sudo a remote terminal for its prompt.

```bash
ssh -t -o UseKeychain=yes -o IdentitiesOnly=yes \
  -i ~/.local/share/cedar/ssh/id_ed25519_staging \
  sunid@cedr-stg-app-07.stanford.edu 'sudo -iu cedar'
```

`sudo -iu cedar` opens the service account's login shell directly, as in the older
`sudo su - cedar` procedure. Enter your own password at the sudo prompt when requested.
The SSH key authenticates only the SSH login. The [automated deployment](#automated-deployment)
uses the same personal login and sudo prompt. Keep the password out of scripts and chat.

## Check the host and release

```bash
hostname -f
whoami                         # expect cedar
tmux ls                        # check for a deployment already in progress
```

If reconnecting, use `tmux attach -t cedar-deploy` to resume your session. If no tmux server
is running, `tmux ls` may report that. For a new deployment, start a named session.

```bash
tmux new -s cedar-deploy
```

Inside tmux, confirm the mode, profile and host before changing any checkout.

```bash
gocedar
cedarcli env status            # native mode, server profile, intended host
cedarcli git status
cedarcli git branch
```

### Clear staging hostnames before pulling

**Staging only.** Expect one modified JavaScript file in each of `cedar-openview`,
`cedar-bridging` and `cedar-monitoring`. These are generated files. The previous deployment
wrote the staging domain into them, which can block checkout or pull. The CLI finds the
current filenames, including imported chunks. No manual filename lookup or editing is needed.

The reset restores each **whole file** from `HEAD`. If you know of a manual patch or see
unexpected changes, [reconcile those edits](PROD-DEPLOY-RUNBOOK.md#1--reconcile-local-changes)
first. Keep these three apps out of use from reset until the staging domain is back, since
nginx serves the files directly and the committed default points at production.

```bash
cedarcli prod reset-frontends
cedarcli git status            # all three repositories should now be clean
```

### Update the release on both hosts

Resolve any remaining changes before proceeding. Check out `main` first because
`cedarcli git pull` updates each repository's current branch.

```bash
cedarcli git checkout main
cedarcli git branch            # every release repository must be on main
```

Once all release repositories show `main`, update and verify them.

```bash
cedarcli git pull
cedarcli git status            # confirm clean checkouts and review all error rows
```

**On staging, immediately restore the staging domain** before the long build. Confirm
`cedarcli env status` reports the staging host and check that the command configures all three
payloads for that domain. The same three Git modifications are now expected again.

```bash
cedarcli env status
cedarcli prod configure-frontends
```

If the update fails after reset, keep the apps out of use. Resolve any partial checkout or
return to the previous release, then run the same configuration step and verify the domain
before reopening them.

On both hosts, check the version and commits against the intended release before building.

```bash
cedarcli check versions --strict
```

## Build while the services are running

The clean step removes the **entire** Maven cache for `cedar`. Check that no other build is
using it and that dependencies can be downloaded again. Use `--skip-tests` for an already
tested release. To run the Java suites here, omit that flag.

```bash
cedarcli build maven clean all
cedarcli build java --skip-tests
cedarcli dev copy-keycloak-listener
```

The listener command installs the provider and runs `kc.sh build`. Restarting microservices
does not restart Keycloak. If the provider changed, plan its activation and verify the login
callback. For a major-version mismatch, check the [listener compatibility note](PROD-DEPLOY-RUNBOOK.md#5--stop-services-and-configure-frontends)
and the [Keycloak upgrade procedure](PROD-DEPLOY-RUNBOOK.md#keycloak-22-to-2682).

Type `exit` in the single-window deployment session. From the outer `cedar` login shell,
run `tmux new -s cedar-deploy` again. The fresh login shell reads the updated profile and
CLI aliases. Check the environment and [CEE pins](PROD-DEPLOY-RUNBOOK.md#6--verify-and-rebuild-every-cee-host-to-the-intended-version)
before writing live files. If the release needs synchronized frontend and backend changes,
use the maintenance window for both.

```bash
gocedar
cedarcli env status
cedarcli build server-frontends --server-payload
cedarcli prod configure-frontends   # both hosts, safe to repeat on staging
```

The server build replaces the manual `goeditor`, npm and Gulp steps. It builds Template Editor,
Workspace and Template Designer in the directories nginx serves. The second command sets the
host domain in OpenView, Bridging and Monitoring. These files can become visible immediately.

## Restart and verify

Start the outage only after the builds and configuration succeed.

```bash
cedarcli native stop microservices
cedarcli native status         # confirm the microservices stopped
```

Complete any required [database migrations](PROD-DEPLOY-RUNBOOK.md#7--database-migrations)
before starting Java.

```bash
cedarcli native start microservices
cedarcli native status         # every microservice healthy and BINARY current
cedarcli native health --group microservices
```

If this release changes nginx configuration or certificates, [test and reload nginx](#when-to-reload-nginx)
from a separate SUNet shell before verifying public routes.

Plain `cedarcli native health` also expects frontend development processes. On these servers,
verify the static applications through HTTPS instead. Check the served `/config/build-info.json`
against each intended commit, sign in, and open and save a disposable instance with an approved
test account. Complete the [release checks](PROD-DEPLOY-RUNBOOK.md#verify) before signing off.
On failure, keep the session open for diagnosis and follow the release's rollback plan.

For static staging, run the following unsigned checks from a workstation with the e2e
dependencies installed. Set `accepted_map` to the JSON repository-to-commit map from the
accepted deployment and `evidence` to a private directory outside Git. Use a staging key.

```bash
cd "$CEDAR_HOME/cedar-development/ops/e2e"
CEDAR_HOST=staging.metadatacenter.org CEDAR_ACCEPTED_COMMITS="$(cat "$accepted_map")" \
  node frontend-cache-smoke.mjs --skip-instance
python3 ../terminology/cedar_picker_compatibility.py --key-file "$staging_key_file" \
  --output "$evidence/picker.json"
```

The [Ubuntu staging frontend sites](../os-mirror/staging-ubuntu/etc/nginx/sites-enabled)
serve the Content Distribution entry directly and reject missing hashed bundles. Check
both Content entry URLs after nginx has finished reloading. A successful syntax check
alone does not establish which site answered. Run the account-based checks separately.
These static checks do not create evidence for the native `cedarcli test e2e` train gate.

```bash
exit                           # leave tmux
exit                           # leave cedar
```

With a plain login the second exit returns to your SUNet shell. With the combined SSH and sudo
command it closes SSH.

## When to reload nginx

**Leave nginx running for a routine deployment.** It serves files from the same directories
and sends API requests to the same local ports after the microservices restart. Rebuilding
JavaScript or changing the frontend's compiled hostname does not edit nginx configuration.

If you changed a virtual host, upstream address, routing include or TLS certificate, run the
following as your SUNet user on the target host at the planned cutover. A failed test must
stop the reload. Check the public routes and certificate afterwards.

```bash
sudo nginx -t && sudo systemctl reload nginx
```

No root login shell or routine `systemctl restart nginx` is required. A reload lets existing
requests finish. For stale browser content, check the [served version and caches](PROD-DEPLOY-RUNBOOK.md#cache-invalidation-for-cutover-and-rollback).

## Personal SSH key setup on macOS

For initial setup, confirm that personal keys are permitted for the host under the
[Stanford service agreement](https://uit.stanford.edu/service/sysadmin_linux/servicedescription).
Use a separate key per environment and keep both private keys outside Git. Verify the
host key independently and record it in `~/.ssh/known_hosts` before registering a key.

Choose **one** environment and replace `sunid` with your SUNet ID. Repeat the procedure
separately for the other host.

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

Confirm the displayed key and host match the intended environment. If a key already
exists, preserve it. For a new key choose a unique passphrase and save it in Keychain.

```bash
mkdir -p -m 700 "$HOME/.local/share/cedar/ssh"
if [ ! -e "$key" ] && [ ! -e "$key.pub" ]; then
  ssh-keygen -t ed25519 -a 100 -C "CEDAR $target" -f "$key"
fi
ssh-add --apple-use-keychain "$key"
ssh-keygen -lf "$key.pub"
```

Register only the public key on your personal account. Enter your SUNet password at the
SSH prompt. If the prompt expires, rerun `ssh-copy-id` with the same key. Keep your
existing login open until the independent check succeeds.

```bash
ssh-copy-id -F /dev/null -o StrictHostKeyChecking=yes -o UseKeychain=yes \
  -i "$key.pub" "$login@${host:?Choose staging or production}"
```

Verify with a fresh connection using the same key selection as the CLI. Check that the
output shows your SUNet ID and the expected short hostname without a password prompt.

```bash
ssh -T -S none -F /dev/null -o StrictHostKeyChecking=yes -o BatchMode=yes \
  -o UseKeychain=yes -o IdentitiesOnly=yes -o IdentityAgent=none \
  -o PreferredAuthentications=publickey -i "$key" "$login@${host:?Choose staging or production}" 'id -un && hostname -s'
```

If SSH fails, check the registration result, key path, host key and Keychain entry.
Once SSH succeeds, run `cedarcli deploy "$target" --user "$login" --check` and enter
your own password at the separate sudo prompt. A successful SSH login alone does not
establish permission to deploy as `cedar`.
