# Plan 001: `training-hub-mcp` Architecture, Quality Gates & Deployment

## 1. Objective & System Role
Build a unified, security-hardened MCP server (`training-hub-mcp`) running on the latest stable Python runtime (Python 3.13+) and deployed to a DigitalOcean Ubuntu droplet. It serves as the primary multi-sport command center and nutrition/readiness bridge for an AI endurance coach, coordinating:
1. **Garmin Connect (`python-garminconnect`):** Master multi-sport workout calendar (runs, cycling, strength), multi-sport activity telemetry, daily active expenditure, HRV, sleep, resting HR, and scale biometrics.
2. **Cronometer (GWT web export wrapper):** Daily calorie intake, macronutrients (protein/carbs/fat/fiber), and logged biometrics.
3. **Stryd Rolling-Window Handoff State (SQLite):** Local state tracking to support a 14-day rolling handoff of running workouts from the master Garmin calendar into Stryd (avoiding duplicate watch workout prompts while keeping a full multi-month multi-sport view in Garmin).

**CRITICAL DOMAIN INVARIANT:** Never expose or invoke any tool or logic that alters the athlete's configured weight in Stryd. Stryd weight must remain a static baseline so Critical Power (CP) stays on a single longitudinal scale.

---

## 2. Repository Structure & Governance Split
This repository is **public**. Zero credentials, OAuth session files, personal health dumps, or local databases may ever be committed.

