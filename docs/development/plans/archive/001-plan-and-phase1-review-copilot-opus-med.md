## Training Hub MCP: two independent reviews (commit `5067782`)

**Overall plan: Revise before proceeding.** The phase structure works, but Phases 2–5 depend on a Garmin login method the current library no longer uses and on a Stryd handoff that's never defined, so Phase 3 can't stop duplicate watch prompts as written.

**Phase 1 implementation: Fix before Phase 2.** Every required gate exists, catches harmless test failures, and passes on the exact review commit in hosted CI (both Python versions) and locally. Three cheap gaps need closing first: a blanket `# type: ignore` passes every gate, the ignore rules miss some provider token and health-export files, and `main` has no branch protection.

---

### 1. Plan findings

**PLAN-01 — High — Phase 3 — the Stryd handoff is never defined**
- **Where:** `docs/development/plans/001-initial-architecture-and-deployment.md:7`, `:39`, `:94-99`
- **Problem:** No step, adapter or tool puts a workout into Stryd, and no step says what happens to the original Garmin workout. Stryd's help center says workouts created in Stryd sync straight to the Garmin calendar.
- **Consequence if built as written:** One of two things happens:
  - The Garmin original stays scheduled, so the watch shows two copies of the run (the duplicate the design exists to prevent).
  - Someone removes the original, and the Garmin calendar sync later sees Stryd's copy as a new item and offers to promote it again.

  It's also unclear which steps are automated and which belong to the athlete or coach.
- **Proposed change:** Define promotion as explicit steps:
  1. The server records intent to promote.
  2. The coach or athlete creates the workout in Stryd. State plainly that this is manual or out of scope for the server.
  3. The server removes the Garmin original from the calendar with `unschedule_workout`, which keeps the workout template.
  4. The server links Stryd's copy in Garmin as a mirror of the original.

  Add a rule for recognising calendar items that came from Stryd.
- **Live experiment needed:** Create a test Stryd workout, then record:
  - which Garmin calendar fields show it came from Stryd;
  - how long the sync takes (Stryd says new workouts sync immediately and plans sync overnight);
  - whether an unscheduled Garmin template still reaches the watch.
- **Resolve by:** before Phase 3 begins.

**PLAN-02 — High — Phase 3 — workout identity, state machine and handoff tools are underspecified**
- **Where:** `…/001-initial-architecture-and-deployment.md:95-99`, `AGENTS.md:18-21`
- **Problem:** "Stable Garmin identity" is never defined, and the Phase 3 tools only create and delete. Editing a workout therefore means delete plus re-create, which produces a new workout ID and a new schedule ID.
- **Consequence if built as written:**
  - The state row is orphaned and the edited workout is treated as new, so it can be promoted a second time.
  - A crash between the Stryd step and the state write cannot be recovered.
  - The three states can't express a removed or missed workout.
  - No tool lets the coach list, advance or reconcile the handoff.
  - "Completed" has no rule for matching an activity to the scheduled workout.
- **Proposed change:**
  - Key state on a server-generated plan item ID. Store Garmin's `workoutId`/`scheduleId` as attributes, and embed the plan item ID in the workout description so the state can be rebuilt if it's lost.
  - Add `update_workout` and `reschedule_workout` tools. The locked `garminconnect` 0.3.22 keeps the IDs for both.
  - Add `promoting`, `cancelled` and `missed` states. Make transitions idempotent compare-and-set updates.
  - Add handoff tools such as `handoff_list_due`, `handoff_mark_promoted` and `handoff_reconcile`.
  - Compute the 14-day window in the athlete's time zone, not the droplet's UTC.
  - Define the activity-to-workout matching rule after the PLAN-01 experiment.
- **Resolve by:** before Phase 3 begins.

