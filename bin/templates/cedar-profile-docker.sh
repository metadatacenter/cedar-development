#!/bin/bash

#------------------------------------------------------
# CEDAR Docker Development Util home folder
export CEDAR_DEVELOP_HOME=${CEDAR_HOME}/cedar-development

#------------------------------------------------------
# CEDAR custom environment variables
# These live at ${CEDAR_HOME}, copied from bin/templates and filled in for this installation.
# Reading the templates directly would run the stack on their "changeme" placeholders.
source ${CEDAR_HOME}/set-env-external.sh
source ${CEDAR_HOME}/set-env-internal.sh

# Managed by cedarcli env artifact-key; never stored in source control.
if [ -f "${CEDAR_HOME}/.cedar/secrets/artifact-service.sh" ]; then
  source "${CEDAR_HOME}/.cedar/secrets/artifact-service.sh"
fi

#------------------------------------------------------
# Every Docker stack boots its MySQL from an empty volume, so Hibernate builds the messaging and log
# schemas at startup. Without this, cedar-main.yml only validates them and the services refuse to start.
export CEDAR_MYSQL_SCHEMA_ACTION="update"

# Developer Docker Compose exception: cedar-infra-mysql initializes with auto-generated self-signed
# TLS certificates that no JVM truststore carries. REQUIRED keeps TLS encryption enabled while
# skipping CA verification, and CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL stays unset (false).
export CEDAR_MYSQL_SSL_MODE="${CEDAR_MYSQL_SSL_MODE:-REQUIRED}"

#------------------------------------------------------
# CEDAR network settings
export CEDAR_NET_GATEWAY=192.168.17.1
export CEDAR_NET_SUBNET=192.168.17.0

# CEDAR image repository
# Keep the Docker Hub namespace for compatibility. Set this before sourcing the profile to build,
# pull, run, inspect, and remove the same image set from another registry and namespace.
export CEDAR_IMAGE_PREFIX="${CEDAR_IMAGE_PREFIX:-metadatacenter}"
export CEDAR_BASE_IMAGE_PREFIX="${CEDAR_BASE_IMAGE_PREFIX:-${CEDAR_IMAGE_PREFIX}}"

#------------------------------------------------------
# CEDAR generic environment variables
source ${CEDAR_DEVELOP_HOME}/bin/util/set-env-generic.sh

#------------------------------------------------------
# CEDAR aliases and colors for Local Development
source ${CEDAR_DEVELOP_HOME}/bin/util/set-dev-aliases.sh

#------------------------------------------------------
# CEDAR Overwrite Docker host IPs
export CEDAR_KEYCLOAK_MYSQL_HOST=192.168.17.201
export CEDAR_LOG_MYSQL_HOST=192.168.17.201
export CEDAR_MESSAGING_MYSQL_HOST=192.168.17.201

export CEDAR_MONGO_HOST=192.168.17.202
export CEDAR_REDIS_PERSISTENT_HOST=192.168.17.203
export CEDAR_OPENSEARCH_HOST=192.168.17.204
export CEDAR_NEO4J_HOST=192.168.17.205
export CEDAR_KEYCLOAK_HOST=192.168.17.206
export CEDAR_NGINX_HOST=192.168.17.207

#------------------------------------------------------
# Every supported Docker mode runs the public nginx in the infrastructure project. Java containers
# therefore resolve auth.<host> to that container. cedarcli reapplies this value in its child
# environment when it starts an aggregate deployment, so a stale shell override cannot silently
# break bearer-token verification.
export CEDAR_AUTH_HOST_TARGET=${CEDAR_NGINX_HOST}

# Java containers reach Keycloak at https://auth.<host>, and every one of them imports the CEDAR CA
# into its own truststore before the server starts, refusing to start if the certificate is missing.
# Docker can therefore verify that leaf properly, and does. Native development sets this to true
# instead, because it runs against .orgx leaves no truststore of its own has been given.
export CEDAR_KEYCLOAK_ALLOW_INSECURE_TLS=false

#------------------------------------------------------
# The terminology store is read where it is mounted inside the container, not where it lives on the
# host. Everything else about the store — which vocabularies it serves, and whether exclusively — is
# inherited from set-env-generic.sh, because only the path differs between the two paths.
#
# Blank turns the local store off and serves every ontology through BioPortal, which is what
# cedar-main.yml ships as the default:
#   export CEDAR_TERMINOLOGY_STORE_CATALOG=""
# The read-only bind mount stays either way, so switching is this line and a container recreate.
export CEDAR_TERMINOLOGY_STORE_CATALOG=/cedar/term/catalog.sqlite

