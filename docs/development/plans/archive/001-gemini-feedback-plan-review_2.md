# Plan 001 and Phase 1 — Re-review

- **Baseline:** `50677828cba049db8d4235730fbbf90e7b6c1b58` plus the uncommitted revision described in [001-plan-and-phase1-review-response.txt](./001-plan-and-phase1-review-response.txt)
- **Previous review:** [001-plan-and-phase1-review-copilot-opus-med.md](./001-plan-and-phase1-review-copilot-opus-med.md)
- **Date:** 2026-12-07

## Re-review of the authoring agent's response (uncommitted revision on top of `5067782`)

**Overall plan: Revise before proceeding.** The revision fixes most of the first-round findings, but two parts of the new design still need work before the phases that depend on them: the Stryd handoff and its weight rule (Phase 3), and how Phase 2 acceptance gets a public endpoint.

**Phase 1 implementation: Ready for Phase 2, once the revision passes hosted CI.** Reading the diff, every requested fix is in place, and the owner has accepted the branch-protection risk. The new CI installer has never run on a GitHub runner, and this session no longer had a shell, so I couldn't rerun the gates locally.

### 1. Status of round-1 findings

| ID | Status | Notes |
|---|---|---|
| PLAN-01 | Partly resolved | The handoff is now defined: Training Hub prepares, the coach creates in Stryd, Training Hub confirms. What remains is in R-01, R-02 and R-03. |
| PLAN-02 | Partly resolved | Local occurrence ID, the full set of states, `request_id` reuse and compare-and-set transitions are all in. What remains is R-04. |
| PLAN-03 | Resolved | `GARMIN_TOKENSTORE`, `return_on_mfa` and `resume_login`, and the exact `garminconnect==0.3.22` pin. |
| PLAN-04 | Resolved in the design | An operator-only `garmin-login`, `reauth_required`, and no password retries. Testing from a cloud IP moves to Phase 2. |
| PLAN-05 | Resolved | A Cronometer test with two-factor login enabled is now a gate, with a fallback. |
| PLAN-06 | Resolved | `env -u OP_SERVICE_ACCOUNT_TOKEN`, `HOME` set to the state directory, absolute paths, and a boolean environment check at acceptance. |
| PLAN-07 | Mostly resolved | Auth0 with stateless HTTP, host allow-listing, and Caddy access logs off. What remains is R-05. |
| PLAN-08, PLAN-09 | Resolved | |
| PLAN-10 | Resolved, pending owner | The backup destination and the IP/DNS approach are left as owner decisions. |
| PLAN-11 | Resolved inside Training Hub | Not enforced across the coach's Stryd connection; see R-02. |
| PLAN-12 | Partly resolved | Each phase now has an experiment and an acceptance check. What remains is R-06. |
| PLAN-13 | Mostly resolved | Small inconsistencies remain; see R-08. |
| P1-01 | Resolved (by inspection) | `PGH` rules, `ignore-without-code`, `reportUnnecessaryTypeIgnoreComment`. |
| P1-02 | Resolved (by inspection) | New ignore rules plus a `git check-ignore` regression test that includes the fixture exception. |
| P1-03 | Risk accepted by owner | The plan now says the maintainer checks CI by hand (plan §3). |
| P1-04 | Resolved, not yet run in CI | The uv, gitleaks and actionlint checksums match the upstream release files. I couldn't independently check shfmt (no checksum file at that URL) or ShellCheck. |
| P1-05 | Resolved (by inspection) | mypy now checks `files = ["."]` with `exclude_gitignore`; Pyright checks `include = ["."]`; `AGENTS.md` documents the shell-script naming rule. |
| P1-06 | Resolved | Pinned to `==0.3.22` in both the manifest and the lock. |

### 2. Remaining plan findings

**R-01 — Medium — Phase 3 — the Stryd write capability is reported by a model, and there's no fallback**
- **Where:** plan §4 "Provider feasibility"; response lines 37-42.
- **Evidence:** Stryd's public MCP page (dated November 5, 2026) says "Today it only reads… Writing back to Stryd is coming soon, and it will be something you turn on yourself." The only evidence for the write tools is Gemini's own report of the tools it sees, and a model's description of its tool list isn't reliable.
- **Consequence if built as written:** If the write tools aren't really available, or need an opt-in that hasn't been turned on, Phase 3 can't be delivered and the plan has no alternative.
- **Change:**
  - Record the tool list and argument schemas from a deterministic client, such as Gemini Developer Mode or MCP Inspector.
  - Define a fallback: the athlete creates the workout in the Stryd app, and Training Hub reconciles it the same way.
