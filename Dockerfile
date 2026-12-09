FROM ghcr.io/astral-sh/uv:0.13.13 AS uv

# Python 3.15.2, pinned to the multi-platform runtime manifest.
FROM cgr.dev/chainguard/python@sha256:132d5a4bcae283946e429b5f727acd8e13188c56d8cc0dc86a9c4e4c7be50797 AS runtime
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
