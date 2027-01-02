# CEDAR Remote Agents Runbook

Delegate bounded CEDAR tasks to another Mac over SSH. The coordinator dispatches the task, verifies
the result and owns integration; the worker runs the chosen vendor CLI against its own checkout
using ordinary Git and CEDAR build and test commands.

## Find the Procedure

| Task | Start here |
| --- | --- |
| Isolate local or remote work across CEDAR repositories | [Machine isolation](#machine-isolation) |
| Configure a new coordinator/worker Mac pair | [Set up a machine pair](#set-up-a-machine-pair) |
| Verify SSH, CLI versions and checkout commit (existing setup) | [Check the worker](#check-the-worker-before-assigning-work) |
| Confirm CLI access without submitting a prompt | [Version checks](#check-the-worker-before-assigning-work), then [one-time job](#launch-once-and-collect-the-result) with `--version` or `models` |
| Run a read-only smoke task | [Try a small task](#try-a-small-task), [Codex over SSH](#direct-ssh-with-codex), [Claude Code or Antigravity](#claude-code-or-antigravity-in-the-signed-in-session) |
| Assign implementation edits and integrate changes | [Coordinate implementation work](#coordinate-implementation-work) |
| Enforce host isolation and push worker commits safely | [Host isolation and pushing worker commits](#host-isolation-and-pushing-worker-commits) |
| Diagnose SSH, sign-in, model or browser-timer failures | [Troubleshooting](#troubleshooting) |

| Agent | First route to try | Evidence of success |
| --- | --- | --- |
| Codex | [Direct SSH (`codex exec`)](#direct-ssh-with-codex). | Exit 0 and a final answer matching the checkout. |
| Claude Code | [One-time GUI job (`claude -p`)](#launch-once-and-collect-the-result) if SSH reports signed out. | JSON has `is_error: false` and a usable `result`; check `modelUsage` and permission denials. |
| Antigravity with Neon | [One-time GUI job (`agy`)](#launch-once-and-collect-the-result) if SSH cannot see the model list. | Initial event identifies the requested model and directory; final result reports `SUCCESS` with an answer. |

Recheck these macOS routes after a CLI update or login change: SSH access alone does not establish
an agent's sign-in, and SSH vs. desktop login contexts can differ. See the
[runbook index](../README.md#find-a-runbook) for related workflows.

## Machine isolation

**Use the normal checkout on each Mac. Never create or use linked Git worktrees for CEDAR
tasks.** This applies to people and agents across all repositories, including short experiments,
reviews, tests and unattended jobs. Linked worktrees share branches and tags. They also share
the host's services, databases and ports.

1. Check running jobs and `cedarcli git status` on the intended Mac. Confirm the branch, base
   commit and local changes in each affected repository. A clean checkout can still be in use.
2. Keep one writer per checkout. When a task needs isolation, choose another authorized Mac and
   use its existing `$CEDAR_HOME` checkouts and local stack. If none is free, run the tasks in
   sequence. Leave other sessions' branches, commits and edits in place.
3. At handoff, report the branch, commit or diff, checks and any remaining changes. Keep worker
   commits local during a [release freeze](RELEASE-RUNBOOK.md#source-freeze). Push only with
   explicit authorization after the freeze ends.

The [npm release controller](NPMJS-RELEASE-RUNBOOK.md#the-route) currently creates and removes
temporary worktrees internally. Leave those directories to the controller. Never reuse them for
development or prune them during a release.

## Set up a machine pair

Use a trusted network and an approved account. On the worker, limit
[Remote Login](https://support.apple.com/guide/mac-help/allow-a-remote-computer-to-access-your-mac-mchlp1066/mac)
to the intended users. Verify the host key independently on first connection.
Use the account's existing SSH setup. Keep the worker awake and that user logged
in for jobs that need the desktop session. Confirm the worker has the intended
checkout, the toolchains and the vendor CLIs. Sign in locally with the vendor's
normal flow. Keep keys, tokens and passwords in their usual stores.

**Private files stay on each Mac.** The examples below use fictitious values.
Keep settings and job output outside all repositories, including private ones.
Run this in a shell on each host with `CEDAR_HOME` pointing to the workspace
that contains the repositories. Use a directory owned by the current account.

```bash
private="${CEDAR_HOME:?Set CEDAR_HOME to the workspace root}/.cedar/remote-agents"
umask 077
mkdir -p "$private"
chmod 700 "$private"
stat -f '%Su %Lp %N' "$private"
if git -C "$private" rev-parse --show-toplevel 2>/dev/null; then
  echo "Choose a directory outside this repository" >&2
  exit 1
fi
```

Create the following files with mode `600`. Keep the two roles separate.

**Coordinator** — `$private/ssh_config` is an OpenSSH host entry. Replace the
sample hostname and account. Using `-F` keeps this configuration local to these
commands. Include any required approved SSH settings in this file.

```sshconfig
Host cedar-worker
    HostName worker.example.invalid
    User example-user
    BatchMode yes
    StrictHostKeyChecking yes
    UpdateHostKeys no
    ForwardAgent no
    ForwardX11 no
    ClearAllForwardings yes
    PermitLocalCommand no
    ControlPath none
    ConnectTimeout 10
    ConnectionAttempts 1
```

**Worker** — `$private/worker.json` records absolute paths to executable files
and the selected model ID. Resolve paths on that machine with `command -v` or
locate the bundled CLI in the installed app. App updates can move a binary.
Use the exact model ID shown by `agy models` in the signed-in session.

```json
{
  "claude": "/example/bin/claude",
  "codex": "/example/bin/codex",
  "agy": "/example/bin/agy",
  "neon_model": "gemini-4-neon-medium"
}
```

## Check the worker before assigning work

From the coordinator, test the connection and open a shell. Use a separate
shell per job to avoid mixing job directories.

```bash
private="$CEDAR_HOME/.cedar/remote-agents"
ssh -F "$private/ssh_config" -T cedar-worker 'id -un; hostname'
ssh -F "$private/ssh_config" cedar-worker
```

On the worker, confirm the correct workspace. The example uses the default
location and an existing public checkout. Change these for the assigned task.
Run subsequent worker examples in the same shell. They use Python 3's standard
library for JSON and property lists.

```bash
export CEDAR_HOME="${CEDAR_HOME:-$HOME/CEDAR}"
private="$CEDAR_HOME/.cedar/remote-agents"
cd "$CEDAR_HOME/cedar-development" || exit 1
umask 077
worker_setting() {
  /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' \
    "$1" < "$private/worker.json"
}
codex_bin=$(worker_setting codex)
claude_bin=$(worker_setting claude)
agy_bin=$(worker_setting agy)
neon_model=$(worker_setting neon_model)
"$codex_bin" --version
"$claude_bin" --version
"$agy_bin" --version
git status --short --branch
git rev-parse HEAD
```

Stop if any path or version check fails. Compare the full commit ID with
the coordinator's requested revision. Use
`cedarcli git status` for a workspace overview and `cedarcli git fetch` to
refresh tracked branches when needed. For a clean checkout following the intended
branch, `git merge --ff-only '@{u}'` advances it to a fetched upstream. Check
the result. Preserve dirty or divergent work. An older checkout can give a
correct answer to the wrong question.

## Try a small task

Use an approved, non-sensitive question with a known answer. This example
expects `ops/e2e/`. Check `git status --short` again afterwards. The prompt
is a scope instruction. Only the CLI's actual permission controls enforce
access. Review the selected CLI's settings and tool permissions before use.

```bash
question='Read only ops/README.md. Which directory contains the REST, browser and search checks? Reply with the relative path. No edits, network calls or delegation.'
```

### Direct SSH with Codex

Run [Codex in non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)
in the worker shell. The answer goes to stdout and progress goes to stderr.

```bash
"$codex_bin" -a never exec --ephemeral -s read-only \
  -c 'model_reasoning_effort="medium"' "$question" </dev/null
```

### Claude Code or Antigravity in the signed-in session

Check `"$claude_bin" auth status` or `"$agy_bin" models` in private. If
signed in over SSH, the selected command below can run directly as `"$@" </dev/null`
in a dedicated Bash shell. If sign-in only works in the user's desktop session,
use the one-time job below. Only target your own logged-in account.

Choose **one** argument list in the worker shell. The first limits
[Claude Code](https://code.claude.com/docs/en/cli-reference) to the Read tool.
The second requests a specific [Antigravity CLI](https://antigravity.google/docs/cli/reference/)
model. Match the model ID to the requested effort. The desktop app's internal
helper expects an existing agent context. Use `agy` for a fresh job. The
Codex and Claude examples leave the model at its configured default. To select
a particular model, pass `--model` and the requested ID before the prompt.

```bash
# Claude Code
set -- "$claude_bin" -p --no-session-persistence --effort medium \
  --permission-mode dontAsk --strict-mcp-config --tools Read \
  --allowedTools Read --output-format json -- "$question"
```

```bash
# Antigravity
set -- "$agy_bin" --model "$neon_model" --effort medium \
  --print-timeout 120s --output-format stream-json \
  --disable-slash-commands -p "$question"
```

### Launch once and collect the result

A shell opened over SSH can have a different login context from the user at
the desktop. A one-time `launchd` job can run the CLI in that user's existing
GUI session. The example uses a private directory and a unique label. It
passes arguments as data and installs nothing at login. Keep prompts free of
secrets. Arguments can appear in process listings and the job definition.

The job declares `ProcessType` as `Interactive`. Without it, macOS treats the
job as background work and coalesces its timers. A headless browser started
from such a job runs a 10 ms page timer at intervals of 50 to 90 ms. Timing
assertions then fail, and WebKit clicks can stall. The effect is strongest with
the display asleep or the lid closed. A browser launched from a plain SSH shell
can also hang at startup, so run browser tests through a job like this one.

For a transport check without starting a model, choose `set -- "$claude_bin" --version`
or `set -- "$agy_bin" models` instead of a task. To run the selected command,
use the worker shell where you set the argument list.

```bash
domain="gui/$(id -u)"
launchctl print "$domain" >/dev/null || exit 1
job=$(mktemp -d "$private/job.XXXXXXXX") || exit 1
label="org.metadatacenter.cedar.${job##*/}"
printf 'Job directory %s\nLabel %s\n' "$job" "$label"
/usr/bin/python3 - "$job" "$label" "$@" <<'PY'
import os, pathlib, plistlib, sys
folder = pathlib.Path(sys.argv[1])
args = sys.argv[3:]
if not args or not os.path.isabs(args[0]) or not os.access(args[0], os.X_OK):
    raise SystemExit("Select an installed CLI using its absolute path")
job = dict(Label=sys.argv[2], ProgramArguments=args, RunAtLoad=True,
           KeepAlive=False, ProcessType="Interactive", WorkingDirectory=os.getcwd(),
           StandardOutPath=str(folder / "stdout"),
           StandardErrorPath=str(folder / "stderr"))
with (folder / "job.plist").open("xb") as output:
    plistlib.dump(job, output)
PY
plutil -lint "$job/job.plist" && launchctl bootstrap "$domain" "$job/job.plist"
```

Keep the directory and label in the coordinator's private task notes. After
reconnecting, restore `job` from those notes and recompute `domain` and `label`
using the lines above. Check status before submitting again. For a running job,
inspect progress privately. Output may contain source excerpts or account data.

```bash
launchctl print "$domain/$label" | awk '/state =/ && !seen++ || /runs =|last exit code =|pid =/'
wc -c "$job/stdout" "$job/stderr"
tail -n 3 "$job/stdout"
```

A successful submission only means macOS accepted the job. Wait for the main
state to stop running and check the last exit code and the CLI result. For
Neon, check the `init` event for the model and working directory, then read
the final `result` event. For Claude, check the JSON result for errors even
if the outer status looks successful. Compare the answer with the source.
For short answers, read the final response over SSH. To retain a copy, run
this in a **second shell on the coordinator**. Set `remote_job` to the exact
directory printed on the worker. The response stream can contain tool output.

```bash
private="$CEDAR_HOME/.cedar/remote-agents"
umask 077
result=$(mktemp "$private/result.XXXXXXXX") || exit 1
scp -F "$private/ssh_config" "cedar-worker:${remote_job:?Set the worker job directory}/stdout" "$result"
```

Back on the worker, confirm the exact job label before cancelling or unloading.
Cancellation can leave edits in the checkout. Inspect them before reassignment.

```bash
launchctl bootout "$domain/$label"
```

Once the job is unloaded and its result has been collected, remove just its
temporary files. Preserve unexpected files for inspection.

```bash
if [ -n "$private" ] && [ "${job%/*}" = "$private" ] && [ -d "$job" ]; then
  rm -- "$job/job.plist" "$job/stdout" "$job/stderr"
  rmdir "$job"
fi
```

## Coordinate implementation work

1. Confirm user authorization for the agent, task and data it will receive. Specify
   the repository, branch, base commit, permitted files, checks, expected output
   and any commit or push limits. For approved edits (unlike the read-only smoke
   examples above), use a scoped writable workspace and keep permission checks enabled.
2. Follow [machine isolation](#machine-isolation). Reserve any shared stack, database or
   test port for one job at a time, and keep builds and long tests separate from latency
   measurements.
3. Record the agent, model, working directory, base commit and job label privately.
   Require the worker to report changed paths, diff or commit ID, checks run,
   failures and remaining work. Delegation grants no authority to publish, release
   or deploy.
4. Inspect the diff against the agreed base for unintended paths, credentials and
   generated files. Run the relevant gates from the [testing runbook](TESTING-RUNBOOK.md),
   integrate and push only as authorized, verify the remote commit, and resynchronize
   clean checkouts before comparing revisions again.

### Host isolation and pushing worker commits

When a task is assigned to a remote worker, keep **all** work strictly isolated on the worker:

- **Never edit, build, test, ingest, or run services on the coordinator** for a worker-assigned
  task. Parallel sessions frequently edit files and run services inside the coordinator's
  `$CEDAR_HOME` checkouts; touching the coordinator's working tree breaks isolation even when
  staging individual files.
- Keep all source edits, `mvnw` / `npm` builds, unit/integration tests, terminology/database
  ingests, and `cedarcli native` service restarts strictly inside the worker's own checkout and
  local stack.
- **When the worker lacks GitHub push credentials**, push verified worker commits from the
  coordinator through a **git bundle and a disposable clone** outside `$CEDAR_HOME/<repo>` so the
  coordinator's shared working tree, index, and branch state are never touched:

```bash
# On the worker (after verifying tests and committing on the worker branch)
bundle=$(mktemp "${CEDAR_HOME:?}/.cedar/remote-agents/push.XXXXXXXX")
git -C "$CEDAR_HOME/<repo>" bundle create "$bundle" origin/<branch>..<branch>
printf '%s\n' "$bundle"
```

```bash
# On the coordinator (pushes without touching $CEDAR_HOME/<repo>)
private="${CEDAR_HOME:?}/.cedar/remote-agents"
remote_bundle="<path printed on worker>"
local_bundle=$(mktemp "$private/recv.XXXXXXXX")
tmp_repo=$(mktemp -d "$private/push-repo.XXXXXXXX")
trap 'rm -rf -- "$local_bundle" "$tmp_repo"' EXIT

scp -F "$private/ssh_config" "cedar-worker:$remote_bundle" "$local_bundle"
remote_url=$(git -C "$CEDAR_HOME/<repo>" remote get-url origin)
git clone --quiet --bare --reference "$CEDAR_HOME/<repo>" "$remote_url" "$tmp_repo"
git -C "$tmp_repo" fetch --quiet "$local_bundle" "refs/heads/<branch>:refs/heads/worker-push"
# If origin moved ahead, stop and reconcile on the worker, rerun checks and collect a new bundle.
git -C "$tmp_repo" merge-base --is-ancestor "refs/heads/<branch>" "refs/heads/worker-push" &&
  git -C "$tmp_repo" push origin "refs/heads/worker-push:refs/heads/<branch>"
```

- **Keep status reports worker-scoped:** When reporting git status, branches, or commits for a
  worker-assigned task, report only the worker's checkout and `origin`—do not mix in local
  uncommitted edits or unrelated commits from the coordinator's working trees.

After the push succeeds, delete the temporary bundle on the worker and advance the worker's
tracking ref (`git fetch origin`). Do not pull or rebase inside the coordinator's `$CEDAR_HOME/<repo>`
checkout unless explicitly asked to work on the coordinator.

## Troubleshooting

| Symptom | Next check |
| --- | --- |
| No route or timeout | Check power, network, the worker's Remote Login setting and the coordinator app's Local Network permission. |
| SSH refuses a host key | Verify the machine and fingerprint through a trusted channel before reconnecting. Keep strict checking enabled. |
| SSH works but a CLI reports signed out | Check sign-in locally. Test the same executable in the user's GUI session. Keep credentials on the worker. |
| GUI session unavailable or bootstrap refused | Check the logged-in user and `launchctl print "gui/$(id -u)"`. Resolve sign-in locally. |
| Neon unavailable | Compare `agy models` in the intended session with the private model ID. Report an unavailable requested model before substituting another. |
| Command missing or job exits immediately | Verify the absolute path, working directory and stderr. SSH and desktop jobs may have different search paths. |
| Browser tests time out or timing assertions fail only on the worker | Check that the job plist sets `ProcessType` to `Interactive`, and that the browser was not launched from a plain SSH shell. |
| Job stalled or connection lost | Reconnect and inspect the original label, output and permission requests. Resolve the specific blocker before retrying. |
