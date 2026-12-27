FROM ghcr.io/astral-sh/uv:0.13.13 AS uv

# Python 3.15.2, pinned to the multi-platform runtime manifest.
FROM cgr.dev/chainguard/python@sha256:7a4e243d92ce8af16120ca813b7ce38df49cc2c1c1e90d7a605b32a7c12f9146 AS runtime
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