```
training-hub-mcp/
├── .github/
│   ├── copilot-instructions.md   # Global behavioral guardrails, anti-looping, security & hygiene rules
│   └── workflows/
│       └── ci.yml                # Strict CI: ruff, mypy/pyright, pytest, shellcheck, yamllint, gitleaks
├── AGENTS.md                     # Domain logic, Python 3.13+ conventions, MCP schemas, validation gates
├── docs/
│   └── development/
│       └── plans/
│           └── 001-initial-architecture-and-deployment.md
├── src/
│   └── training_hub_mcp/
│       ├── __init__.py
│       ├── server.py             # FastMCP entrypoint (Streamable HTTP + Bearer token auth)
│       ├── config.py             # Pydantic Settings loading strictly from env vars
│       ├── state.py              # SQLite state store (/var/lib/training-hub-mcp/state.db)
│       ├── adapters/
│       │   ├── garmin.py         # python-garminconnect + persistent ~/.garth OAuth dir
│       │   └── cronometer.py     # Cronometer GWT-RPC session & CSV export parser
│       └── tools/
│           ├── readiness.py      # Sleep, HRV, RHR, daily active expenditure, body comp
│           ├── activities.py     # Multi-sport activity queries & strength set breakdowns
│           ├── calendar.py       # Garmin workout CRUD & 14-day Stryd promotion state tracking
│           └── nutrition.py      # Cronometer daily nutrition summary & macro queries
├── tests/
│   ├── unit/
│   └── fixtures/                 # Sanitized, synthetic payloads only (no real user data)
├── deploy/
│   ├── Caddyfile                 # Automatic TLS reverse proxy -> 127.0.0.1:8000
│   ├── training-hub-mcp.service  # Hardened systemd unit using `op run --env-file=.env.template`
│   └── bootstrap-droplet.sh      # Idempotent Ubuntu setup script (validated by shellcheck)
├── .env.template                 # 1Password `op://` secret references ONLY
├── .gitignore                    # Hardened rules blocking .env*, .garth/, *.db, data/, exports/
├── .pre-commit-config.yaml       # gitleaks, ruff, mypy, shellcheck, yamllint
└── pyproject.toml                # uv/hatchling build, strict mypy/pyright, ruff, pytest config
```

---

## 3. Quality, Typechecking & Security Standards
All code, scripts, and infrastructure configs must pass strict automated checks before any PR merge (squash-merge workflow):

### Python (3.13+)
* **Dependency Management:** `uv` with pinned `uv.lock`.
* **Typing:** Strict static typing enforced via `mypy --strict` and `pyright` (strict mode). No `Any` escape hatches without explicit justification; all external API responses validated into `pydantic` v2 models at the adapter boundary.
* **Linting & Formatting:** `ruff check` (all standard rules + `S` bandit security rules, `I` isort, `UP` pyupgrade, `ANN` annotations, `ASYNC`, `RUF`) and `ruff format --check`.
* **Testing:** `pytest` with `pytest-asyncio` and `respx`/`pytest-mock`; 100% synthetic fixtures.

### Shell & YAML Validation
* **Shell Scripts (`deploy/*.sh`):** Must begin with `set -euo pipefail`, quote all variable expansions, and pass `shellcheck --severity=style` and `shfmt -d`.
* **YAML & Infra (`ci.yml`, `.pre-commit-config.yaml`, `Caddyfile`):** Must pass `yamllint -d relaxed` and `actionlint` (for GitHub Actions).

### Security & Secret Hygiene (Public Repo Guardrails)
* **1Password Secret Injection:** `.env.template` contains only `op://Training-Hub-MCP/<item>/<field>` references. Production runtime executes via `op run --env-file=/opt/training-hub-mcp/.env.template -- ...` backed by a scoped `OP_SERVICE_ACCOUNT_TOKEN` in a `chmod 600` root-owned systemd environment file (`/etc/training-hub-mcp/op.env`).
* **Endpoint Auth & Transport:** MCP server binds to `127.0.0.1:8000` using FastMCP Streamable HTTP (`/mcp`), fronted by Caddy over HTTPS, and enforces constant-time comparison (`hmac.compare_digest`) on `Authorization: Bearer <MCP_BEARER_TOKEN>`.
* **Session & State Persistence:** `~/.garth` OAuth tokens and SQLite sync state live outside the git repository in `/var/lib/training-hub-mcp/` (`chmod 700`).
* **Leak Prevention:** `gitleaks` configured in `.pre-commit-config.yaml` and GitHub Actions CI.

---

## 4. Phased Delivery Milestones

### Phase 1: Governance, Tooling & CI Foundation (PR #1)
* Harden `.gitignore` and create `.env.template`.
* Author `.github/copilot-instructions.md` and `AGENTS.md`.
* Configure `pyproject.toml`, `.pre-commit-config.yaml`, and `.github/workflows/ci.yml` (`ruff`, `mypy --strict`, `pyright`, `pytest`, `shellcheck`, `yamllint`, `actionlint`, `gitleaks`).
* Verify all CI checks pass on an empty/skeleton package before writing adapters.

### Phase 2: Core MCP Server & Garmin Adapter (PR #2)
* Implement `FastMCP` server with Bearer token middleware and `Pydantic` configuration.
* Build `GarminAdapter` wrapping `python-garminconnect` with persistent `GARTH_HOME` token storage and clean error mapping (explicit MFA/token-expiry handling without leaking credentials in logs).
* Implement initial tools:
  * `garmin_get_daily_readiness(date_ymd)` (sleep, HRV, resting HR, Body Battery, active calories)
  * `garmin_list_activities(start_date, end_date, sport_type)`
  * `garmin_get_activity_details(activity_id)`
  * `garmin_get_body_composition(start_date, end_date)`

### Phase 3: Garmin Calendar CRUD & Rolling Stryd Handoff State (PR #3)
* Implement Garmin workout creation, scheduling, listing, and deletion tools:
  * `garmin_get_calendar(start_date, end_date)`
  * `garmin_create_and_schedule_workout(date_ymd, workout_spec)`
  * `garmin_delete_scheduled_workout(schedule_id)`
* Implement SQLite state store (`state.py`) tracking master calendar items vs. items promoted to Stryd (`pending_garmin`, `promoted_to_stryd`, `completed`) so an AI coach can cleanly execute a 14-day rolling promotion window without duplicate watch workouts.

### Phase 4: Cronometer Adapter & Nutrition Tools (PR #4)
* Implement `CronometerAdapter` handling GWT-RPC login/nonce session management and daily nutrition / servings CSV parsing into typed Pydantic models.
* Implement tools:
  * `cronometer_get_daily_nutrition(start_date, end_date)` (kcal, protein_g, carbs_g, fat_g, fiber_g)
  * `cronometer_get_biometrics(start_date, end_date)`

### Phase 5: DigitalOcean Deployment & Smoke Verification (PR #5)
* Write idempotent `deploy/bootstrap-droplet.sh`, `deploy/Caddyfile`, and hardened `deploy/training-hub-mcp.service` (systemd sandboxing: `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `ReadWritePaths=/var/lib/training-hub-mcp`).
* Provide one deployment command for initial setup and subsequent updates. Use `doctl` to create the configured Ubuntu droplet with the deployment SSH public key, or reuse the existing droplet. Wait for SSH, run the bootstrap script, install the selected release, configure the scoped 1Password service account, and start the services. Reruns must preserve provider sessions and SQLite state.
* Inject the DigitalOcean API token from 1Password on the machine running the deployment. Keep it outside the runtime service account’s vault access.
* Automate DNS setup when the deployment has access to the authoritative DNS provider. Identify any required DNS or account authorization up front. During initial Garmin sign-in, prompt for MFA only if the provider requires it.
* Finish by verifying the public HTTPS endpoint rejects unauthenticated requests and an authenticated MCP client can initialize and list tools.
