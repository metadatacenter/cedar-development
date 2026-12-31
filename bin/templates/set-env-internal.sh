#!/bin/bash

# This file contains connection information to internal resources

# CEDAR hostname for backend services
export CEDAR_HOST=metadatacenter.orgx

#CEDAR version modifier
export CEDAR_VERSION_MODIFIER=""

# Keycloak admin user data
export CEDAR_KEYCLOAK_ADMIN_USER="administrator"
export CEDAR_KEYCLOAK_ADMIN_PASSWORD="changeme"

# cedar-admin user data
# You should change this before the first run
# 64 characters, [0-9, a-f]
export CEDAR_ADMIN_USER_API_KEY="0000111122223333444455556666777788889999aaaabbbbccccddddeeeeffff"
# Do not change this for now
export CEDAR_ADMIN_USER_PASSWORD="Password123"

# Mongo user data
export CEDAR_MONGO_ROOT_USER_NAME="mongoRootUser"
export CEDAR_MONGO_ROOT_USER_PASSWORD="changeme"
export CEDAR_MONGO_APP_USER_NAME="cedarMongoUser"
export CEDAR_MONGO_APP_USER_PASSWORD="changeme"

# MySQL root user data
export CEDAR_MYSQL_ROOT_PASSWORD="changeme"

# MySQL CEDAR app user data for Keycloak
export CEDAR_KEYCLOAK_MYSQL_USER="cedarMySQLKeycloakUser"
export CEDAR_KEYCLOAK_MYSQL_PASSWORD="changeme"

# MySQL CEDAR app user data for Messaging
export CEDAR_MESSAGING_MYSQL_USER="cedarMySQLMessagingUser"
export CEDAR_MESSAGING_MYSQL_PASSWORD="changeme"

# MySQL CEDAR app user data for Logging
export CEDAR_LOG_MYSQL_HOST="${CEDAR_NET_GATEWAY}"
export CEDAR_LOG_MYSQL_DB="cedar_log"
export CEDAR_LOG_MYSQL_USER="cedarMySQLLogUser"
export CEDAR_LOG_MYSQL_PASSWORD="changeme"

# MySQL TLS, truststore and connection timezone (defaults live in cedar-main.yml).
# Servers inherit sslMode=VERIFY_CA and allowPublicKeyRetrieval=false; do not relax these on a
# server. Point CEDAR_MYSQL_TRUSTSTORE_* at a truststore carrying the MySQL/MariaDB server CA if
# it is not in the JVM's default truststore. Deployments carrying pre-upgrade log_request/log_cypher
# rows stored in Pacific time set CEDAR_MYSQL_SERVER_TIMEZONE="America/Los_Angeles" until those
# rows are converted; new deployments leave it unset (UTC).
#export CEDAR_MYSQL_SSL_MODE="VERIFY_CA"
#export CEDAR_MYSQL_ALLOW_PUBLIC_KEY_RETRIEVAL="false"
#export CEDAR_MYSQL_SERVER_TIMEZONE="America/Los_Angeles"
#export CEDAR_MYSQL_TRUSTSTORE_URL="file:///path/to/mysql-truststore.p12"
#export CEDAR_MYSQL_TRUSTSTORE_PASSWORD="changeme"
#export CEDAR_MYSQL_TRUSTSTORE_TYPE="PKCS12"

# Microservice package log level for org.metadatacenter across all 11 shipped config.yml files.
# Defaults to INFO; set temporarily (e.g. DEBUG) on a service under investigation.
#export CEDAR_LOG_LEVEL="INFO"