- **Resolve by:** before Phase 3.

**R-02 — Medium-High — Phase 3 — the weight rule can't be enforced on the coach's Stryd connection**
- **Where:** plan §1, "CRITICAL DOMAIN INVARIANT"; §4 Phase 3.
- **Consequence if built as written:** The design now gives the coach a separate Stryd connection with write tools, and Training Hub has no control over it. Stryd exposes `profile` and `preferences` resources and says more writes are coming. If a profile or weight write appears, nothing in this system blocks it.
- **Change:**
  - Add an acceptance check that the Stryd tool list has no profile, settings or weight writes.
  - Add an instruction to the coaching client forbidding them.
  - If a client lets you switch off individual tools, switch those off.
  - Repeat the check whenever Stryd changes its tool list.
  - State in the plan that Training Hub can enforce the rule only for its own tools.
- **Resolve by:** before Phase 3.

**R-03 — Medium-High — Phase 3 — unscheduling the original depends on the coach coming back**
- **Where:** plan §4 Phase 3, "Confirm in Training Hub MCP."
- **Consequence if built as written:** Stryd's mirror can appear in Garmin before the original is unscheduled, and the original is only removed if the coach returns to confirm. If the conversation ends before the mirror shows up, both workouts stay on the watch until the next coaching session, which is the duplicate the design is meant to prevent. The rule for matching a mirror to its original is also left entirely to the experiment.
- **Change:**
  - Add a server-side reconciler (for example a systemd timer, with no LLM involved) that unschedules the original as soon as exactly one matching mirror appears.
  - Flag items that stay in `promoting` too long.
  - If Stryd carries the workout title or description through to Garmin, include an opaque occurrence token there so the mirror can be matched exactly.
- **Resolve by:** before Phase 3.

**R-04 — Medium — Phase 3 — the general Garmin calendar tools can go around the handoff state**
- **Where:** plan §4 Phase 3, the tool list (`garmin_delete_scheduled_workout`, update, reschedule).
- **Consequence if built as written:** The coach could delete or move a workout that's mid-handoff. SQLite would then point at a schedule that no longer exists, or the original could be removed before its mirror is confirmed.
- **Change:** Each calendar write looks up the linked occurrence in the same transaction. It refuses, or updates the occurrence, when the state is `promoting` or `promoted_to_stryd`.
- **Resolve by:** Phase 3.

**R-05 — Medium — Phase 2 — the production secrets template still carries the test token**
- **Where:** `.env.template:1`; `tests/unit/test_foundation.py` requires `MCP_BEARER_TOKEN`; plan §3, "must separate that test token."
- **Consequence if built as written:** The template that production injects keeps the static token, which keeps static-token login available on the public endpoint. The template also has none of the Auth0 secrets: client secret, proxy signing key and storage encryption key.
- **Change:** In Phase 2:
  - Split the local test template from the runtime template.
  - Add the Auth0 references to the runtime template.
  - Make the settings model refuse static-token mode whenever a public host is configured.
  - Update the foundation test to match.
- **Resolve by:** Phase 2.

**R-06 — Medium — Phases 2 and 5 — Phase 2 acceptance needs public HTTPS before Phase 5 builds it**
- **Where:** plan §4 Phase 2 "Acceptance", and the provider-feasibility Garmin cloud login test.
- **Consequence if built as written:** ChatGPT and Gemini can only connect over public HTTPS, and the Garmin test from a cloud IP needs a cloud host. The plan only builds either in Phase 5, so Phase 2 can't be accepted as written.
- **Change:** Name the Phase 2 setup explicitly:
  - a temporary tunnel from the operator's machine for the client tests;
  - a throwaway droplet for the Garmin cloud-login test, which Phase 5 either destroys or adopts by tag.
- **Resolve by:** before Phase 2.