**PLAN-03 — High — Phases 2 and 5 — Garmin login assumes the old `garth` library**
- **Where:** `…/001-initial-architecture-and-deployment.md:34`, `:72`, `:87`
- **Evidence:** The locked `garminconnect` 0.3.22 no longer depends on `garth`. It stores tokens as `garmin_tokens.json` at the path given by `GARMINTOKENS`, and it rejects old garth-format tokens (`api/_common.py:555`). It handles MFA with `login(return_on_mfa=True)` followed by `resume_login(state, code)`.
- **Consequence if built as written:** An adapter written to the plan sets `GARTH_HOME`, which the library ignores, so login never persists. Line 34 also puts tokens under `~`, which conflicts with `ProtectHome=yes` at line 108.
- **Proposed change:** Replace the `garth` references with a typed `GARMIN_TOKENSTORE` setting pointing at `/var/lib/training-hub-mcp/garmin/`. Use the two-step MFA flow.
- **Resolve by:** before Phase 2 begins.

**PLAN-04 — High — Phases 2 and 5 — no headless login or re-login design; Garmin may rate-limit the droplet**
- **Where:** `…/001-initial-architecture-and-deployment.md:87`, `:111`
- **Problem:** MCP tool calls can't prompt for an MFA code, and the plan doesn't say how a first login or a re-login after token expiry happens. Upstream `cyberjunky/python-garminconnect#350` shows Cloudflare and Garmin returning 429 on login attempts. Discussion #387 reports that repeated full logins kept an IP rate-limited for days.
- **Consequence if built as written:** A server that retries the password login when a token fails could lock out the droplet's IP.
- **Proposed change:**
  - Add a `training-hub-mcp garmin-login` command that runs as the service user and writes the token file with mode 0600.
  - The server never logs in with the password on its own. When tokens fail, it returns a safe `reauth_required` error and backs off.
  - Decide whether `GARMIN_PASSWORD` needs to be in the runtime environment at all (owner decision Q2).
- **Live experiment needed:** From a DigitalOcean droplet, do one login with MFA, then confirm the tokens are reused and refreshed over several days without another login.
- **Resolve by:** design before Phase 2 begins; run the experiment during Phase 2, not Phase 5.

**PLAN-05 — Medium — Phase 4 — the Cronometer approach is unofficial and fragile**
- **Where:** `…/001-initial-architecture-and-deployment.md:6`, `:35`, `:102`
- **Problem:** The GWT-RPC export relies on hashes and nonces that change whenever Cronometer redeploys its site. Existing clients such as `PreritO/pycronometer` describe themselves as unofficial. The plan doesn't cover:
  - Cronometer two-factor login;
  - where the Cronometer session is stored;
  - what the server does when the protocol drifts;
  - whether the terms of service allow this.
- **Consequence if built as written:** Nutrition tools break without warning after a Cronometer release.
- **Proposed change:**
  - Run a time-boxed feasibility spike first.
  - Store the session under `/var/lib/training-hub-mcp/cronometer/`.
  - Return a typed `provider_unavailable` error when the protocol drifts.
  - Build contract fixtures from synthetic CSVs.
  - Decide whether Cronometer data that already syncs into Garmin is enough (owner decision Q4).
- **Resolve by:** before Phase 4 begins.

**PLAN-06 — Medium-High — Phase 5 — the server process can read the 1Password service-account token**
- **Where:** `…/001-initial-architecture-and-deployment.md:70`, `:46`
- **Problem:** `op run` passes its environment to the child process, including `OP_SERVICE_ACCOUNT_TOKEN`. I couldn't run this live here; check it on the droplet.
- **Consequence if built as written:** Any bug or dependency in the Python server can read the whole vault, and the token is visible in `/proc/<pid>/environ`. Startup also depends on reaching 1Password, and rotating the bearer token needs a restart.
- **Proposed change:**
  - Start the server with `op run --env-file=… -- env -u OP_SERVICE_ACCOUNT_TOKEN <python> -m training_hub_mcp`.
  - Give the service account read-only access to one vault.
  - Run as a dedicated non-root user with `StateDirectory=training-hub-mcp` and `StateDirectoryMode=0700`.
  - Set `HOME` or `XDG_CONFIG_HOME` to a writable path for `op`, because `ProtectHome=yes` hides the user's home directory.
  - Document that rotating the bearer token means restarting the service.
