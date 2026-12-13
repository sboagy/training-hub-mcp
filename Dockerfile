FROM ghcr.io/astral-sh/uv:0.13.13 AS uv

# Python 3.15.2, pinned to the multi-platform runtime manifest.
FROM cgr.dev/chainguard/python@sha256:ea8da0eebd0c6105286dfb7e69897f8df87cb49308dfa906ef44600b3dbe5e1f AS runtime
FROM runtime AS build
USER root
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN --mount=from=uv,source=/uv,target=/uv \
    ["/uv", "sync", "--python", "/usr/bin/python", "--locked", "--no-dev", "--no-editable"]

FROM runtime
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
ENTRYPOINT ["/app/.venv/bin/training-hub-mcp"]
