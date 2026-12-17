FROM node:22-bookworm-slim AS node
RUN node -e 'console.log(require("node:tls").rootCertificates.join("\n"))' > /tmp/public-roots.crt

FROM node AS tools
RUN npm install --global @openai/codex@0.165.0 @fission-ai/openspec@2.4.1 \
    && codex --version && openspec --version

FROM ubuntu:24.04
COPY --from=node /tmp/public-roots.crt /etc/ssl/certs/ca-certificates.crt
RUN sed -i 's|http://|https://|g' /etc/apt/sources.list.d/ubuntu.sources \
    && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential ca-certificates curl git jq python3 ripgrep \
    && rm -rf /var/lib/apt/lists/*
COPY --from=tools /usr/local/ /usr/local/
ENV CODEX_HOME=/task/.codex HOME=/tmp OPENSPEC_TELEMETRY=0
WORKDIR /task
ENTRYPOINT ["codex"]