# CEDAR log-aggregation jobs (cedar-worker-server). Opt-in; all off by default.
export CEDAR_LOG_BACKFILL_ENABLED="false"
export CEDAR_LOG_LIVE_AGG_ENABLED="false"
export CEDAR_LOG_PRUNE_ENABLED="false"
# Tuning (in-code defaults shown). Uncomment/override to be gentler on a big prod log DB — this is
# where "conservative" lives: smaller batches, longer pauses, a narrow off-peak UTC window.
#export CEDAR_LOG_BACKFILL_BATCH="5000"        # prod-conservative: 1000
#export CEDAR_LOG_BACKFILL_PAUSE_MS="500"      # prod-conservative: 2000
#export CEDAR_LOG_BACKFILL_WINDOW_UTC="2-6"    # prod: set to prod's real low-traffic UTC hours
#export CEDAR_LOG_LIVE_AGG_BATCH="2000"
#export CEDAR_LOG_LIVE_AGG_PAUSE_MS="200"
#export CEDAR_LOG_LIVE_AGG_POLL_MS="900000"
#export CEDAR_LOG_LIVE_AGG_MARGIN_HOURS="3"
#export CEDAR_LOG_PRUNE_RETENTION_DAYS="30"
#export CEDAR_LOG_PRUNE_BATCH="2000"           # prod-conservative: 1000
#export CEDAR_LOG_PRUNE_PAUSE_MS="500"         # prod-conservative: 2000
#export CEDAR_LOG_PRUNE_IDLE_MS="3600000"

# Which Cypher queries are kept out of the application log. Unlike the three jobs above this is read
# by every service, not just the worker, because it acts where the message is enqueued.
# Default (unset): the two authentication lookups, which are one log message in four and the same
# query every time. "none" logs every Cypher query; "*" logs none of them.
#export CEDAR_LOG_CYPHER_EXCLUDED_METHODS="Neo4JProxyUser.findUserByApiKey,Neo4JProxyUser.findUserById"
# Set to "none" temporarily when measuring uncached auth-lookup traffic: the default excludes
# those Cypher rows. See ops/LOG-QUEUE-RUNBOOK.md#5--queue-and-ingestion-tuning.
#export CEDAR_LOG_CYPHER_EXCLUDED_METHODS="none"

# How many messages the application log queue holds before every service sheds new ones and counts
# them in Redis, and how many its dead-letter queue holds before the worker drops instead of parking.
# Unset leaves the defaults shown; the Monitor's queue counts report both shed counters.
#export CEDAR_LOG_QUEUE_MAX_PENDING="500000"
#export CEDAR_LOG_QUEUE_MAX_DEAD_LETTER="50000"

# How long a service may reuse the user record an API key resolved to. Every service keeps its own
# cache, so a key revoked through the user server is refused there at once and elsewhere once this
# passes. Default 10s; 0 turns the cache off and every request resolves from the graph again.
#export CEDAR_API_KEY_CACHE_TTL_SECONDS="10"

# Neo4j user data
export CEDAR_NEO4J_USER_NAME="neo4j"
export CEDAR_NEO4J_USER_PASSWORD="changeme"

# Servers derived each new account's API key from this salt until 3 September 2026, and have issued
# random keys since. Only `cedarcli dev generate-api-key` reads it, to reproduce the key of an account
# created before then. A deployment created after that date can leave it unset.
#export CEDAR_SALT_API_KEY="changeme"

# Certificat Authority data for self-signed certificates
export CEDAR_CA_PASSWORD="changeme"
export CEDAR_CA_HOME=${CEDAR_HOME}/CEDAR_CA
export CEDAR_CA_COUNTRY=US
export CEDAR_CA_STATE=CA
export CEDAR_CA_LOC=Stanford
export CEDAR_CA_ORG=BMIR
export CEDAR_CA_ORG_UNIT=CEDAR
export CEDAR_CA_COMMON_NAME=${CEDAR_HOST}
export CEDAR_CA_EMAIL=metadatacenter@gmail.com

# Field, element, template validation

# CaDSR data
export CEDAR_CADSR_ADMIN_USER_API_KEY="0000111122223333444455556666777788889999aaaabbbbccccddddeeeefffe"
export CEDAR_CDE_FOLDER_ID="https://repo.metadatacenter.orgx/folders/00000000-1111-2222-3333-444444444444"

# Trusted folders
export CEDAR_TRUSTED_FOLDERS="{\\\"caDSR\\\":[\\\"https://repo.metadatacenter.orgx/folders/00000000-1111-2222-3333-444444444444\\\"]}"

