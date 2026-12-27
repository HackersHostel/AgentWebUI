# AgentWebUI with Claude Code and Codex. See README › Docker. Published as ghcr.io/hackershostel/agentwebui;
# the -slim tags are built with AGENTS= and have no agents (or Node.js), only model providers.
# Everything here has a fixed version. Dependabot updates the two base images, and the agents in deploy/agents/.
FROM node:22-trixie-slim@sha256:45721e27b64d8e502e2f73c1662ecc4ec1e21da6c750402cbff7b508b4e42298 AS agents
ARG AGENTS="claude,codex"
COPY deploy/agents /src
# /out is copied over / below, so it stays empty without agents.
RUN mkdir -p /out && if [ -n "$AGENTS" ]; then set -e; \
      mkdir -p /out/opt/agents /out/usr/local/bin /out/usr/local/lib; \
      for agent in $(echo "$AGENTS" | tr , ' '); do \
        cp -r "/src/$agent" /out/opt/agents/; \
        (cd "/out/opt/agents/$agent" && npm ci --omit=dev --no-audit --no-fund); \
      done; \
      cp -a /usr/local/bin/node /usr/local/bin/npm /usr/local/bin/npx /out/usr/local/bin/; \
      cp -a /usr/local/lib/node_modules /out/usr/local/lib/; \
      for command in claude claude-agent-acp codex codex-acp; do \
        for path in /out/opt/agents/*/node_modules/.bin/$command; do \
          if [ -e "$path" ]; then ln -s "${path#/out}" "/out/usr/local/bin/$command"; fi; \
        done; \
      done; \
    fi

FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates openssh-client \
    && rm -rf /var/lib/apt/lists/*
COPY --from=agents /out /

RUN useradd --create-home --uid 1000 agentwebui && mkdir -p /data /work && chown agentwebui /data /work
WORKDIR /app
COPY pyproject.toml README.md ./
COPY agentwebui ./agentwebui
RUN pip install --no-cache-dir .

USER agentwebui
# TRUST_PROXY stays off: with it on and no proxy in front, a client could claim any address and dodge the sign-in
# limit. docker-compose.yml turns it on for Caddy.
ENV HOST=0.0.0.0 PORT=3000 DATA_DIR=/data WORKSPACE_DIR=/work FILES_ROOTS=/work AWL_ENV_FILE=/app/.env
EXPOSE 3000
VOLUME ["/data", "/work", "/home/agentwebui"]
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fsS http://127.0.0.1:3000/api/health || exit 1
CMD ["agentwebui"]
