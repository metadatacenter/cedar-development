#!/bin/bash
# ------------------------------------------------------------------------------
# cedar-services.sh — start / stop / monitor the CEDAR app tier without 11 consoles.
#
# Runs the 11 Dropwizard microservices + the 7 frontends, which are named ui-* to keep them
# apart from the like-named microservices: ui-main (the AngularJS monolith) and the two previews
# being split out of it each use a Node host script; the other Angular applications use `ng serve`,
# as detached background processes, each logging to $CEDAR_HOME/log/, PIDs in $CEDAR_HOME/log/run/.
# macOS uses a non-restarting launchd submitted job so the services survive shells whose command
# runner reaps its whole process group; other systems start each service in a session of its own
# with setsid, for the same reason. One `status` view shows PID / port / health / error-count.
# Frontend health probes the served root (they have no Dropwizard /healthcheck). A failed
# Angular compiler still leaves its development server listening, so a port-only check lies.
# The wait after a start asks more of a frontend: the page and everything it loads (frontend_ready.py).
#
# Infra (Keycloak, Mongo, Neo4j, MySQL, Redis, OpenSearch, nginx) is NOT managed here —
# bring that up separately (it is already running in this session).
#
# Usage:
#   ./cedar-services.sh start [name...]     # start all, or only the named services
#   ./cedar-services.sh stop  [name...]     # stop all, or only the named
#   ./cedar-services.sh restart [name...]
#   ./cedar-services.sh status              # one-shot table
#   ./cedar-services.sh status-tsv          # machine-readable status for cedarcli
#   ./cedar-services.sh watch               # refreshing status (Ctrl-C to exit)
#   ./cedar-services.sh logs <name>         # tail -f a service log
#   ./cedar-services.sh health [name...]    # exit 0 only if all selected services are healthy
#   ./cedar-services.sh running              # verified native applications, one per line
#   ./cedar-services.sh running-infra        # host listeners on native infrastructure ports
# ------------------------------------------------------------------------------
export CEDAR_HOME="${CEDAR_HOME:-$HOME/CEDAR}"
SCRIPT_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
# cedarcli hands this script the environment it resolved from the recorded profile, so a caller
# that already has one is trusted. Someone running the script directly gets the same environment
# from the one versioned profile, told which one to load by CEDAR_PROFILE.
if [ "${CEDAR_SERVICES_INSPECT_ONLY:-false}" != true ] && [ -z "${CEDAR_DEVELOP_HOME:-}" ]; then
  NATIVE_PROFILE="$CEDAR_HOME/cedar-development/bin/templates/cedar-profile-native.sh"
  if [ -z "${CEDAR_PROFILE:-}" ]; then
    echo "No CEDAR environment is loaded. Run this through cedarcli, or export CEDAR_PROFILE" >&2
    echo "as develop or server and source $NATIVE_PROFILE first." >&2
    exit 1
  fi
  if ! source "$NATIVE_PROFILE" >/dev/null 2>&1; then
    echo "Cannot load native CEDAR profile: $NATIVE_PROFILE" >&2
    exit 1
  fi
fi
# Reads the major version a JDK reports, from either the modern "21.0.2" or the legacy "1.8.0_202"
# spelling. Echoes nothing when the binary will not run or says nothing a version can be read from.
java_major_version() {
  local first release
  first=$("$1" -version 2>&1 | head -1) || return 1
  case "$first" in *\"*\"*) ;; *) return 1 ;; esac
  release=${first#*\"}; release=${release%%\"*}
  case "$release" in
    1.*) release=${release#1.} ;;
  esac
  release=${release%%.*}; release=${release%%-*}
  case "$release" in ''|*[!0-9]*) return 1 ;; esac
  echo "$release"
}
if [ "${CEDAR_SERVICES_INSPECT_ONLY:-false}" != true ]; then
  # The JDK comes from the caller. cedarcli resolves it per platform; a login shell exports it.
  # The major is the one cedar-cli's toolchain.json declares.
  CEDAR_REQUIRED_JAVA=21
  if [ -z "${JAVA_HOME:-}" ] && [ -x /usr/libexec/java_home ]; then
    export JAVA_HOME="$(/usr/libexec/java_home -v "$CEDAR_REQUIRED_JAVA" 2>/dev/null)"
  fi
  if [ -z "${JAVA_HOME:-}" ]; then
    echo "JAVA_HOME is not set, and CEDAR needs JDK $CEDAR_REQUIRED_JAVA" >&2
    exit 1
  fi
  # Hold the value to what the message above promises. Only $JAVA_HOME/bin joins PATH below, so a
  # value with no JDK behind it contributes nothing, java resolves from a later entry, and the
  # service runs on a JDK nobody chose. Keycloak and OpenSearch do not survive the newer ones, and
  # that failure arrives later as strange behaviour rather than here as a refusal to start.
  if [ ! -x "$JAVA_HOME/bin/java" ]; then
    echo "JAVA_HOME has no java to run, and CEDAR needs JDK $CEDAR_REQUIRED_JAVA: $JAVA_HOME" >&2
    exit 1
  fi
  CEDAR_JAVA_MAJOR=$(java_major_version "$JAVA_HOME/bin/java")
  if [ "$CEDAR_JAVA_MAJOR" != "$CEDAR_REQUIRED_JAVA" ]; then
    echo "CEDAR needs JDK $CEDAR_REQUIRED_JAVA, and $JAVA_HOME reports ${CEDAR_JAVA_MAJOR:-no version this can read}" >&2
    exit 1
  fi
fi
# Preserve the CLI's selected Node ahead of Homebrew's unversioned Node.
PATH="${JAVA_HOME:+$JAVA_HOME/bin:}$PATH:/opt/homebrew/bin"
# CVE-2026-114938 (Java4Shell): on x86-64 CPUs with AVX-512 VBMI, HotSpot's Base64 decode intrinsic
# writes past its buffer when handed a crafted string, and JDK 17.0.6 and later carry it. With the
# intrinsic off, decoding runs the plain Java loop instead. Every server JVM this controller starts
# gets the flag; drop it only once every host runs a JDK that has the fix.
CEDAR_JVM_MITIGATIONS="-XX:-UseBASE64Intrinsics"
# The Python toolchain.json declares, which cedarcli resolves and passes as CEDAR_PYTHON; a direct
# run of this script falls back to whatever python3 the shell offers.
CEDAR_PY="${CEDAR_PYTHON:-python3}"
# Loopback is safest for the native-only stack. Set this to 0.0.0.0 when Docker nginx must proxy
# to the native Angular development servers through host.docker.internal.
CEDAR_FRONTEND_BIND_HOST="${CEDAR_FRONTEND_BIND_HOST:-127.0.0.1}"

RUN="$CEDAR_HOME/log/run"
LOGDIR="$CEDAR_HOME/log"
mkdir -p "$RUN" "$LOGDIR"

# name  app_port  admin_port   (admin_port 0 => not a Dropwizard service, check app_port only)
SERVICES=(
  "group 9009 9109"
  "messaging 9012 9112"
  "repo 9002 9102"
  "resource 9007 9107"
  "artifact 9001 9101"
  "terminology 9004 9104"
  "user 9005 9105"
  "worker 9011 9111"
  "openview 9013 9113"
  "monitor 9014 9114"
  "bridge 9015 9115"
  "ui-main 4200 0"
  "ui-workspace 4201 0"
  "ui-designer 4202 0"
  "ui-openview 4220 0"
  "ui-content 4240 0"
  "ui-monitoring 4300 0"
  "ui-bridging 4340 0"
)

# These are the host ports used by the native infrastructure tier. The inspection command below
# reports anything outside Docker that is listening on them. Some services (notably Homebrew
# MySQL, Redis and nginx) have no CEDAR-specific process marker, so the occupied port is the only
# reliable fact available when deciding whether a Docker topology can start safely.
INFRASTRUCTURE_PORTS=(
  "nginx-http 80"
  "nginx-https 443"
  "mongodb 27017"
  "mysql 3306"
  "redis 6379"
  "opensearch 9200"
  "neo4j-http 7474"
  "neo4j-bolt 7687"
  "keycloak 8080"
)

# Source directory for every frontend. ui-main remains the production-safe monolith while
# ui-workspace and ui-designer, the two halves being extracted from it, run beside it.
fe_dir() {
  case "$1" in
    ui-main)       echo "$CEDAR_HOME/cedar-template-editor" ;;
    ui-workspace)  echo "$CEDAR_HOME/cedar-workspace" ;;
    ui-designer)   echo "$CEDAR_HOME/cedar-template-designer" ;;
    ui-openview)   echo "$CEDAR_HOME/cedar-openview/cedar-openview-src" ;;
    ui-content)    echo "$CEDAR_HOME/cedar-content-distribution" ;;
    ui-monitoring) echo "$CEDAR_HOME/cedar-monitoring/cedar-monitoring-src" ;;
    ui-bridging)   echo "$CEDAR_HOME/cedar-bridging/cedar-bridging-src" ;;
  esac
}

