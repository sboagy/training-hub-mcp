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
- Track each planned run by a local occurrence ID across schedule edits,
  rescheduling and Stryd mirrors. Use the athlete's time zone for the 14-day
  window. The AI Coach reads the Garmin occurrence through Training Hub MCP
  and calls `endurance_create_workout` through its authorized Stryd MCP
  connection. Persist the create payload and `request_id` before the call and
  reuse both on retry. Keep the required `goal` free of personal and health
  data. Only edit standalone workouts linked to this occurrence. Keep the
  original scheduled until Training Hub's periodic reconciler verifies its
  unique Garmin mirror. General calendar mutations must respect handoff state.
- **Never change Stryd athlete weight.** Never expose a tool or call a provider
  operation that writes it, including indirect profile sync from scale data.
  Critical Power comparisons depend on a fixed weight baseline. Check the
  coaching client's effective Stryd tool permissions separately after changes
  to its catalog or grants. Keep handoffs disabled if a weight-changing tool
  remains callable.
- Validate environment settings, MCP inputs, provider responses and parsed CSV
  rows with typed Pydantic v2 models at their boundaries. Carry validated types
  through the application. Translate upstream, MFA and expired-session errors
  into safe messages without raw input values.
- Serve FastMCP Streamable HTTP at `127.0.0.1:8000/mcp` behind Caddy HTTPS.
  Use OAuth for standalone Gemini and ChatGPT. Validate tokens and authorize
  the athlete for every tool. Use `hmac.compare_digest` in local static-token
  tests. For production on Ubuntu, systemd supervises the pinned Training Hub Docker
  image. Resolve the runtime template on the host and pass only required settings
  into the container. Keep `OP_SERVICE_ACCOUNT_TOKEN` on the host. Use Linux host
  networking to retain the application’s loopback bind behind Caddy.
  Keep the scoped service-account token in root-owned mode-0600
  `/etc/training-hub-mcp/op.env`. Provider sessions and `state.db` belong under
  mode-0700 `/var/lib/training-hub-mcp/`. The server loads the Garmin token
  store without a password. An operator supplies credentials only to the
  separate `garmin-login` command.

## Implementation conventions

- Use Python 3.13-compatible syntax, built-in generics, explicit return types
  and `X | None`. Develop on the stable interpreter pinned in `.python-version`.
  Manage dependencies with `uv` and include `uv.lock` with dependency changes.
- Run strict mypy and strict Pyright on package code, scripts and tests. Keep
  project Python files in visible source directories. Justify any necessary
  `Any` or targeted suppression at the provider boundary. Keep untyped values
  out of public tool signatures.
- Follow Ruff formatting and the lint families in `pyproject.toml`, including
  security, imports, annotations, async usage and upgrades. Tests use pytest,
  synthetic fixtures and mocked provider traffic.
- Give shell scripts a `.sh` suffix or mark extensionless scripts executable
  so pre-commit identifies their shebang. Start Bash scripts with a Bash
  shebang and `set -euo pipefail`. Quote variable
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
