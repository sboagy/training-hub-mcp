# Training Hub MCP

Follow the [agent guardrails](.github/copilot-instructions.md) and
[architecture plan](docs/development/plans/001-initial-architecture-and-deployment.md).
Phase 1 provides packaging, quality gates and public-repository protections.
Each subsequent phase gets a separate review.

## Architecture and domain rules

- Keep MCP transport and authentication in `server.py`, environment settings in
  `config.py`, provider I/O in `adapters/`, MCP schemas and orchestration in
  `tools/`, and SQLite handoff state in `state.py`, all under
  `src/training_hub_mcp/`.
- Garmin Connect owns the multi-sport workout calendar, activities, readiness
  and scale biometrics. Use `garminconnect` for provider I/O. Cronometer owns
  logged nutrition and biometrics. Isolate GWT sessions and CSV parsing in its
  adapter.
- Track running workouts in the rolling 14-day Stryd handoff by stable Garmin
  identity. Preserve the full Garmin calendar and prevent duplicate watch
  prompts on retries. The states are `pending_garmin`, `promoted_to_stryd` and
  `completed`.
- **Never change Stryd athlete weight.** Never expose a tool or call a provider
  operation that writes it, including indirect profile sync from scale data.
  Critical Power comparisons depend on a fixed weight baseline.
- Validate environment settings, MCP inputs, provider responses and parsed CSV
  rows with typed Pydantic v2 models at their boundaries. Carry validated types
  through the application. Translate upstream, MFA and expired-session errors
  into safe messages without raw input values.
- Serve FastMCP Streamable HTTP at `127.0.0.1:8000/mcp` behind Caddy HTTPS.
  Verify bearer tokens with `hmac.compare_digest`. The Ubuntu systemd service
  runs `op run --env-file=/opt/training-hub-mcp/.env.template -- ...`.
  Keep the scoped service-account token in root-owned mode-0600
  `/etc/training-hub-mcp/op.env`. Provider sessions and `state.db` belong under
  mode-0700 `/var/lib/training-hub-mcp/`.

## Implementation conventions

- Use Python 3.13-compatible syntax, built-in generics, explicit return types
  and `X | None`. Develop on the stable interpreter pinned in `.python-version`.
  Manage dependencies with `uv` and include `uv.lock` with dependency changes.
- Run strict mypy and strict Pyright on source and tests. Justify any necessary
  `Any` or targeted suppression at the provider boundary. Keep untyped values
  out of public tool signatures.
- Follow Ruff formatting and the lint families in `pyproject.toml`, including
  security, imports, annotations, async usage and upgrades. Tests use pytest,
  synthetic fixtures and mocked provider traffic.
- Start Bash scripts with a Bash shebang and `set -euo pipefail`. Quote variable
  expansions. ShellCheck at style severity and `shfmt -d` must both pass.
- Check YAML with `yamllint --strict -d relaxed` and workflow syntax and
  expressions with `actionlint`. Keep CI read-only and usable from fork PRs.

## Validation

Install uv, Node.js (for Pyright), ShellCheck, shfmt, actionlint and Gitleaks
on PATH. Run the following from the repository root. The file list includes
untracked, non-ignored files so the first review covers newly created files.

```bash
uv sync --locked
uv run --locked pre-commit validate-config
git ls-files --cached --others --exclude-standard -z |
  xargs -0 uv run --locked pre-commit run --files
gitleaks git --redact --no-banner --log-opts=--all
```

Install commit-time checks with `uv run --locked pre-commit install`. CI runs
the hooks over the whole checkout on Python 3.13 and the pinned stable runtime
and scans full Git history. Every check must finish with zero diagnostics.