svc_field() { local n=$1 f=$2; for s in "${SERVICES[@]}"; do set -- $s; [ "$1" = "$n" ] && { echo "${!f}"; return; }; done; }
app_port()  { svc_field "$1" 2; }
admin_port(){ svc_field "$1" 3; }
pidfile()   { echo "$RUN/$1.pid"; }
logfile()   { case "$1" in ui-*) echo "$LOGDIR/$1.log";; *) echo "$LOGDIR/cedar-$1-server.log";; esac; }
# Every service writes two logs. The one above is its standard output and error, which carries the
# console appender plus everything the JVM and its libraries print before logback exists and
# whatever a failing launcher reports, and which start truncates. The one below is the Dropwizard
# file appender named in each config.yml: logging events only, but it survives restarts and
# rotates daily, so an earlier run's history is still there. Frontends declare no appender.
dropwizard_logfile() { case "$1" in ui-*) echo "";; *) echo "$LOGDIR/cedar-$1-server/dropwizard.log";; esac; }
log_error_count() {
  local log=$1
  [ -r "$log" ] || { echo 0; return; }
  # Count error events, not arbitrary occurrences of words such as "Exception". A WARN emitted by
  # CedarCedarExceptionMapper is still a WARN, and stack-trace lines belong to the ERROR record that
  # introduced them rather than being additional errors of their own.
  awk '/^ERROR([[:space:]]|$)/ { count++ } END { print count + 0 }' "$log"
}
# bash opens the socket itself, so this needs no nc. The two nc builds spell the connect timeout
# differently and each rejects the other's flag outright, which made a single spelling of this check
# wrong on one of the two systems CEDAR runs on. Loopback accepts or refuses at once, so the timeout
# the flag provided is not needed here.
port_open() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
# Beside its application port, a Dropwizard service listens on its admin port. A frontend listens
# on no other port.
auxiliary_ports() {
  local admin; admin=$(admin_port "$1")
  [ "$admin" != 0 ] && echo "$admin"
}

# Whoever is actually listening, pidfile or not. A listener is never assumed to be CEDAR merely
# because it owns a CEDAR port: Docker Desktop proxies many published ports through one host process,
# and killing that process takes down the entire Docker daemon.
port_owner() { lsof -ti "tcp:$1" -sTCP:LISTEN 2>/dev/null | head -1; }
port_owners() { lsof -nP -tiTCP:"$1" -sTCP:LISTEN 2>/dev/null | sort -nu; }
process_command() { ps -p "$1" -o command= 2>/dev/null; }
process_alive() { kill -0 "$1" 2>/dev/null; }
# Ask each system in its own spelling, and take the first answer that is actually a number. Exit
# status alone is not enough to choose between them: GNU stat reads -f as "describe the filesystem"
# and succeeds, so a chain that trusted the status would report a mount point as a modification time.
first_epoch() {
  local value
  for value in "$@"; do
    case "$value" in ''|*[!0-9]*) ;; *) echo "$value"; return 0 ;; esac
  done
  return 1
}
file_mtime() {
  first_epoch "$(stat -c %Y "$1" 2>/dev/null)" "$(stat -f %m "$1" 2>/dev/null)"
}
process_start_epoch() {
  local started; started=$(ps -o lstart= -p "$1" 2>/dev/null) || return 1
  [ -n "$started" ] || return 1
  first_epoch "$(date -j -f '%a %b %e %T %Y' "$started" +%s 2>/dev/null)" \
              "$(date -d "$started" +%s 2>/dev/null)"
}
process_cwd() { lsof -a -p "$1" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1; }

is_docker_port_forwarder() {
  local command
  command=$(process_command "$1")
  case "$command" in
    *com.docker.backend*|*Docker.app*|*docker-proxy*|*rootlesskit*|*vpnkit*|*gvproxy*|*podman*) return 0 ;;
  esac
  return 1
}

# Artifact is deliberately private to cedarnet and therefore has no host listener to inspect. A
# direct container check lets status describe its owner without pretending that this native script
# can assess the container's health. Keep the Compose project check so an unrelated container that
# happens to use the same name is not accepted as CEDAR.
docker_service_running() {
  local name=$1 container project details
  case "$name" in
    artifact) container="server-artifact"; project="cedar-microservices" ;;
    *) return 1 ;;
  esac
  command -v docker >/dev/null 2>&1 || return 1
  details=$(docker inspect --format '{{.State.Running}} {{index .Config.Labels "com.docker.compose.project"}}' "$container" 2>/dev/null) || return 1
  [ "$details" = "true $project" ]
}

