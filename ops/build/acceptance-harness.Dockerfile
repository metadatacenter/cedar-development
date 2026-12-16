# Pre-baked acceptance harness image for verify-docker-train and whole-stack-smoke.
# Hosted at nexus.bmir.stanford.edu/docker-cedar-internal/cedar-acceptance-harness:<tag>.
# Extends the pinned Playwright noble image so Chromium, Firefox, WebKit, and all Ubuntu
# shared-library dependencies are baked in without runtime apt-get or mirror stalls.
FROM mcr.microsoft.com/playwright:v1.66.0-noble

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]

ARG NODE_VERSION=24.22.1
ARG TARGETARCH

ENV DEBIAN_FRONTEND=noninteractive \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    JAVA_HOME=/usr/lib/jvm/java-17-openjdk-${TARGETARCH} \
    PATH=/opt/node/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    NPM_CONFIG_STRICT_ALLOW_SCRIPTS=true

RUN set -euo pipefail; \
    apt_opts="-o Acquire::Retries=5 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30"; \
    apt-get $apt_opts update; \
    apt-get $apt_opts install -y --no-install-recommends \
      ca-certificates \
      curl \
      git \
      gnupg \
      jq \
      maven \
      openjdk-17-jdk-headless \
      openssl \
      python3 \
      python3-pip \
      python3-venv \
      xz-utils; \
    install -m 0755 -d /etc/apt/keyrings; \
    curl -fsSL --retry 5 https://download.docker.com/linux/ubuntu/gpg \
      | gpg --dearmor -o /etc/apt/keyrings/docker.gpg; \
    chmod a+r /etc/apt/keyrings/docker.gpg; \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu noble stable" \
      > /etc/apt/sources.list.d/docker.list; \
    apt-get $apt_opts update; \
    apt-get $apt_opts install -y --no-install-recommends \
      docker-ce-cli \
      docker-compose-plugin; \
    rm -rf /var/lib/apt/lists/*; \
    ln -sfn /usr/lib/jvm/java-17-openjdk-$(dpkg --print-architecture) /usr/lib/jvm/java-17-openjdk

ENV JAVA_HOME=/usr/lib/jvm/java-17-openjdk \
    PATH=/opt/node/bin:/usr/lib/jvm/java-17-openjdk/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

RUN set -euo pipefail; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
      amd64) node_arch="x64" ;; \
      arm64) node_arch="arm64" ;; \
      *) echo "Unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 5 "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${node_arch}.tar.xz" -o /tmp/node.tar.xz; \
    mkdir -p /opt/node; \
    tar -xJf /tmp/node.tar.xz --strip-components=1 -C /opt/node; \
    rm -f /tmp/node.tar.xz; \
    node --version | grep -qx "v${NODE_VERSION}"

# Schemathesis and everything it imports are pinned with hashes, so a fuzzing result changes only
# when the lock does. Its header holds the command that regenerates it for another release.
COPY requirements.txt schemathesis-requirements.txt /opt/cedar-harness/
RUN python3 -m venv /opt/cedar-harness/cli-venv \
    && /opt/cedar-harness/cli-venv/bin/pip install --no-cache-dir -r /opt/cedar-harness/requirements.txt \
    && python3 -m venv /opt/cedar-harness/schemathesis-venv \
    && /opt/cedar-harness/schemathesis-venv/bin/pip install --no-cache-dir --require-hashes \
      -r /opt/cedar-harness/schemathesis-requirements.txt

WORKDIR /opt/cedar-harness/e2e
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund \
    && npm cache clean --force \
    && chmod -R a+rX /opt/cedar-harness /opt/node

WORKDIR /