- **Resolve by:** Phase 5. Changing it later is cheap.

**PLAN-07 — Medium — Phase 2 — authentication and transport details are missing**
- **Where:** `…/001-initial-architecture-and-deployment.md:71`, `:86`
- **Problem:**
  - FastMCP's built-in `StaticTokenVerifier` uses a plain dictionary lookup and its docstring says not to use it in production.
  - The MCP SDK can check the `Host` header against an allow-list (`allowed_hosts`), but behind Caddy that list must name the public hostname.
  - Stateful Streamable HTTP sessions are lost on every restart.
  - I couldn't confirm whether Caddy's access log hides the `Authorization` header.
  - Claude.ai custom connectors now accept a static `Authorization` header; other clients might require OAuth.
- **Consequence if built as written:** Ad-hoc middleware may send 401 responses that clients don't understand. Restarts break active client sessions. The token could end up in a log.
- **Proposed change:**
  - Implement a `TokenVerifier` subclass that uses `hmac.compare_digest`.
  - Use `stateless_http=True`.
  - Configure `allowed_hosts` with the public hostname.
  - Confirm or disable Caddy access logging.
  - Name the target MCP client (owner decision Q1).
- **Resolve by:** Phase 2.

**PLAN-08 — Medium — Phases 2–4 — blocking calls, concurrency and SQLite settings aren't specified**
- **Where:** `…/001-initial-architecture-and-deployment.md:30-39` (not addressed)
- **Problem:** `garminconnect` makes blocking HTTP calls, while FastMCP runs on an async event loop. A token refresh rewrites the token file.
- **Consequence if built as written:** Provider calls stall the event loop. Two requests refreshing at once can race on the token file. Bursts of calls can trigger 429s.
- **Proposed change:**
  - Run provider calls in worker threads (`anyio.to_thread`) behind one lock per provider.
  - Use a single server worker process.
  - Add short-lived caching and a request budget.
  - Open SQLite in WAL mode with `busy_timeout` and a `schema_version` table for migrations.
- **Resolve by:** Phase 2 for the provider calls, Phase 3 for SQLite.

**PLAN-09 — Medium — Phases 2–4 — rules for leaking data into errors and logs are stated but not built in**
- **Where:** `…/001-initial-architecture-and-deployment.md:61`, `:87`, `AGENTS.md:25-28`
- **Problem:** Pydantic v2 validation errors include the rejected input values by default. Provider libraries log URLs at debug level. Tools could return raw provider payloads.
- **Consequence if built as written:** Health values or account details can show up in client errors and journald.
- **Proposed change:**
  - Set `ConfigDict(hide_input_in_errors=True)` on the boundary models.
  - Set provider loggers to WARNING.
  - Return summarised typed fields only, never raw payloads.
  - Map exceptions to fixed safe messages, and test that a synthetic marker value never appears in the output.
- **Resolve by:** Phase 2.