is_service_process() {
  local name=$1 pid=$2 command cwd expected prefix
  command=$(process_command "$pid")
  [ -n "$command" ] || return 1
  case "$name" in
    ui-*)
      expected=$(fe_dir "$name")
      [ -n "$expected" ] || return 1
      cwd=$(process_cwd "$pid")
      case "$cwd" in "$expected"|"$expected"/*) ;; *) return 1 ;; esac
      case "$command" in *gulp*|*"ng serve"*|*node*|*npm*) return 0 ;; esac
      ;;
    *)
      # A service runs a copy of its jar (running_jar_of). One started before it did runs the jar in
      # target/, and is still a CEDAR process that start and stop must recognize.
      prefix="$CEDAR_HOME/cedar-${name}-server/cedar-${name}-server-application/target/cedar-${name}-server-application-"
      case "$command" in *"$prefix"*.jar*) return 0 ;; esac
      prefix="$RUN/jars/cedar-${name}-server-application-"
      case "$command" in *"$prefix"*.jar*) return 0 ;; esac
      ;;
  esac
  return 1
}

service_port_owner() {
  local name=$1 port=$2 pid
  while read -r pid; do
    [ -n "$pid" ] || continue
    if is_service_process "$name" "$pid"; then
      echo "$pid"
      return 0
    fi
  done < <(port_owners "$port")
  return 1
}

process_summary() {
  local command
  command=$(process_command "$1")
  command=${command//$'\n'/ }
  printf '%s' "${command:0:160}"
}

# npm/gulp commonly has a non-listening wrapper above the Node process that owns the port. Killing
# only the listener can leave that wrapper alive long enough to replace it. Stop the wrapper when it
# is recognisably part of the same frontend, but never climb into an interactive shell or terminal.
listener_root() {
  local owner=$1 parent command
  parent=$(ps -o ppid= -p "$owner" 2>/dev/null | tr -d ' ')
  [ -n "$parent" ] && [ "$parent" -gt 1 ] || { echo "$owner"; return; }
  command=$(ps -o command= -p "$parent" 2>/dev/null)
  case "$command" in
    *"npm exec gulp"*|*"npx gulp"*|*"ng serve"*|*"node"*"gulp"*) echo "$parent" ;;
    *) echo "$owner" ;;
  esac
}

# A pid that has exited, is exiting, or exited without being reaped is the process we meant to stop
# seen one snapshot later. `is_service_process` cannot recognise it: identity is read from the
# command line, and an exiting process no longer has one -- macOS shows it as `(java)`. So ask about
# its state rather than its identity. macOS marks a process still tearing down with `E`, and one
# awaiting its parent with `Z`.
process_exiting() {  # true when the pid is gone, exiting or a zombie
  local pid=$1 state
  kill -0 "$pid" 2>/dev/null || return 0
  state=$(ps -o stat= -p "$pid" 2>/dev/null | tr -d ' ')
  [ -n "$state" ] || return 0
  case "$state" in E*|Z*) return 0 ;; esac
  return 1
}

verified_listener_root() {
  local name=$1 owner=$2 root
  root=$(listener_root "$owner")
  if is_service_process "$name" "$root"; then echo "$root"; else echo "$owner"; fi
}

terminate_tree() {
  local pid=$1 child
  for child in $(pgrep -P "$pid" 2>/dev/null); do terminate_tree "$child"; done
  kill -TERM "$pid" 2>/dev/null || true
}

# A JVM that is already shutting down loses its command line before it releases its port, so the
# pid stop_one recognised a moment earlier can fail recognition here. It is exiting, not foreign:
# signalling it is unnecessary and refusing it reports a stop that is in fact completing. Only a
# live process that is not the service is refused.
stop_port_processes() {
  local name=$1 port=$2 managed=$3 owner root attempt
  if [ -n "$managed" ] && kill -0 "$managed" 2>/dev/null; then
    if is_service_process "$name" "$managed"; then
      root=$(verified_listener_root "$name" "$managed")
      terminate_tree "$root"
    elif ! process_exiting "$managed"; then
      echo "  $name: REFUSED TO STOP pid $managed — it is not the expected CEDAR process: $(process_summary "$managed")" >&2
      return 1
    fi
  fi
  attempt=0
  while owner=$(port_owner "$port") && [ -n "$owner" ] && [ "$attempt" -lt 20 ]; do
    if is_service_process "$name" "$owner"; then
      root=$(verified_listener_root "$name" "$owner")
      terminate_tree "$root"
    elif ! process_exiting "$owner"; then
      echo "  $name: REFUSED TO STOP port $port owner pid $owner — it is not the expected CEDAR process: $(process_summary "$owner")" >&2
      return 1
    fi
    sleep 0.5
    attempt=$((attempt+1))
  done
  owner=$(port_owner "$port")
  if [ -n "$owner" ] && process_exiting "$owner"; then
    attempt=0
    while port_open "$port" && [ "$attempt" -lt 10 ]; do sleep 0.5; attempt=$((attempt+1)); done
    port_open "$port" || return 0
    owner=$(port_owner "$port")
  fi
  if [ -n "$owner" ]; then
    if ! is_service_process "$name" "$owner"; then
      echo "  $name: REFUSED TO KILL port $port owner pid $owner — it is not the expected CEDAR process: $(process_summary "$owner")" >&2
      return 1
    fi
    root=$(verified_listener_root "$name" "$owner")
    kill -KILL "$root" 2>/dev/null || true
    sleep 0.5
  fi
  ! port_open "$port"
}

stop_auxiliary_processes() {
  local name=$1 port owner root result=0 attempt
  while read -r port; do
    [ -n "$port" ] || continue
    owner=$(port_owner "$port")
    [ -n "$owner" ] || continue
    if ! is_service_process "$name" "$owner"; then
      # lsof and ps are separate snapshots. The JVM may have exited between them after the
      # application-port stop, leaving an empty command or a zombie. A closed port needs no kill.
      #
      # Wait for it the way the matched path below does. The single snapshot this used to take was
      # read before any wait, so a port closing a moment later was still reported as a refusal --
      # and the refusal named the pid stopped one line earlier, described as "not the expected CEDAR
      # process" while being exactly that process, already dead. That is noise on every stop, and
      # noise on every stop is how a real refusal goes unread.
      attempt=0
      while port_open "$port" && process_exiting "$owner" && [ "$attempt" -lt 10 ]; do
        sleep 0.2; attempt=$((attempt+1))
      done
      port_open "$port" || continue
      if process_exiting "$owner"; then
        echo "  $name: auxiliary port $port owner pid $owner has exited; its port is closing."
        continue
      fi
      echo "  $name: REFUSED TO STOP auxiliary port $port owner pid $owner — it is not the expected CEDAR process: $(process_summary "$owner")" >&2
      result=1
      continue
    fi
    root=$(verified_listener_root "$name" "$owner")
    terminate_tree "$root"
    attempt=0
    while port_open "$port" && [ "$attempt" -lt 10 ]; do sleep 0.2; attempt=$((attempt+1)); done
    if port_open "$port"; then
      # The TERM wait can outlive its owner. Never signal the cached PID/root when a different
      # process may now own this port; a still-open port without a verifiable owner also fails.
      owner=$(port_owner "$port")
      if [ -z "$owner" ] || ! is_service_process "$name" "$owner"; then
        port_open "$port" || continue
        echo "  $name: REFUSED TO KILL auxiliary port $port — its current owner is not the expected CEDAR process${owner:+ (pid $owner)}" >&2
        result=1
        continue
      fi
      root=$(verified_listener_root "$name" "$owner")
      kill -KILL "$root" 2>/dev/null || true
      attempt=0
      while port_open "$port" && [ "$attempt" -lt 10 ]; do sleep 0.2; attempt=$((attempt+1)); done
    fi
    if port_open "$port"; then
      echo "  $name: FAILED TO STOP auxiliary port $port (pid $owner)" >&2
      result=1
    else
      echo "  stopped stale $name process on auxiliary port $port (pid $owner)"
    fi
  done < <(auxiliary_ports "$name")
  return "$result"
}

remove_launchd_job() {
  local name=$1 label="org.metadatacenter.cedar.native.$1" attempt
  [ "$(uname -s)" = Darwin ] || return 1
  if launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1; then
    launchctl remove "$label" >/dev/null 2>&1 || return 1
    # Removal is asynchronous. An immediate submit can otherwise observe the retiring job, reuse
    # its PID in the pidfile, and leave no replacement once launchd finishes the old removal. The
    # job stays listed until its JVM exits, and a Dropwizard shutdown can take several seconds.
    for ((attempt = 0; attempt < 100; attempt++)); do
      launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1 || return 0
      sleep 0.1
    done
    echo "  $name: launchd job did not finish stopping" >&2
    return 1
  fi
  return 1
}

launchd_job_pid() {
  local name=$1 label="org.metadatacenter.cedar.native.$1"
  launchctl print "gui/$(id -u)/$label" 2>/dev/null |
      sed -n 's/^[[:space:]]*pid = \([0-9][0-9]*\)$/\1/p' | head -1
}

jar_of() { echo "$CEDAR_HOME/cedar-$1-server/cedar-$1-server-application/target/cedar-$1-server-application-${CEDAR_VERSION}.jar"; }

# The jar a microservice's process runs: a copy of the build, never the build itself. Maven rewrites
# the jar in target/ in place, under any process reading it, and a JVM whose jar changes beneath it
# fails to load every class it had not loaded yet, so a build in a service's repository used to break
# the running service. A build cannot reach the copy. BINARY still compares the process with the
# build in target/, so STALE says that a newer build exists, not that the process is damaged.
running_jar_of() { echo "$RUN/jars/cedar-$1-server-application-${CEDAR_VERSION}.jar"; }

# Copies a microservice's build to the path its process runs, and echoes that path. The copy is made
# under a temporary name and renamed into place, so a process still running an earlier copy keeps the
# file it opened. On APFS the copy is a clone, which takes no space until the build is rewritten. The
# service's copies of other versions are removed; a process still running one keeps its open file.
stage_running_jar() {
  local name=$1 built running staging
  built=$(jar_of "$name")
  running=$(running_jar_of "$name")
  staging="$running.$$"
  mkdir -p "$RUN/jars" || return 1
  if ! cp -c "$built" "$staging" 2>/dev/null && ! cp "$built" "$staging"; then
    rm -f "$staging"
    return 1
  fi
  mv -f "$staging" "$running" || { rm -f "$staging"; return 1; }
  local other
  for other in "$RUN/jars/cedar-$name-server-application-"*.jar; do
    [ "$other" = "$running" ] || rm -f "$other"
  done
  echo "$running"
}

# Two frontends take the Embeddable Editor from npm, the Workbench monolith and the Workspace half
# extracted from it, and in each a gulp task copies the bundle out of node_modules into the tree
# gulp serves. The bytes therefore travel two hops that git never observes, because the served copy
# is ignored. A pin that moved without a reinstall, or a reinstall without a copy, leaves the
# previous editor on screen while package.json, the lock and the release ledger all name the new
# one. Check both hops, in both frontends.
cee_version() {  # echoes the version $1 records for CEE, under package key $2 or at the top level
  "$CEDAR_PY" - "$1" "$2" <<'CEEPY' 2>/dev/null
import json, sys
path, key = sys.argv[1], sys.argv[2]
try:
    doc = json.load(open(path))
except Exception:
    raise SystemExit(1)
node = doc.get("packages", {}).get(key, {}) if key else doc
print(node.get("version", ""))
CEEPY
}

deps_stale() {  # true when a frontend's installed dependencies predate its lockfile
  # npm rewrites node_modules/.package-lock.json on every install, so comparing it against the
  # checked-in package-lock.json says whether this checkout has been installed since the lockfile
  # last moved. A toolchain change lands as a lockfile change, and a checkout that has not been
  # reinstalled then fails at launch with an error naming a missing builder rather than npm -- after
  # which the launcher waits out its whole readiness budget for a process that died immediately.
  local root lock installed
  root=$(fe_dir "$1")
  lock="$root/package-lock.json"
  installed="$root/node_modules/.package-lock.json"
  [ -f "$lock" ] || return 1            # not an npm-managed checkout; nothing to compare
  [ -f "$installed" ] || return 0       # never installed
  [ "$lock" -nt "$installed" ]
}

serves_cee() {  # true for the frontends whose checkout embeds the Editor from node_modules
  case "$1" in ui-main|ui-workspace) return 0 ;; *) return 1 ;; esac
}

cee_of() {  # echoes current|STALE|- for the Embeddable Editor frontend $1 serves
  local root want have
  root=$(fe_dir "$1")
  local lock="$root/package-lock.json"
  local manifest="$root/node_modules/cedar-embeddable-editor/package.json"
  local bundle="cedar-embeddable-editor.js"
  if [ "$1" = "ui-workspace" ] && [ -f "$root/node_modules/cedar-embeddable-editor/cedar-embeddable-editor.host-fonts.js" ]; then
    bundle="cedar-embeddable-editor.host-fonts.js"
  fi
  local installed="$root/node_modules/cedar-embeddable-editor/$bundle"
  local servedjs="$root/app/third_party_components/cedar-embeddable-editor/$bundle"
  command -v "$CEDAR_PY" >/dev/null 2>&1 || { echo '-'; return; }
  [ -f "$lock" ] || { echo '-'; return; }          # not an npm-managed checkout; nothing to compare
  [ -f "$manifest" ] && [ -f "$installed" ] && [ -f "$servedjs" ] || { echo STALE; return; }
  # Development reactor artifacts are an alternative to release pins, not stale packages.
  # Verify the immutable tarball, npm's install provenance and both copies of the bundle.
  if [ "${CEDAR_PROFILE:-}" = develop ] && "$CEDAR_PY" "$CEDAR_DEVELOP_HOME/ops/runtime/frontend_reactor_runtime.py" "$CEDAR_HOME" "$root"; then
    echo current
    return
  fi
  want=$(cee_version "$lock" node_modules/cedar-embeddable-editor)
  have=$(cee_version "$manifest" '')
  [ -n "$want" ] && [ -n "$have" ] || { echo '-'; return; }
  [ "$want" = "$have" ] || { echo STALE; return; } # the lock moved and npm ci never ran
  cmp -s "$installed" "$servedjs" || { echo STALE; return; }  # npm ci ran and copy:cee never did
  echo current
}

# A service can be healthy and still be serving code from before the last build, which makes a green
# gate meaningless. Compare when the process started against when its jar was written. A process that
# answers while no jar for the configured version exists is older still: a version change left it up,
# and it serves a version nothing here can rebuild or restart into, so it is MISSING, not unknown.
binary_of() {  # echoes current|STALE|MISSING|- for a service and the pid serving it
  local name=$1 pid=$2 jar j_epoch p_epoch
  if serves_cee "$name"; then cee_of "$name"; return; fi
  case "$name" in
    ui-*) echo '-'; return ;;
  esac
  jar=$(jar_of "$name")
  [ -n "$pid" ] || { echo '-'; return; }
  [ -f "$jar" ] || { echo MISSING; return; }
  p_epoch=$(process_start_epoch "$pid") || { echo '-'; return; }
  j_epoch=$(file_mtime "$jar") || { echo '-'; return; }
  if [ "$j_epoch" -gt "$p_epoch" ]; then echo STALE; else echo current; fi
}

scope_artifact_service_credentials() {
  case "$1" in
    artifact) ;;
    resource|worker) unset CEDAR_ARTIFACT_SERVICE_PREVIOUS_API_KEY ;;
    *) unset CEDAR_ARTIFACT_SERVICE_API_KEY CEDAR_ARTIFACT_SERVICE_PREVIOUS_API_KEY ;;
  esac
}

run_one_foreground() {
  local name=$1 app; app=$(app_port "$name")
  scope_artifact_service_credentials "$name"
  case "$name" in
    ui-main)
      local dir; dir=$(fe_dir "$name")
      cd "$dir" || return 1
      exec gulp ;;
    ui-workspace|ui-designer)
      local dir; dir=$(fe_dir "$name")
      cd "$dir" || return 1
      export CEDAR_FRONTEND_PORT="$app"
      export CEDAR_WORKSPACE_FRONTEND_URL="${CEDAR_WORKSPACE_FRONTEND_URL:-https://workspace.${CEDAR_HOST}}"
      export CEDAR_TEMPLATE_DESIGNER_FRONTEND_URL="${CEDAR_TEMPLATE_DESIGNER_FRONTEND_URL:-https://designer.${CEDAR_HOST}}"
      if [[ "$name" == ui-workspace ]]; then
        exec node tools/workspace.mjs start
      fi
      exec node scripts/designer.mjs start ;;
    ui-openview|ui-content|ui-monitoring|ui-bridging)
      local dir ng; dir=$(fe_dir "$name")
      cd "$dir" || return 1
      # npm ci replaces node_modules in place. If a build runs while this development server is
      # live, Angular can persist a module graph assembled during that replacement; a restart then
      # reuses it and fails compilation even though the completed lock install is sound. The cache
      # is generated and ignored, so every managed start rebuilds it from the stable dependency
      # tree. Prefer the CLI locked by the application; cedar-content-distribution predates that
      # convention and retains the established host CLI fallback.
      ng="./node_modules/.bin/ng"
      [ -x "$ng" ] || ng=$(command -v ng)
      [ -n "$ng" ] || { echo "$name: Angular CLI is not installed" >&2; return 1; }
      "$ng" cache clean || return 1
      exec "$ng" serve --port "$app" --host "$CEDAR_FRONTEND_BIND_HOST" ;;
    *)
      # The copy is taken after this process started, so a build it missed was written after the
      # process started, and the service shows as STALE.
      local jar
      jar=$(stage_running_jar "$name") || { echo "$name: could not copy $(jar_of "$name") to $(running_jar_of "$name")" >&2; return 1; }
      local cfg="$CEDAR_HOME/cedar-$name-server/cedar-$name-server-application/src/main/resources/config.yml"
      # Terminology local-store cutover: when CEDAR_TERMINOLOGY_STORE_CATALOG is set (in the profile),
      # serve the allowlisted ontologies from the local SQLite store, BioPortal for the rest. Scoped to
      # this service so the -D overrides do not touch other JVMs. Unset the env var to revert to proxy.
      local opts=""
      local -a policy_opts=()
      if [ "$name" = "terminology" ] && [ -n "${CEDAR_TERMINOLOGY_LOCAL_IDENTIFIER_ONTOLOGIES:-}" ] && [ -z "${CEDAR_TERMINOLOGY_STORE_CATALOG:-}" ]; then
        echo "Local terminology identifiers require a store catalog" >&2
        return 1
      fi
      if [ "$name" = "terminology" ] && [ -n "$CEDAR_TERMINOLOGY_STORE_CATALOG" ]; then
        local policy="$(dirname "$CEDAR_TERMINOLOGY_STORE_CATALOG")/cedar-terminology.yml"
        if [[ -f "$policy" && "${CEDAR_JAVA_OPTS:-}" != *-Dcedar.config.terminology.policyFile=* ]]; then
          policy_opts=("-Dcedar.config.terminology.policyFile=$policy")
        fi
        opts="-DterminologyStore.catalogPath=$CEDAR_TERMINOLOGY_STORE_CATALOG -DterminologyStore.localOntologies=$CEDAR_TERMINOLOGY_LOCAL_ONTOLOGIES"
        [ -n "$CEDAR_TERMINOLOGY_LOCAL_ROOTS_ONTOLOGIES" ] && opts="$opts -DterminologyStore.localRootsOntologies=$CEDAR_TERMINOLOGY_LOCAL_ROOTS_ONTOLOGIES"
        [ -n "${CEDAR_TERMINOLOGY_LOCAL_IDENTIFIER_ONTOLOGIES:-}" ] && opts="$opts -DterminologyStore.localIdentifierOntologies=$CEDAR_TERMINOLOGY_LOCAL_IDENTIFIER_ONTOLOGIES"
        [ -n "$CEDAR_TERMINOLOGY_LOCAL_ONLY" ] && opts="$opts -DterminologyStore.localOnly=$CEDAR_TERMINOLOGY_LOCAL_ONLY"
        # The cross-snapshot search index, which POST /search and /search/hierarchy need. Its own
        # variable because it is its own file: the catalog can be served without it, and those two
        # endpoints then report themselves unavailable rather than answering from BioPortal.
        [ -n "$CEDAR_TERMINOLOGY_STORE_INDEX" ] && opts="$opts -DterminologyStore.searchIndexPath=$CEDAR_TERMINOLOGY_STORE_INDEX"
      fi
      # CEDAR_JAVA_OPTS carries whitespace-separated JVM flags for every server, under the name the
      # Docker entrypoint already reads. It follows the mitigations so that it can override them.
      exec java $CEDAR_JVM_MITIGATIONS ${CEDAR_JAVA_OPTS:-} $opts "${policy_opts[@]}" -jar "$jar" server "$cfg" ;;
  esac
}

start_one() {
  local name=$1 app p owner; app=$(app_port "$name"); local log; log=$(logfile "$name")
  p=$(cat "$(pidfile "$name")" 2>/dev/null)
  if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then
    if is_service_process "$name" "$p"; then
      echo "  $name: already running (pid $p)"
      return 0
    fi
    echo "  $name: ignoring stale pidfile for unrelated live pid $p" >&2
    rm -f "$(pidfile "$name")"
  fi
  if port_open "$app"; then
    owner=$(port_owner "$app")
    if [ -n "$owner" ] && is_service_process "$name" "$owner"; then
      echo "  $name: native process already owns port $app (pid $owner, no pidfile)"
      return 0
    fi
    if [ -n "$owner" ]; then
      echo "  $name: REFUSED TO START — port $app belongs to non-CEDAR pid $owner: $(process_summary "$owner")" >&2
    else
      echo "  $name: REFUSED TO START — port $app is occupied and its owner could not be identified" >&2
    fi
    return 1
  fi
  local auxiliary owner
  while read -r auxiliary; do
    [ -n "$auxiliary" ] || continue
    if port_open "$auxiliary"; then
      owner=$(port_owner "$auxiliary")
      if [ -n "$owner" ] && is_service_process "$name" "$owner"; then
        echo "  $name: REFUSED TO START — stale CEDAR pid $owner owns auxiliary port $auxiliary; run stop first" >&2
      elif [ -n "$owner" ]; then
        echo "  $name: REFUSED TO START — auxiliary port $auxiliary belongs to non-CEDAR pid $owner: $(process_summary "$owner")" >&2
      else
        echo "  $name: REFUSED TO START — auxiliary port $auxiliary is occupied and its owner could not be identified" >&2
      fi
      return 1
    fi
  done < <(auxiliary_ports "$name")
  case "$name" in
    ui-*)
      local dir; dir=$(fe_dir "$name")
      [ -d "$dir" ] || { echo "  $name: SRC MISSING ($dir) — skip"; return 1; }
      if deps_stale "$name"; then
        # The condition is exact and its repair is the same command every time, so the start can
        # carry it out rather than hand it back. A release rewrites every frontend lockfile at
        # once, and refusing seven starts in a row for seven identical reasons leaves the
        # operator running the same command seven times to learn nothing.
        #
        # Still opt-in: `npm ci` deletes node_modules and reinstalls it, which takes minutes per
        # checkout, and a start is not where somebody expects to wait for that unless they asked.
        if [ "${CEDAR_REFRESH_STALE_DEPENDENCIES:-}" = 1 ]; then
          echo "  $name: installing the dependencies its moved lockfile left behind"
          : > "$log"
          # CEDAR_HOME is unset for the install: a checkout that resolves a sibling through it
          # picks up the workspace clone rather than its own dependency. cedar-cli's rule runs it
          # again if npm dropped an optional dependency after a failed download.
          # -P keeps the script's folder off sys.path: its sibling package `operator` would shadow
          # the standard library's, which Python 3.15's collections imports at startup.
          if ! (cd "$dir" && env -u CEDAR_HOME "$CEDAR_PY" -P "$CEDAR_HOME/cedar-cli/org/metadatacenter/npm_install.py" \
                  npm ci --no-audit --no-fund >> "$log" 2>&1); then
            echo "  $name: REFUSED TO START — npm ci failed; see $log" >&2
            return 1
          fi
          if deps_stale "$name"; then
            echo "  $name: REFUSED TO START — npm ci left node_modules older than the lockfile" >&2
            return 1
          fi
        else
          echo "  $name: node_modules is older than package-lock.json — start again with" \
               "--refresh-dependencies, or run (cd $dir && npm ci)"
          return 1
        fi
      fi
      if [ "${CEDAR_PROFILE:-}" = develop ]; then
        if ! "$CEDAR_PY" "$CEDAR_DEVELOP_HOME/ops/runtime/frontend_reactor_runtime.py" sync "$CEDAR_HOME" "$dir"; then
          echo "  $name: REFUSED TO START — installing reactor components failed" >&2
          return 1
        fi
      fi ;;
    *)
      local jar; jar=$(jar_of "$name")
      local cfg="$CEDAR_HOME/cedar-$name-server/cedar-$name-server-application/src/main/resources/config.yml"
      [ -f "$jar" ] || { echo "  $name: JAR MISSING ($jar) — build it first"; return 1; }
      [ -f "$cfg" ] || { echo "  $name: CONFIG MISSING ($cfg)"; return 1; } ;;
  esac

  if [ "$(uname -s)" = Darwin ]; then
    local label="org.metadatacenter.cedar.native.$name" attempt
    remove_launchd_job "$name" >/dev/null 2>&1 || true
    # launchctl's -o/-e files append by default; retain the old nohup launcher's one-log-per-run
    # behavior so status does not attribute an earlier process's errors to the current binary.
    : > "$log"
    # launchd starts a submitted job from its own environment and not this shell's, so the child
    # arrives with no CEDAR variables at all and loads the profile for itself. Name which one it
    # is, since nothing may guess that on the host's behalf.
    if [ -z "${CEDAR_PROFILE:-}" ]; then
      echo "  $name: CEDAR_PROFILE is not set, and launchd cannot inherit this shell's environment" >&2
      return 1
    fi
    launchctl submit -l "$label" -o "$log" -e "$log" -- /bin/bash -c \
      'export CEDAR_HOME="$1" CEDAR_PROFILE="$2" PATH="$5" JAVA_HOME="$6"; exec "$3" run-one "$4"' \
      cedar-launchd-run "$CEDAR_HOME" "$CEDAR_PROFILE" "$SCRIPT_PATH" "$name" "$PATH" "$JAVA_HOME" || return 1
    p=""
    for attempt in 1 2 3 4 5; do
      p=$(launchd_job_pid "$name")
      [ -n "$p" ] && break
      sleep 0.2
    done
    [ -n "$p" ] || { echo "  $name: launchd did not report a child PID" >&2; return 1; }
  else
    # A background job of this script shares its process group, and so the group of the cedarcli
    # command that ran it. When that command is interrupted, it terminates its whole group, and a
    # closed terminal signals the group in the foreground. Either way every service it had just
    # started went with it, killed in Jetty's graceful stop, so no log recorded why. setsid gives
    # each service a session and a group of its own, which neither reaches. A background job is
    # never a group leader, so setsid runs in place of it and $! remains the service's PID.
    if command -v setsid >/dev/null 2>&1; then
      setsid nohup "$SCRIPT_PATH" run-one "$name" </dev/null >"$log" 2>&1 &
    else
      nohup "$SCRIPT_PATH" run-one "$name" </dev/null >"$log" 2>&1 &
    fi
    p=$!
  fi
  # A PID proves only that the launcher spawned something, and a submitted job restarts when it
  # exits, so a service that cannot start shows a fresh PID on every look. Launching says nothing
  # about serving: await_ready is what decides, and it reports what never arrived.
  echo "$p" > "$(pidfile "$name")"
  echo "  launched $name (pid $p) -> port $app, log $log"
}

stop_one() {
  local name=$1 p result=0; p=$(cat "$(pidfile "$name")" 2>/dev/null)
  local port; port=$(app_port "$name")
  # Removing a submitted launchd job terminates its process without restarting it. Wait for its
  # listener to close before falling through to the ordinary process-tree safety checks.
  if remove_launchd_job "$name"; then
    local attempt=0
    while port_open "$port" && [ "$attempt" -lt 10 ]; do sleep 0.2; attempt=$((attempt+1)); done
    if ! port_open "$port"; then
      echo "  stopped $name${p:+ (pid $p)}"
      stop_auxiliary_processes "$name" || result=1
      rm -f "$(pidfile "$name")"
      return "$result"
    fi
  fi
  if [ -n "$p" ] && kill -0 "$p" 2>/dev/null && is_service_process "$name" "$p"; then
    if stop_port_processes "$name" "$port" "$p"; then
      echo "  stopped $name (pid $p)"
    else
      echo "  $name: FAILED TO STOP — port $port is still open" >&2
      result=1
    fi
  else
    if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then
      echo "  $name: ignoring stale pidfile for unrelated live pid $p" >&2
    fi
    # No pidfile, but something may still hold the port. Stopping it is the whole point of stop:
    # leaving it up is how a restart silently keeps serving the previous build.
    local owner; owner=$(port_owner "$(app_port "$name")")
    if [ -n "$owner" ] && is_service_process "$name" "$owner"; then
      if stop_port_processes "$name" "$port" ""; then
        echo "  stopped $name (pid $owner, adopted — it had no pidfile, started outside this script)"
      else
        echo "  $name: FAILED TO STOP — port $port is still open" >&2
        result=1
      fi
    elif [ -n "$owner" ]; then
      echo "  $name: REFUSED TO STOP port $port owner pid $owner — it is not the expected CEDAR process: $(process_summary "$owner")" >&2
      result=1
    else echo "  $name: not running"; fi
  fi
  stop_auxiliary_processes "$name" || result=1
  rm -f "$(pidfile "$name")"
  return "$result"
}

names() { if [ $# -gt 0 ]; then printf '%s\n' "$@"; else for s in "${SERVICES[@]}"; do set -- $s; echo "$1"; done; fi; }

# Bound a health request even when a local dependency is slow. A closed port fails at once.
# Live BioPortal availability is not part of terminology process health.
HEALTH_PROBE_TIMEOUT=${CEDAR_HEALTH_PROBE_TIMEOUT:-5}

# A probe that ran out of time is reported as `slow`, not as `starting`. The two name different
# conditions, and an operator acts on the difference. A starting server has not begun serving and
# will. A slow one is serving and cannot answer for its own health inside the bound. Reporting a
# timeout as `starting` would hide that difference. curl separates the two in its exit status,
# 28 for a timeout and anything else here for a connection that failed outright, while
# `%{http_code}` reports 000 for both, so the status is what this reads.
CURL_TIMEOUT_STATUS=28

health_of() {  # echoes healthy|UNHEALTHY|slow|starting|down
  local name=$1 app admin; app=$(app_port "$name"); admin=$(admin_port "$name")
  local code probe
  if [ "$admin" = 0 ]; then
    code=$(curl -s -o /dev/null -m "$HEALTH_PROBE_TIMEOUT" -w '%{http_code}' "http://127.0.0.1:$app/" 2>/dev/null)
    probe=$?
    case "$code" in 2??|3??) echo healthy; return;; esac
    port_open "$app" || { echo down; return; }
    [ "$probe" = "$CURL_TIMEOUT_STATUS" ] && echo slow || echo UNHEALTHY
    return
  fi
  code=$(curl -s -o /dev/null -m "$HEALTH_PROBE_TIMEOUT" -w '%{http_code}' "http://127.0.0.1:$admin/healthcheck" 2>/dev/null)
  probe=$?
  case "$code" in 200) echo healthy; return;; 500) echo UNHEALTHY; return;; esac
  port_open "$app" || { echo down; return; }
  [ "$probe" = "$CURL_TIMEOUT_STATUS" ] && echo slow || echo starting
}

# The checks an unhealthy service reports failing, one `check: message` line each. Dropwizard answers
# a failing /healthcheck with 500 and a body holding every check's result, and the gating checks
# name the dependency they could not reach, so the body says why a service is not serving.
health_failures() {
  local admin; admin=$(admin_port "$1")
  [ "$admin" = 0 ] && return 0
  curl -s -m "$HEALTH_PROBE_TIMEOUT" "http://127.0.0.1:$admin/healthcheck" 2>/dev/null | "$CEDAR_PY" -c '
import json, sys
try:
    checks = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
if not isinstance(checks, dict):
    sys.exit(0)
for name in sorted(checks):
    result = checks[name]
    if isinstance(result, dict) and result.get("healthy") is False:
        print(name + ": " + str(result.get("message") or "unhealthy"))
'
}

# Where to look when a shared dependency fails a gating check. Keycloak, Neo4j and MongoDB come up
# with the infrastructure, which a host may not restart after a reboot. On staging, Keycloak is not
# a systemd unit and stays down until the infrastructure is started again.
health_failure_hint() {
  case "$1" in
    keycloak-signing-keys:*) echo "Keycloak is not answering; cedarcli native start infra starts it." ;;
    neo4j:*)                 echo "Neo4j is not answering; cedarcli native start infra starts it." ;;
    mongo:*)                 echo "MongoDB is not answering; cedarcli native start infra starts it." ;;
  esac
}

# Groups `service<TAB>failure` lines by failure: one line per failure, naming every service that
# reports it, followed by its hint when one applies. Eleven services refusing on the same missing
# Keycloak then read as one cause rather than eleven.
summarize_health_failures() {
  local failure services hint
  sort -t "$(printf '\t')" -k2,2 -k1,1 | awk -F '\t' '
    $2 != last { if (NR > 1) print last "\t" names; last = $2; names = $1; next }
    { names = names ", " $1 }
    END { if (NR > 0) print last "\t" names }' |
  while IFS="$(printf '\t')" read -r failure services; do
    echo "  waiting on $services: $failure"
    hint=$(health_failure_hint "$failure")
    [ -n "$hint" ] && echo "    $hint"
  done
}

# How long the whole set has to become healthy, not each service. Twenty-two JVMs started in
# sequence and waited for one at a time would cost the sum of their boots; polling them together
# after launching them all costs the slowest one. A frontend compiling its bundle is that one.
START_READY_TIMEOUT=${CEDAR_START_READY_TIMEOUT:-240}

# A frontend is ready once it serves a page a browser can load, which takes more than an answer from
# its root. Every development server here opens its port before the page behind it can load.
# frontend_ready.py requests the page with every script, module preload and stylesheet it names and
# the modules those scripts import, and says which request failed. One request may take
# FRONTEND_READY_REQUEST_TIMEOUT, read in full. A request still waiting on a compiler or an optimizer
# runs out, and the next pass asks again.
FRONTEND_READY="$(dirname "$SCRIPT_PATH")/frontend_ready.py"
FRONTEND_READY_REQUEST_TIMEOUT=${CEDAR_FRONTEND_READY_REQUEST_TIMEOUT:-10}

# Where the readiness check asks for a frontend's page. By default it asks the development server on
# its own port, which proves the process serves without depending on nginx. In the hybrid topology the
# frontends start before the Docker nginx that fronts them. CEDAR_FRONTEND_READY_ORIGIN=public asks
# through nginx at the origin a browser uses, with the certificate verified against the local CA. The
# reactor asks that way, since its smoke follows and nginx is already up. ui-content is asked on its
# port either way, because native nginx serves content.$CEDAR_HOST from the checkout itself.
fe_origin() {
  local loopback="http://127.0.0.1:$(app_port "$1")"
  if [ "${CEDAR_FRONTEND_READY_ORIGIN:-local}" != public ] || [ -z "${CEDAR_HOST:-}" ]; then
    echo "$loopback"
    return
  fi
  case "$1" in
    ui-main)       echo "https://cedar.$CEDAR_HOST" ;;
    ui-workspace)  echo "${CEDAR_WORKSPACE_FRONTEND_URL:-https://workspace.$CEDAR_HOST}" ;;
    ui-designer)   echo "${CEDAR_TEMPLATE_DESIGNER_FRONTEND_URL:-https://designer.$CEDAR_HOST}" ;;
    ui-openview)   echo "https://openview.$CEDAR_HOST" ;;
    ui-monitoring) echo "https://monitoring.$CEDAR_HOST" ;;
    ui-bridging)   echo "https://bridging.$CEDAR_HOST" ;;
    *)             echo "$loopback" ;;
  esac
}

# The pages and assets a frontend's markup does not name, as kind:path entries for frontend_ready.py.
# The monolith hands RequireJS its configuration from an inline script. Workspace serves the Angular
# build's own index at every route and in the build's directory. The Designer index imports its host
# module and stylesheet from an inline script. Every other index names all it loads, and the modules
# an Angular development server prebundles are imports of the scripts it names.
fe_ready_entries() {
  case "$1" in
    ui-main)      echo "page:/ script:/require-config.js" ;;
    ui-workspace) echo "page:/ page:/workspace-build/index.html" ;;
    ui-designer)  echo "page:/ module:/scripts/host.mjs style:/styles/host.css" ;;
    *)            echo "page:/" ;;
  esac
}

# Prints one line per frontend named: its name, `ready` or `waiting`, and the reason it is waiting.
# Requests are cut short at the epoch second given first, though each still gets a second, so a pass
# that starts just before that deadline overruns it by a few seconds at most.
frontend_serves() {
  local deadline=$1 n ca report args=()
  shift
  ca="${CEDAR_CA_HOME:-$CEDAR_HOME/CEDAR_CA}/ca.crt"
  [ -f "$ca" ] && args+=(--cafile "$ca")
  for n in "$@"; do
    args+=(--frontend "$n" "$(fe_origin "$n")" "$(fe_ready_entries "$n")")
  done
  if ! report=$("$CEDAR_PY" "$FRONTEND_READY" --deadline "$deadline" \
                  --request-timeout "$FRONTEND_READY_REQUEST_TIMEOUT" "${args[@]}" 2>&1); then
    report=$(printf '%s\n' "$report" | tail -n 1)
    for n in "$@"; do printf '%s\twaiting\tthe readiness check failed: %s\n' "$n" "$report"; done
    return
  fi
  printf '%s\n' "$report"
}

# A frontend's verdict in a frontend_serves report: `ready`, or the reason it is waiting.
frontend_verdict() {
  printf '%s\n' "$2" | awk -F '\t' -v name="$1" '
    $1 == name { print ($2 == "ready" ? "ready" : $3); found = 1; exit }
    END { if (!found) print "it was never checked" }'
}

# Waits for the services just launched to serve, reports each as it arrives, and names the ones
# that never did with the last lines of their logs. A submitted job restarts what it launched, so a
# service that never arrives is also removed rather than left respawning. A frontend whose root
# answers but whose page never loads is the exception: its process is up and its log is worth
# reading, so it is reported and left running, and the start still fails.
#
# The probe is bounded but serial. A service that is not listening refuses at once, so a pending
# set costs almost nothing until it starts answering; one that accepts a connection and then hangs
# costs HEALTH_PROBE_TIMEOUT per pass, which the deadline below contains. The pending frontends are
# checked together, in one pass of their own.
await_ready() {
  [ $# -gt 0 ] || return 0
  local deadline pending=("$@") still frontends n failed=0 report="" state verdict
  local failures summary last_summary=""
  deadline=$(( $(date +%s) + START_READY_TIMEOUT ))
  echo "Waiting for ${#pending[@]} service(s) to serve (up to ${START_READY_TIMEOUT}s for the set)..."
  while [ "${#pending[@]}" -gt 0 ] && [ "$(date +%s)" -lt "$deadline" ]; do
    still=()
    frontends=()
    failures=""
    for n in "${pending[@]}"; do
      case "$n" in
        ui-*) frontends+=("$n") ;;
        *)
          state=$(health_of "$n")
          if [ "$state" = healthy ]; then
            echo "  ready $n"
          else
            still+=("$n")
            [ "$state" = UNHEALTHY ] && failures+=$(health_failures "$n" | sed "s/^/$n$(printf '\t')/")$'\n'
          fi ;;
      esac
    done
    # Say why a service answers but is not healthy, and again only when the reason changes. A
    # missing dependency otherwise looks like a hang for the whole timeout.
    summary=$(printf '%s' "$failures" | grep -v '^$' | summarize_health_failures)
    if [ "$summary" != "$last_summary" ]; then
      [ -n "$summary" ] && printf '%s\n' "$summary"
      last_summary=$summary
    fi
    if [ "${#frontends[@]}" -gt 0 ]; then
      report=$(frontend_serves "$deadline" "${frontends[@]}")
      for n in "${frontends[@]}"; do
        if [ "$(frontend_verdict "$n" "$report")" = ready ]; then
          echo "  ready $n"
        else
          still+=("$n")
        fi
      done
    fi
    pending=("${still[@]}")
    [ "${#pending[@]}" -gt 0 ] && sleep 1
  done
  for n in "${pending[@]}"; do
    failed=1
    state=$(health_of "$n")
    case "$n" in
      ui-*)
        verdict=$(frontend_verdict "$n" "$report")
        if [ "$state" = healthy ]; then
          echo "  $n: answers on port $(app_port "$n") but never served its page within ${START_READY_TIMEOUT}s: $verdict. It is left running; last lines of $(logfile "$n"):" >&2
          tail -n 4 "$(logfile "$n")" 2>/dev/null | sed 's/^/    /' >&2
          continue
        fi
        echo "  $n: never served its page within ${START_READY_TIMEOUT}s ($state): $verdict; last lines of $(logfile "$n"):" >&2 ;;
      *)
        echo "  $n: never became healthy within ${START_READY_TIMEOUT}s ($state)" >&2
        [ "$state" = UNHEALTHY ] && health_failures "$n" | sed 's/^/    failing check /' >&2
        echo "    last lines of $(logfile "$n"):" >&2 ;;
    esac
    tail -n 4 "$(logfile "$n")" 2>/dev/null | sed 's/^/    /' >&2
    remove_launchd_job "$n" || true
  done
  return "$failed"
}

health() {
  local bad=0 total=0 failed=0 frontend_failed=0 n state
  printf '%-18s %s\n' SERVICE HEALTH
  while read -r n; do
    state=$(health_of "$n")
    total=$((total + 1))
    printf '%-18s %s\n' "$n" "$state"
    if [ "$state" != healthy ]; then
      bad=1
      failed=$((failed + 1))
      case "$n" in ui-*) frontend_failed=1;; esac
    fi
  done < <(names "$@")
  if [ "$bad" = 0 ]; then
    printf 'Healthy: all %s selected services passed.\n' "$total"
  else
    printf 'Health check failed: %s of %s selected services are not healthy.\n' "$failed" "$total"
    if [ $# = 0 ] && [ "$frontend_failed" = 1 ]; then
      echo 'If this host serves static frontends through nginx, use: cedarcli native health --group microservices'
    fi
  fi
  return "$bad"
}

status() {
  printf "%-18s %-8s %-8s %-10s %-8s %s\n" SERVICE PID PORT HEALTH BINARY "ERRORS(log)"
  printf "%-18s %-8s %-8s %-10s %-8s %s\n" "------" "---" "----" "------" "------" "-----------"
  local up=0 total=0 stale=0 missing=0 cee_stale=0 unmanaged=0 foreign=0 docker_owned=0 cee_stale_names="" dir
  while read -r name; do
    total=$((total+1))
    inspect_status "$name"
    [ "$STATUS_HEALTH" = healthy ] && up=$((up+1))
    [ "$STATUS_BINARY" = MISSING ] && missing=$((missing+1))
    if [ "$STATUS_BINARY" = STALE ]; then
      if serves_cee "$name"; then
        cee_stale=$((cee_stale+1)); cee_stale_names="$cee_stale_names $name"
      else
        stale=$((stale+1))
      fi
    fi
    case "$STATUS_PID" in
      '~'*) unmanaged=$((unmanaged+1)) ;;
      '!'*) foreign=$((foreign+1)) ;;
      docker) docker_owned=$((docker_owned+1)) ;;
    esac
    printf "%-18s %-8s %-8s %-10s %-8s %s\n" \
      "$name" "$STATUS_PID" "$STATUS_LISTENER" "$STATUS_HEALTH" "$STATUS_BINARY" "$STATUS_ERRORS"
  done < <(names)
  echo "-------------------------------------------------------------"
  if [ "$docker_owned" -gt 0 ]; then
    [ "$total" -gt "$docker_owned" ] && echo "native healthy: $up / $((total-docker_owned))"
    echo "Docker-owned services are marked docker; run cedarcli docker status for container health."
  else
    echo "healthy: $up / $total   (login at https://cedar.$CEDAR_HOST once ui-main + resource/user are healthy)"
  fi
  [ "$stale" -gt 0 ] && echo "WARNING: $stale service(s) marked STALE — running a jar older than the build. Run: $0 restart"
  [ "$missing" -gt 0 ] && echo "WARNING: $missing service(s) marked MISSING — running, with no jar built for $CEDAR_VERSION. Build them, then restart."
  [ "$cee_stale" -gt 0 ] && {
    echo "WARNING:$cee_stale_names marked STALE — serving an Embeddable Editor other than the one package-lock.json names."
    for name in $cee_stale_names; do
      dir=$(fe_dir "$name")
      local copy_command="npx gulp copy:cee"
      [[ "$name" == ui-workspace ]] && copy_command="npm run copy:cee"
      echo "         Run: (cd \$CEDAR_HOME/${dir#"$CEDAR_HOME/"} && npm ci && $copy_command)"
    done
  }
  [ "$unmanaged" -gt 0 ] && echo "WARNING: $unmanaged service(s) marked ~pid — started outside this script. restart now adopts them."
  [ "$foreign" -gt 0 ] && echo "ERROR: $foreign service port(s) marked !pid belong to non-CEDAR processes. Native start/stop will not touch them."
  return 0
}

# The process this script manages for a service: the one its pidfile names, or the one launchd is
# running for the job this script submitted. launchd starts a submitted job again when it exits,
# under a new PID, so a service whose first attempts failed runs as a process the pidfile never
# named. It is still this script's job, and reporting it as started elsewhere sent the operator to
# a restart that changed nothing.
managed_pid() {
  local name=$1 p
  p=$(cat "$(pidfile "$name")" 2>/dev/null)
  if [ -n "$p" ] && kill -0 "$p" 2>/dev/null && is_service_process "$name" "$p"; then
    echo "$p"
    return 0
  fi
  [ "$(uname -s)" = Darwin ] || return 1
  p=$(launchd_job_pid "$name")
  [ -n "$p" ] && kill -0 "$p" 2>/dev/null && is_service_process "$name" "$p" || return 1
  echo "$p"
}

# Populate one row without formatting it. Keeping inspection here gives the human shell table and
# cedarcli's richer table one source of truth instead of making the Python side scrape aligned text.
inspect_status() {
    local name=$1 p own pid_disp docker_row=false
    STATUS_APP_PORT=$(app_port "$name")
    p=$(managed_pid "$name")
    if [ -n "$p" ]; then pid_disp="$p"; own="$p"
    else
      own=$(service_port_owner "$name" "$(app_port "$name")")
      if [ -n "$own" ]; then
        pid_disp="~$own"
      else
        own=$(port_owner "$(app_port "$name")")
        if [ -n "$own" ]; then
          if is_docker_port_forwarder "$own"; then
            pid_disp="docker"; docker_row=true; own=""
          else
            pid_disp="!$own"; own=""
          fi
        elif docker_service_running "$name"; then
          pid_disp="docker"; docker_row=true; own=""
        else pid_disp="-"; fi
      fi
    fi
    if port_open "$STATUS_APP_PORT"; then
      STATUS_LISTENER="up"
    elif [ "$docker_row" = true ]; then
      STATUS_LISTENER="internal"
    else
      STATUS_LISTENER="down"
    fi
    if [ "$docker_row" = true ]; then
      STATUS_HEALTH="docker"
    else
      STATUS_HEALTH=$(health_of "$name")
    fi
    STATUS_BINARY=$(binary_of "$name" "$own")
    if [ "$docker_row" = true ]; then
      # These files belong to an earlier native run. Container logs and health belong to cedarcli.
      STATUS_ERRORS="-"
    else
      STATUS_ERRORS=$(log_error_count "$(logfile "$name")")
    fi
    STATUS_PID=$pid_disp
}

status_tsv() {
  printf 'service\tpid\tport\tlistener\thealth\tbinary\tlog_errors\n'
  local name
  while read -r name; do
    inspect_status "$name"
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$name" "$STATUS_PID" "$STATUS_APP_PORT" "$STATUS_LISTENER" \
      "$STATUS_HEALTH" "$STATUS_BINARY" "$STATUS_ERRORS"
  done < <(names)
}

running() {
  local name p owner
  while read -r name; do
    p=$(cat "$(pidfile "$name")" 2>/dev/null)
    if [ -n "$p" ] && kill -0 "$p" 2>/dev/null && is_service_process "$name" "$p"; then
      echo "$name"
      continue
    fi
    owner=$(service_port_owner "$name" "$(app_port "$name")")
    if [ -n "$owner" ]; then
      echo "$name"
    fi
  done < <(names "$@")
}

running_infrastructure() {
  local name port pid found
  for service in "${INFRASTRUCTURE_PORTS[@]}"; do
    set -- $service
    name=$1
    port=$2
    found=false
    while read -r pid; do
      [ -n "$pid" ] || continue
      found=true
      if ! is_docker_port_forwarder "$pid"; then
        echo "$name (port $port, pid $pid)"
      fi
    done < <(port_owners "$port")
    # A listener can occasionally be visible to connect(2) while its owning process is hidden
    # from lsof. Report that uncertainty rather than allowing a mode switch to collide with it.
    if [ "$found" = false ] && port_open "$port"; then
      echo "$name (port $port, owner unknown)"
    fi
  done
}

follow_log() {
  local lines=100 appender=stdout name="" log
  while [ $# -gt 0 ]; do
    case "$1" in
      -n|--lines)
        case "${2:-}" in
          "" | *[!0-9]*) echo "logs: --lines takes a number, not '${2:-}'" >&2; return 2 ;;
        esac
        lines=$2; shift 2 ;;
      --dropwizard) appender=dropwizard; shift ;;
      --stdout) appender=stdout; shift ;;
      -*) echo "usage: $0 logs <service> [-n LINES] [--dropwizard]" >&2; return 2 ;;
      *)
        [ -z "$name" ] || { echo "logs: follows one service, and '$name' was already named" >&2; return 2; }
        name=$1; shift ;;
    esac
  done
  [ -n "$name" ] || { echo "usage: $0 logs <service> [-n LINES] [--dropwizard]" >&2; return 2; }
  [ -n "$(app_port "$name")" ] || { echo "logs: unknown service '$name'" >&2; return 2; }
  if [ "$appender" = dropwizard ]; then
    log=$(dropwizard_logfile "$name")
    [ -n "$log" ] || { echo "logs: $name is a frontend and declares no Dropwizard appender" >&2; return 2; }
  else
    log=$(logfile "$name")
  fi
  [ -e "$log" ] || { echo "logs: $name has written no log yet at $log" >&2; return 1; }
  echo "==> $log"
  # -F rather than -f: start truncates the stdout log in place and the appender rotates itself at
  # midnight, and either one leaves a -f following a file nothing writes to any more.
  exec tail -F -n "$lines" "$log"
}

# Why start would refuse a service whatever is running: a frontend with no checkout, or whose
# dependencies its lockfile has moved past while no refresh was asked for, or a microservice with no
# jar or no configuration. Echoes the reason and succeeds when there is one.
restart_blocker() {
  local name=$1 dir jar cfg
  case "$name" in
    ui-*)
      dir=$(fe_dir "$name")
      if [ ! -d "$dir" ]; then echo "SRC MISSING ($dir)"; return 0; fi
      if deps_stale "$name" && [ "${CEDAR_REFRESH_STALE_DEPENDENCIES:-}" != 1 ]; then
        echo "node_modules is older than package-lock.json. Restart it with" \
             "--refresh-dependencies, or run (cd $dir && npm ci)."
        return 0
      fi ;;
    *)
      jar=$(jar_of "$name")
      cfg="$CEDAR_HOME/cedar-$name-server/cedar-$name-server-application/src/main/resources/config.yml"
      if [ ! -f "$jar" ]; then echo "JAR MISSING ($jar). Build it first."; return 0; fi
      if [ ! -f "$cfg" ]; then echo "CONFIG MISSING ($cfg)."; return 0; fi ;;
  esac
  return 1
}

# Stop the named services, then start them. A service that will not stop, such as one whose port
# another process holds, is reported by stop and refused again by start; every other service is
# started either way. Exiting on the failed stop left the whole stack down for one foreign listener.
#
# A service that start would refuse whatever is running is not stopped. It keeps serving, and the
# restart reports it and fails. Stopping it first turned a start's refusal into an outage, such as
# a frontend whose lockfile another session had moved.
restart_services() {
  local failed=0 name reason restartable=()
  while read -r name; do
    if reason=$(restart_blocker "$name"); then
      echo "  $name: NOT RESTARTED, left running. $reason" >&2
      failed=1
    else
      restartable+=("$name")
    fi
  done < <(names "$@")
  # With nothing left, stop and start must not run: without names they act on every service.
  [ "${#restartable[@]}" -gt 0 ] || return "$failed"
  "$SCRIPT_PATH" stop "${restartable[@]}" || failed=1
  sleep 2
  "$SCRIPT_PATH" start "${restartable[@]}" || failed=1
  return "$failed"
}

if [ "${CEDAR_SERVICES_LIBRARY_ONLY:-false}" = true ]; then
  return 0 2>/dev/null || exit 0
fi

cmd="${1:-status}"; shift 2>/dev/null
case "$cmd" in
  run-one) run_one_foreground "$1" ;;
  start)   echo "Starting CEDAR app tier (JDK $CEDAR_REQUIRED_JAVA)..."; failed=0; launched=()
           while read -r n; do
             if start_one "$n"; then launched+=("$n"); else failed=1; fi
             sleep 3
           done < <(names "$@")
           await_ready "${launched[@]}" || failed=1
           exit "$failed" ;;
  stop)    failed=0; while read -r n; do stop_one "$n" || failed=1; done < <(names "$@"); exit "$failed" ;;
  restart) restart_services "$@"; exit $? ;;
  status)  status ;;
  status-tsv) status_tsv ;;
  watch)   while true; do clear; date; status; sleep 5; done ;;
  running) running "$@" ;;
  running-infra) running_infrastructure ;;
  health)  health "$@"; exit $? ;;
  logs)    follow_log "$@"; exit $? ;;
  *) echo "usage: $0 {start|stop|restart|status|watch|running|running-infra|health} [name...]"
     echo "       $0 logs <name> [-n LINES] [--dropwizard]" ;;
esac