**R-07 — Low-Medium — Phases 4 and 5 — how credentials are handled during login isn't specified**
- **Consequence if built as written:**
  - Phase 5 doesn't say how `garmin-login` receives credentials on the droplet. A careless implementation could leak them into shell history, command-line arguments or logs. Stdin over `ssh -t` avoids that.
  - `CRONOMETER_PASSWORD` is still in the runtime template, while Phase 4 says sign-in is done by an operator. These conflict.
- **Change:** Specify how `garmin-login` receives credentials, and settle whether the Cronometer password belongs in the runtime template.
- **Resolve by:** Phase 4 for Cronometer, Phase 5 for Garmin.

**R-08 — Low — documentation is out of date in places**
- **Where:**
  - The §2 tree still says `server.py` does "Bearer token auth".
  - The `.service` comment still reads `op run --env-file=.env.template`.
  - The §3 Ruff family list leaves out `PGH`.
  - The plan links to `001-gemini-feedback-plan-review.md`, which is untracked; the link breaks unless it's committed.
- **Resolve by:** Phase 2, or opportunistically.

### 3. Phase 1 items to close

**P1-07 — Low — blocks Phase 2 only as a gate**
- **Problem:** The revision isn't committed, and `scripts/install-ci-tools.sh` hasn't run on a runner. It's specific to Linux x86_64, uses `tar` extraction with member paths, and depends on `$GITHUB_PATH` ordering. The runner also has an older ShellCheck at `/usr/bin` that must not be the one used.
- **Acceptance:**
  - Push the revision as a PR.
  - Both `validate` jobs pass on that exact SHA.
  - The "Report quality tool versions" step shows uv 0.13.13, ShellCheck 0.12.0, shfmt 3.15.0, actionlint 1.7.12 and gitleaks 8.30.1.

**Optional suggestions (not requested fixes)**
- Decide whether the review artifacts belong in the public repo: `001-plan-and-phase1-review-copilot-opus-med.md` and `001-plan-and-phase1-review-response.txt`. The Gemini review must be committed if the plan keeps linking to it.
- Checking the whole tree with mypy (`files = ["."]`) will fail with "Duplicate module named" once two files share a name, such as two `conftest.py`. Setting `explicit_package_bases = true` with `mypy_path = "src"` heads that off.
- The fixture exception (`!/tests/fixtures/**/*.csv`) can't override files under a directory that's already ignored, so `tests/fixtures/data/*.csv` stays ignored. Avoid `data/` and `exports/` as fixture subdirectory names.

### 4. Validation evidence for this round

| Check | Result | Evidence |
|---|---|---|
| Read the full working-tree diff and the revised plan | Done | Findings above |
| uv, gitleaks and actionlint checksums vs upstream | All three match | Release `.sha256` and `checksums.txt` files |
| shfmt and ShellCheck checksums | Not verified | No checksum file at the shfmt URL I tried; ShellCheck not fetched |
| Locked versions | Confirmed from `uv.lock` | mypy 2.4.1, Pyright 1.1.414, Ruff 0.17.6, garminconnect 0.3.22 |
| Gemini custom apps | Supported in the web and mobile apps | Google support page. It requires being in the US and 18 or over, a personal account, and Gemini **History turned on**. |
| Stryd MCP write access | Publicly documented as read-only | Stryd help page, November 5, 2026 |
| Local gates on the revision | **Not run** | This session had no shell after the interruption. The author reports all 10 hooks passing on 3.13.5 and 3.15.2. |
| Hosted CI on the revision | **Not available** | Nothing has been pushed yet |

The repository is unchanged by this review.

### 5. Owner decisions

1. **Gemini History:** Custom apps only work with History turned on, so Training Hub's health data will be kept in Google activity history. Do you accept that? If not, ChatGPT should become the primary client.
2. **Stryd fallback:** If write access isn't confirmed, is it acceptable for the athlete to create workouts in the Stryd app while Training Hub reconciles? I recommend yes.
3. **Phase 2 hosting:** Tunnel plus a throwaway droplet, or bring a minimal droplet forward from Phase 5? I recommend the tunnel plus throwaway droplet.
4. **Still open from round 1:** the Auth0 tenant, the backup destination and its cost, and the DNS provider and its permissions.

**Resolve before Phase 2:** P1-07, R-06

**Resolve in a later phase:** R-05 and R-08 (Phase 2); R-01, R-02 and R-03 (before Phase 3); R-04 (Phase 3); R-07 (Phases 4 and 5)