**PLAN-10 — Medium-High — Phase 5 — the one-command deploy is underspecified and state isn't durable**
- **Where:** `…/001-initial-architecture-and-deployment.md:108-112`
- **Problem:** The plan leaves these open:
  - which machine runs the command and with which tools (`op`, `doctl`, `ssh`);
  - how the droplet is identified, by tag or name;
  - a reserved IP, so DNS survives a rebuilt droplet;
  - a cloud firewall allowing only ports 22, 80 and 443;
  - SSH host-key trust on first connect;
  - how a release is delivered (git tag plus `uv sync --locked`);
  - how Python 3.15.2 gets onto Ubuntu (uv-managed, since apt won't have it);
  - rollback;
  - waiting for DNS before Caddy requests a certificate, to avoid ACME rate limits;
  - backups.
- **Consequence if built as written:** Reruns keep `/var/lib`, but losing or rebuilding the droplet loses `state.db` and the provider sessions.
- **Human steps the plan assumes but doesn't list:**
  - creating the 1Password vault and items;
  - creating the service account, which needs a 1Password admin, and storing its one-time token;
  - creating the DigitalOcean API token;
  - getting a DNS provider token or creating the record manually;
  - the domain name;
  - entering the Garmin MFA code;
  - Cronometer two-factor, if enabled;
  - configuring the MCP client.
- **Proposed change:**
  - List the human steps as up-front preflight checks.
  - Put `/var/lib/training-hub-mcp` on a DigitalOcean Volume, or enable backups, and add a backup/restore check.
  - Stop the service, run migrations, then start it.
  - Extend the final verification: port 8000 isn't reachable from outside, the service runs as non-root, and the state directory is 0700.
- **Resolve by:** before the Phase 5 PR. Choose the volume and reserved IP before the first droplet is created.

**PLAN-11 — Medium — Phases 2 and 5 — the Stryd weight rule depends only on not adding a write tool**
- **Where:** `…/001-initial-architecture-and-deployment.md:9`, `:92`
- **Evidence:** The locked `garminconnect` includes weight-related writes: `add_weigh_in`, `add_body_composition` and `update_user_settings` (`api/body.py:57`, `:107`; `api/base.py:983`). Stryd's docs describe an optional Apple Health weight sync that Stryd itself does not recommend.
- **Consequence if built as written:** Nothing stops a later tool from being added that calls one of these writes. An account-level sync setting could also change Stryd weight outside this server.
- **Proposed change:**
  - Give the Garmin adapter an explicit list of allowed provider methods.
  - Add a unit test asserting that no registered tool or adapter method writes weight, body composition or profile settings. Don't flag the strength-step `weight_kg` load field.
  - Add a one-off owner check of the Stryd sync settings (owner decision Q3).
- **Resolve by:** Phase 2.

**PLAN-12 — Medium — Sequencing — providers are proven late and acceptance criteria are missing**
- **Where:** `…/001-initial-architecture-and-deployment.md:79-112`
- **Problem:** Garmin login from a cloud IP is first tried in Phase 5. Cronometer feasibility is first tried in Phase 4. The Stryd sync behaviour is never tested. Only Phases 1 and 5 have acceptance criteria.
- **Consequence if built as written:** Earlier phases can be built on assumptions that fail late.
- **Proposed change:**
  - Add a spike step before Phase 2 covering the PLAN-01, PLAN-04 and PLAN-05 experiments.
  - Give each phase an acceptance check. For Phase 2: a local authenticated client initializes and lists tools; an unauthenticated request gets 401; recorded-fixture adapter tests pass.
- **Resolve by:** before Phase 2.

**PLAN-13 — Low — Documentation consistency**
- **Where:** `…/001-initial-architecture-and-deployment.md:21`, `:50`, `:57`, `:66-67`
- **Problems:**
  - The tool lists at lines 21 and 50 leave out tools that Phase 1 actually runs.
  - Line 67 runs `yamllint` on the `Caddyfile`, which is not YAML.
  - Line 66 covers only `deploy/*.sh`, but `scripts/` already exists.
  - Line 57 requires squash-merged PRs, but the Phase 1 commit was pushed directly to `main`.
- **Proposed change:** Align the tool lists. Use `caddy validate` / `caddy fmt --diff` for the Caddyfile. Change the shell scope to `**/*.sh`.
- **Resolve by:** Phase 5, or opportunistically.

---

### 2. Phase 1 implementation findings

**P1-01 — Medium — a blanket `# type: ignore` hides real type errors — blocks Phase 2**
- **Where:** `pyproject.toml:37-53`, against the rule in `AGENTS.md:41-42`
- **Reproduction:** Add this file to `src/training_hub_mcp/m.py`:
  ```python
  def f(x: object) -> int:
      return x  # type: ignore
  ```
  All 10 hooks pass.
- **Impact:** The rule that suppressions must be targeted and justified isn't enforced. Phase 2 is where provider-boundary suppressions will start to appear.
- **Fix:**
  - Ruff: add `"PGH"` to the lint selection, for PGH003 (blanket type-ignore) and PGH004 (blanket noqa).
  - mypy: set `enable_error_code = ["ignore-without-code"]`.
  - Pyright: set `reportUnnecessaryTypeIgnoreComment = "error"`.
- **Acceptance:** The file above fails Ruff and mypy. The same line with `# type: ignore[return-value]` passes mypy.

**P1-02 — Medium — the ignore rules miss provider token and health-export files — blocks Phase 2**
- **Where:** `.gitignore:225-235`
- **Evidence:** `git check-ignore --no-index` shows these paths are *not* ignored:
  - `garmin_tokens.json` (the actual token-file name in `garminconnect` 0.3);
  - `oauth1_token.json` and `oauth2_token.json`;
  - `servings.csv` and `dailysummary.csv` (Cronometer export names);
  - `activity.fit`;
  - `op.env` and `deploy/op.env`;
  - `cronometer-session.json`.
- **Impact:** Gitleaks doesn't flag health data in CSV or FIT files, so the ignore rules are the only guard against committing them. Phase 2 is the first phase that writes Garmin tokens to disk locally.
- **Fix:** Add `garmin_tokens.json`, `oauth[12]_token.json`, `*.csv`, `*.fit`, `*.tcx`, `*.gpx`, `op.env` and `*session*.json`. Add exceptions `!tests/fixtures/**` and `!tests/fixtures/` for synthetic fixtures. Optionally add a pytest contract that checks the rules with `git check-ignore`.
- **Acceptance:** `for p in garmin_tokens.json servings.csv activity.fit op.env deploy/op.env; do git check-ignore -q --no-index "$p" || echo "NOT IGNORED $p"; done` prints nothing. `git check-ignore --no-index tests/fixtures/sample.csv` exits 1.

**P1-03 — Medium — `main` is unprotected, so CI can't block a merge — blocks Phase 2 (owner repository setting)**
- **Where:** repository settings. The plan expects otherwise at `…/001-initial-architecture-and-deployment.md:57` and `:79`.
- **Evidence:**
  - `gh api …/branches/main/protection` returns 404 "Branch not protected".
  - There are no rulesets.
  - There are no pull requests; the review commit was pushed straight to `main`.
  - Secret scanning and push protection *are* enabled.
- **Impact:** Every quality gate is advisory. A failing Phase 2 PR could still be merged.
- **Fix:** Protect `main`, or add a ruleset:
  - require a pull request;
  - require the checks `validate (3.13)` and `validate (3.15.2)`;
  - block force pushes;
  - optionally allow only squash merges.
- **Acceptance:** `gh api repos/sboagy/training-hub-mcp/branches/main/protection --jq '.required_status_checks.contexts'` lists both checks.

**P1-04 — Low — CI quality tools aren't version-pinned — doesn't block**
- **Where:** `.github/workflows/ci.yml:21-25`
- **Evidence:** CI installed whatever Homebrew had that day: uv 0.13.13, shellcheck 0.12.0, gitleaks 8.30.1. Local uv is 0.11.21.
- **Impact:** Gitleaks rule changes or tool upgrades can change results without any repository change. Hosted runs can't be reproduced exactly.
- **Fix:** Pin versions, for example `astral-sh/setup-uv` pinned to a commit SHA with an explicit `version:`, and download pinned release binaries with checksums. At minimum, print each tool's version in the log.
- **Acceptance:** The workflow names explicit versions, and they appear in the run log.

**P1-05 — Low — some files fall outside the gates' file selection — doesn't block**
- **Where:** `pyproject.toml:45` and `:52`; `.pre-commit-config.yaml:37-46`
- **Evidence:**
  - A Python file with a type error at `deploy/render.py` passed mypy and Pyright, because both only check `src` and `tests`. Ruff still lints it.
  - An extensionless, non-executable Bash script at `deploy/bootstrap-droplet` skipped ShellCheck and shfmt. The same file made executable was checked and failed.
- **Fix:** Either widen the mypy and Pyright paths, or state in `AGENTS.md` that Python lives only in `src/` and `tests/`, and that shell scripts use `.sh` or are executable.
- **Acceptance:** Repeat both probes. Each either fails, or matches the documented rule.

**P1-06 — Low — the `garminconnect` version range allows the old garth-based API — doesn't block**
- **Where:** `pyproject.toml:12`
- **Evidence:** `garminconnect>=0.2` admits pre-0.3 releases, which use the old token format and login API. The lock pins 0.3.22, so nothing breaks today.
- **Fix:** Change it to `garminconnect>=0.3.22,<0.4` and regenerate `uv.lock`.
- **Acceptance:** `uv lock --check` passes and `uv tree | grep garminconnect` shows 0.3.x.

Every other Phase 1 deliverable meets the requirements:
- The `.env.template` exception is correctly limited to the root file. A `.env.template` in a subdirectory is ignored.
- The 1Password `op://Training-Hub-MCP/<item>/<field>` format is enforced by a test. It fails when a different vault or a plain-text value is used.
- `AGENTS.md` and `.github/copilot-instructions.md` cover surgical edits, repeated failures, secret and health-data hygiene, mandatory validation, strict typing, Pydantic boundaries and the Stryd weight rule.

The skeleton tests only prove that the package is installed and that the template uses 1Password references; they prove nothing about runtime behaviour, which is expected for Phase 1.

---

### 3. Validation evidence

**Checks I ran**

| Check | Environment | Result | Evidence |
|---|---|---|---|
| Hosted CI on exact SHA `50677828…` | GitHub Actions run 47747322479, ubuntu-24.04 | Pass, both legs | Python 3.13.18 and 3.15.2 legs: all 10 hooks Passed; history scan "2 commits scanned, no leaks found" |
| `uv sync --locked` on clean clone | macOS arm64, uv 0.11.21, Python 3.15.2 | Pass | Exit 0 |
| Python 3.13 floor | Local, uv-managed 3.13.5 | Pass | `uv sync --locked`, import, and pytest (2 passed) |
| `pre-commit validate-config` | Local | Pass | Exit 0 |
| Documented `git ls-files … \| xargs -0 pre-commit run --files` | Local, 3.15.2 | Pass | All 10 hooks Passed |
| `gitleaks git --log-opts=--all` | Local, gitleaks 8.30.1 | Pass | 2 commits, no leaks |
| `uv build`, then install the wheel into a fresh 3.13 venv and import | Local | Pass | Wheel holds the package and LICENSE; imports fastmcp 3.4.13 and pydantic 2.14.4 |
| Synthetic GitHub-token leak in new `.py` and `.txt` files | Disposable clone | Blocked (good) | Secrets hook Failed, exit 1 |
| Commit-time hook with a synthetic leak | Disposable clone, hook installed | Blocked (good) | Commit exit 1 |
| `--no-verify` leak commit, then history scan | Disposable clone | Detected (good) | `gitleaks git` exit 1 |
| Default Gitleaks rules vs synthetic project secrets | Local | Detected (good) | Service-account token, bearer env value, bearer header and password all exit 1 |
| Unquoted shell variable in `.sh` / extensionless executable / extensionless non-executable | Disposable clone | Fail / Fail / **Skipped** | Feeds P1-05 |
| Failing test; trailing-space YAML; bad workflow expression | Disposable clone | All fail (good) | Pytest, yamllint and actionlint each Failed |
| Wrong 1Password vault, or plain-text value, in `.env.template` | Disposable clone | Fail (good) | Pytest Failed |
| Blanket `# type: ignore` over a real type error | Disposable clone | **Passed all gates** | P1-01 |
| Python with a type error under `deploy/` | Disposable clone | **Passed mypy and Pyright** | P1-05 |
| Ignore-rule probes | `git check-ignore --no-index` | Gaps found | P1-02 |
| Branch protection and secret scanning | `gh api` | No protection; scanning and push protection on | P1-03 |

**Verified by reading the code or docs**

| Check | Source | Result | Evidence |
|---|---|---|---|
| `garminconnect` 0.3.22 auth model | Locked package source | `garth` assumption is stale | `GARMINTOKENS`, `garmin_tokens.json`, `return_on_mfa`/`resume_login`, old-token rejection at `_common.py:555` |
| FastMCP static token verifier | Locked package source | Not constant-time | Dict `.get`; docstring says "Never use this in production" |
| Stryd → Garmin workout sync; Claude static-header auth; Garmin login 429s | Upstream docs and issues | Recorded in PLAN-01, PLAN-07, PLAN-04 | help.stryd.com, claude.com docs, `cyberjunky/python-garminconnect#350` |
| CI on fork PRs | `ci.yml` | Workable | `contents: read`, no secrets, checkout pinned to a SHA that matches tag v6 (latest is v7.0.1) |

**Could not verify**

| Check | Blocker |
|---|---|
| `op run` passing `OP_SERVICE_ACCOUNT_TOKEN` to the child (PLAN-06) | Needs a live 1Password service account; out of scope for a review |
| Garmin login and MFA from a DigitalOcean IP; token lifetime | Needs real credentials and a droplet |
| Which Garmin calendar fields mark a Stryd-originated workout | Needs live accounts |
| Cronometer GWT stability and two-factor behaviour | Needs live accounts |
| Caddy access-log handling of the `Authorization` header | Nothing deployed yet (Phase 5) |

The working tree is unchanged, and the disposable clones under `/tmp` were deleted.

---

### 4. Owner decisions and authoring-agent handoff

**Questions for the owner**

1. **Q1 — Which MCP client will connect?** This decides whether a static bearer token is enough or OAuth is needed. *Recommendation:* if it's Claude, the static header is fine (Claude.ai documents static header auth as of 2026-12-04).
2. **Q2 — Should the runtime hold the Garmin password, or only the token file?** *Recommendation:* token file only, with re-login done manually through the `garmin-login` command.
3. **Q3 — Who creates workouts in Stryd: the athlete, the coach, or a future Stryd adapter?** Also confirm that Stryd's weight sync from Apple Health or Garmin is off. *Recommendation:* manual creation for now, with the server only tracking state and reconciling.
4. **Q4 — Should Cronometer stay in scope given the GWT fragility, or is nutrition data already flowing into Garmin enough?** *Recommendation:* run a spike before committing to Phase 4.
5. **Q5 — Accept the cost of a DigitalOcean Volume and backups for state?** *Recommendation:* yes.
6. **Q6 — Which DNS provider, and should the deploy command be allowed to edit DNS?**

**Resolve before Phase 2:** P1-01, P1-02, P1-03, PLAN-03, PLAN-04 (design), PLAN-12

**Resolve in a later phase:**
- Phase 2: PLAN-07, PLAN-08 (provider calls), PLAN-09, PLAN-11, P1-06
- Before Phase 3: PLAN-01, PLAN-02
- Phase 3: PLAN-08 (SQLite)
- Before Phase 4: PLAN-05
- Phase 5: PLAN-06, PLAN-10, PLAN-13
- Any time: P1-04, P1-05

**Optional suggestions (not requested fixes)**
- Expand the two-line `README.md` with a setup and validation section.
- Add a `concurrency` group to CI to cancel superseded runs.
- Give the repeated-failure rule in `.github/copilot-instructions.md` an explicit attempt limit.