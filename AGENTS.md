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
- **Restrict Stryd writes to standalone workouts on the owner's calendar.**
  The coach and Training Hub may create, edit, reschedule or delete those workouts.
  Never change Stryd account settings, including athlete weight, Critical Power,
  zones and preferences, or sync scale measurements into Stryd. Also exclude
  gear creation and completed-activity writes, including pairing and unpairing.
  The coaching client owns its Stryd connection. Live Stryd permissions and
  retry checks are deferred. Validate server handoffs with synthetic fixtures.
- Validate environment settings, MCP inputs, provider responses and parsed CSV
  rows with typed Pydantic v2 models at their boundaries. Carry validated types
  through the application. Translate upstream, MFA and expired-session errors
  into safe messages without raw input values.
- Serve FastMCP Streamable HTTP at `127.0.0.1:8000/mcp` behind Caddy HTTPS.
  Use OAuth for standalone Gemini and ChatGPT. Validate tokens and authorize
  the athlete for every tool. Use `hmac.compare_digest` in local static-token
  tests. Production uses a single-node Docker Swarm behind Caddy. Push native
  Docker secrets from the operator machine over verified SSH. Only explicitly
  authorized GitHub Actions may also read from 1Password. Keep 1Password access
  off the Droplet and vault-write permissions out of automation.
  Keep provider sessions envelope-encrypted on a persistent volume. Load the
  wrapping key from a native Docker secret and use memory or private tmpfs
  for plaintext SDK state. The existing Mac and disposable Droplet tests use
  the earlier file-backed login flow. See the architecture plan before migration.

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

## op 1Password cli invocation

Any commands that use `op` you must explicitly ask me to execute in a terminal.