# The cross-snapshot search index, the second file of the store and a separate variable because it
# is separately optional: a catalog can be served without one. Without it POST /search and
# GET /search/hierarchy refuse a query that names no source, because answering corpus-wide would
# mean opening every snapshot in the catalog, and the term picker searches corpus-wide first.
export CEDAR_TERMINOLOGY_STORE_INDEX=/cedar/term/search-index.sqlite

export CEDAR_ARTIFACT_SERVER_HOST=192.168.17.101
export CEDAR_BRIDGE_SERVER_HOST=192.168.17.115
export CEDAR_GROUP_SERVER_HOST=192.168.17.109
export CEDAR_MONITOR_SERVER_HOST=192.168.17.114
export CEDAR_MESSAGING_SERVER_HOST=192.168.17.112
export CEDAR_OPENVIEW_SERVER_HOST=192.168.17.113
export CEDAR_REPO_SERVER_HOST=192.168.17.102
export CEDAR_RESOURCE_SERVER_HOST=192.168.17.107
export CEDAR_TERMINOLOGY_SERVER_HOST=192.168.17.104
export CEDAR_USER_SERVER_HOST=192.168.17.105
export CEDAR_WORKER_SERVER_HOST=192.168.17.111

# Container addresses are topology, while the corresponding *_HOST values below are nginx
# upstreams. cedarcli changes only the upstreams when it selects hybrid mode; keeping these separate
# means the frontend Compose project remains valid while nginx routes to host.docker.internal.
export CEDAR_FRONTEND_EDITOR_CONTAINER_HOST=192.168.17.151
export CEDAR_FRONTEND_CONTENT_CONTAINER_HOST=192.168.17.152
export CEDAR_FRONTEND_OPENVIEW_CONTAINER_HOST=192.168.17.153
export CEDAR_FRONTEND_MONITORING_CONTAINER_HOST=192.168.17.154
export CEDAR_FRONTEND_BRIDGING_CONTAINER_HOST=192.168.17.156
export CEDAR_FRONTEND_WORKSPACE_CONTAINER_HOST=192.168.17.157
export CEDAR_FRONTEND_DESIGNER_CONTAINER_HOST=192.168.17.158

export CEDAR_FRONTEND_EDITOR_HOST=${CEDAR_FRONTEND_EDITOR_CONTAINER_HOST}
export CEDAR_FRONTEND_CONTENT_HOST=${CEDAR_FRONTEND_CONTENT_CONTAINER_HOST}
export CEDAR_FRONTEND_OPENVIEW_HOST=${CEDAR_FRONTEND_OPENVIEW_CONTAINER_HOST}
export CEDAR_FRONTEND_MONITORING_HOST=${CEDAR_FRONTEND_MONITORING_CONTAINER_HOST}
export CEDAR_FRONTEND_BRIDGING_HOST=${CEDAR_FRONTEND_BRIDGING_CONTAINER_HOST}
export CEDAR_FRONTEND_WORKSPACE_HOST=${CEDAR_FRONTEND_WORKSPACE_CONTAINER_HOST}
export CEDAR_FRONTEND_DESIGNER_HOST=${CEDAR_FRONTEND_DESIGNER_CONTAINER_HOST}

#------------------------------------------------------
# CEDAR admin stack host ports
# The admin containers have no native counterpart, so these live here rather than in
# set-env-generic.sh. Without them the cedar-admin stack publishes on blank ports.
export CEDAR_REDIS_COMMANDER_PORT=8081
export CEDAR_PHPMYADMIN_PORT=8082
export CEDAR_KIBANA_PORT=5601

#------------------------------------------------------
# CEDAR Docker BuildKit behavior
# BuildKit is the default and the only builder CI uses. The legacy builder these two selected still
# runs on Docker 29 but warns that it is deprecated and due for removal, so stop asking for it.
# Set both to 0 if a build turns out to depend on legacy behaviour, and say why here.

#------------------------------------------------------
# Unit test settings
#Test user 1
export CEDAR_TEST_USER1_ID="https://metadatacenter.org/users/11111111-2222-3333-4444-555555555555"

#Test user 2
export CEDAR_TEST_USER2_ID="https://metadatacenter.org/users/66666666-7777-8888-9999-000000000000"
#----------------------------------------------------------