# The request limits share persistent Redis, independently of the work queues. The first group bounds each
# signed-in user. The ANONYMOUS group bounds all callers of one deployment credential together.
# Leave unset to observe; choose enforcement only after reviewing cedar.rateLimits.* metrics.
# Values are consumed by cedar-main.yml on microservice startup, not by nginx.
#export CEDAR_RATE_LIMIT_MODE="observe"           # off | observe | enforce
#export CEDAR_RATE_LIMIT_TOTAL_PER_MINUTE="720"
#export CEDAR_RATE_LIMIT_TOTAL_BURST="40"
#export CEDAR_RATE_LIMIT_READS_PER_MINUTE="600"
#export CEDAR_RATE_LIMIT_READS_BURST="30"
#export CEDAR_RATE_LIMIT_WRITES_PER_MINUTE="120"
#export CEDAR_RATE_LIMIT_WRITES_BURST="10"
#export CEDAR_RATE_LIMIT_REDIS_TIMEOUT_MS="100"
#export CEDAR_RATE_LIMIT_REDIS_PREFIX="CEDAR-RATE-LIMIT"
#export CEDAR_RATE_LIMIT_TOTAL_FAILURE_MODE="open"
#export CEDAR_RATE_LIMIT_READS_FAILURE_MODE="open"
#export CEDAR_RATE_LIMIT_WRITES_FAILURE_MODE="closed"
#export CEDAR_RATE_LIMIT_ANONYMOUS_MODE="observe" # off | observe | enforce, independent of CEDAR_RATE_LIMIT_MODE
#export CEDAR_RATE_LIMIT_ANONYMOUS_PER_MINUTE="900"
#export CEDAR_RATE_LIMIT_ANONYMOUS_BURST="15"
#export CEDAR_RATE_LIMIT_ANONYMOUS_FAILURE_MODE="open"

# How far an outbound HTTP call is allowed to get, by the kind of call it is: a hop to the next
# CEDAR service, a job nobody waits on, or a registry CEDAR does not operate. Leave unset to take
# the defaults from cedar-main.yml. Except for the artifact server's, the response timeouts are the
# values the estate has always run on rather than measured ones. Set them from the p99s in
# log/<server>/access.log, whose lines end in the elapsed milliseconds.
#export CEDAR_HTTP_INTERACTIVE_CONNECT_MS="1000"
#export CEDAR_HTTP_INTERACTIVE_LEASE_MS="1000"
#export CEDAR_HTTP_INTERACTIVE_RESPONSE_MS="20000"
#export CEDAR_HTTP_INTERACTIVE_MAX_PER_ROUTE="100"
#export CEDAR_HTTP_INTERACTIVE_MAX_TOTAL="200"
#export CEDAR_HTTP_BATCH_CONNECT_MS="3000"
#export CEDAR_HTTP_BATCH_LEASE_MS="5000"
#export CEDAR_HTTP_BATCH_RESPONSE_MS="120000"
#export CEDAR_HTTP_BATCH_MAX_PER_ROUTE="10"
#export CEDAR_HTTP_BATCH_MAX_TOTAL="20"
#export CEDAR_HTTP_EXTERNAL_CONNECT_MS="5000"
#export CEDAR_HTTP_EXTERNAL_LEASE_MS="2000"
#export CEDAR_HTTP_EXTERNAL_RESPONSE_MS="20000"
#export CEDAR_HTTP_EXTERNAL_MAX_PER_ROUTE="20"
#export CEDAR_HTTP_EXTERNAL_MAX_TOTAL="40"
# The artifact server and the registries take response timeouts of their own. Production's slowest
# artifact request took 1.4 seconds in the week of 1-7 December 2026. Keep the artifact value above
# the 10 seconds a write may spend checking its terms and identifiers. Below it, a save can be
# reported as failed and still be stored.
#export CEDAR_HTTP_ARTIFACT_RESPONSE_MS="15000"
#export CEDAR_HTTP_AUTHORITIES_RESPONSE_MS="20000"
# The whole of one integrated terminology search, over all the BioPortal calls it makes. The CEDAR
# editors stop waiting after 30 seconds.
#export CEDAR_HTTP_INTEGRATED_SEARCH_MS="25000"
