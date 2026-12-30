#!/bin/bash

# The CEDAR environment for a native host, in one version-controlled file.
#
# It takes one input, CEDAR_PROFILE, which is `develop` for a workstation and `server` for a
# staging or production host. Everything else is either derived from CEDAR_HOME and CEDAR_HOST or
# read from this installation's own set-env-external.sh and set-env-internal.sh, which hold the
# host's identity and its credentials and stay outside version control.
#
# Source it directly. A host whose login shell names its own profile file keeps that file, reduced
# to the two lines that set CEDAR_PROFILE and source this one.

CEDAR_PROFILE="${CEDAR_PROFILE:-}"
if [ "$CEDAR_PROFILE" != "develop" ] && [ "$CEDAR_PROFILE" != "server" ]; then
  echo "CEDAR_PROFILE must be set to develop or server before sourcing $BASH_SOURCE" >&2
  return 1 2>/dev/null || exit 1
fi
export CEDAR_PROFILE

#------------------------------------------------------
# CEDAR Development Util home folder
export CEDAR_DEVELOP_HOME=${CEDAR_HOME}/cedar-development

#------------------------------------------------------
# Home folders of software components
export CEDAR_KEYCLOAK_HOME=${CEDAR_HOME}/keycloak/
export CEDAR_NEO4J_HOME=${CEDAR_HOME}/neo4j/

#------------------------------------------------------
# CEDAR network settings
# Set before the installation's own files, which read the gateway: set-env-internal.sh derives
# CEDAR_LOG_MYSQL_HOST from it, and a profile sourced into a clean environment left that empty.
export CEDAR_NET_GATEWAY=127.0.0.1
export CEDAR_NET_SUBNET=127.0.0.0

#------------------------------------------------------
# This installation's own environment: its host, its credentials, its external services
source ${CEDAR_HOME}/set-env-external.sh
source ${CEDAR_HOME}/set-env-internal.sh

# Managed by cedarcli env artifact-key; never stored in source control.
if [ -f "${CEDAR_HOME}/.cedar/secrets/artifact-service.sh" ]; then
  source "${CEDAR_HOME}/.cedar/secrets/artifact-service.sh"
fi

#------------------------------------------------------
# CEDAR generic environment variables
source ${CEDAR_DEVELOP_HOME}/bin/util/set-env-generic.sh

#------------------------------------------------------
# CEDAR aliases and colors
# The infrastructure aliases follow the operating system, which the host answers for itself, and
# not the profile: a CentOS staging host and a CentOS workstation want the same ones.
source ${CEDAR_DEVELOP_HOME}/bin/util/set-dev-aliases.sh
if [ "$(uname -s)" = "Darwin" ]; then
  source ${CEDAR_DEVELOP_HOME}/bin/util/set-infra-aliases-osx.sh
elif [ -f /etc/redhat-release ]; then
  source ${CEDAR_DEVELOP_HOME}/bin/util/set-infra-aliases-centos.sh
else
  source ${CEDAR_DEVELOP_HOME}/bin/util/set-infra-aliases-ubuntu.sh
fi

#------------------------------------------------------
# What the profile decides
#
# A workstation serves the frontends from a development build and talks to Keycloak over locally
# issued .orgx leaves that no JVM truststore carries, which is the one thing that needs the
# verification bypass. Certificate and hostname verification stay on everywhere else.
if [ "$CEDAR_PROFILE" = "develop" ]; then
  export CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS=true
  export CEDAR_FRONTEND_BEHAVIOR="develop"
  export CEDAR_FRONTEND_TARGET="local"
  export CEDAR_DEV_BUILD_FRONTENDS="true"
  # A workstation may build its messaging and log schemas from empty databases, so Hibernate may
  # change them at startup. A server profile sets nothing, and cedar-main.yml then only validates.
  export CEDAR_MYSQL_SCHEMA_ACTION="update"
  # Developer exception: local Homebrew MySQL ships an auto-generated self-signed CA that no JVM
  # truststore carries. REQUIRED keeps TLS encryption enabled while skipping CA verification, and
  # CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL stays unset (false).
  export CEDAR_MYSQL_SSL_MODE="${CEDAR_MYSQL_SSL_MODE:-REQUIRED}"
  # The host-side e2e suite signs in with these, as the test realm's two fixture users. Only a
  # workstation runs it.
  export CEDAR_FRONTEND_local_USER1_LOGIN="test1@test.com"
  export CEDAR_FRONTEND_local_USER1_PASSWORD="test1"
  export CEDAR_FRONTEND_local_USER1_NAME="Test User 1"
  export CEDAR_FRONTEND_local_USER2_LOGIN="test2@test.com"
  export CEDAR_FRONTEND_local_USER2_PASSWORD="test2"
  export CEDAR_FRONTEND_local_USER2_NAME="Test User 2"
  export CEDAR_TEST_USER1_ID="https://metadatacenter.org/users/11111111-2222-3333-4444-555555555555"
  export CEDAR_TEST_USER2_ID="https://metadatacenter.org/users/66666666-7777-8888-9999-000000000000"
else
  export CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS=false
  export CEDAR_FRONTEND_BEHAVIOR="server"
  export CEDAR_FRONTEND_TARGET="server"
  export CEDAR_DEV_BUILD_FRONTENDS="false"
  # Leave CEDAR_MYSQL_SSL_MODE unset (inherits VERIFY_CA from cedar-main.yml) and
  # CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL unset (inherits false). Deployments carrying pre-upgrade
  # rows stored under a legacy local timezone (such as America/Los_Angeles) set
  # CEDAR_MYSQL_SERVER_TIMEZONE in set-env-internal.sh; otherwise cedar-main.yml defaults to UTC.
fi

#------------------------------------------------------
# Frontend connection settings
# The frontend builds read 'CEDAR_FRONTEND_' + ${CEDAR_FRONTEND_TARGET} + '_...', so the names are
# composed here rather than written out once per profile.
export "CEDAR_FRONTEND_${CEDAR_FRONTEND_TARGET}_UI_HOST=${CEDAR_HOST}"
export "CEDAR_FRONTEND_${CEDAR_FRONTEND_TARGET}_REST_HOST=${CEDAR_HOST}"
