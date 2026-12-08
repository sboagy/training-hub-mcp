# Plan 001: `training-hub-mcp` Architecture, Quality Gates & Deployment

## 1. Objective & System Role
Build a unified, security-hardened MCP server (`training-hub-mcp`) running on the latest stable Python runtime (Python 3.13+) and deployed to a DigitalOcean Ubuntu droplet. It serves as the primary multi-sport command center and nutrition/readiness bridge for an AI endurance coach, coordinating:
1. **Garmin Connect (`python-garminconnect`):** Master multi-sport workout calendar (runs, cycling, strength), multi-sport activity telemetry, daily active expenditure, HRV, sleep, resting HR, and scale biometrics.
2. **Cronometer (GWT web export wrapper):** Daily calorie intake, macronutrients (protein/carbs/fat/fiber), and logged biometrics.
3. **Stryd calendar:** The AI Coach reads eligible Garmin runs through Training Hub MCP. The required destination for workout creation is Stryd’s official Endurance MCP server, connected separately in the coaching client. Training Hub tracks the 14-day handoff in SQLite and verifies the returning Garmin calendar entry.

A future cross-provider operation could run inside Training Hub through a dedicated Stryd adapter with its own authorization and the same workout-only write restrictions. For example, one tool could read a Garmin run, create its Stryd workout and track the result across retries. The present handoff design uses the coach’s separate Stryd connection.

The primary coaching client is the standalone Gemini app (web/mobile). ChatGPT is the Phase 2 test client and the backup coaching client.

**Stryd write permissions.** The AI Coach and Training Hub may create, edit, reschedule and delete standalone workouts on the owner's calendar. All account settings are outside their write permissions, including athlete weight, Critical Power, zones and preferences. This also rules out indirect changes such as syncing Garmin scale measurements into Stryd. A fixed Stryd weight keeps Critical Power comparisons on a consistent scale.

---

## 2. Repository Structure & Governance Split
This repository is **public**. Zero credentials, OAuth session files, personal health dumps, or local databases may ever be committed.

```
training-hub-mcp/
├── .github/
│   ├── copilot-instructions.md   # Global behavioral guardrails, anti-looping, security & hygiene rules
│   └── workflows/
│       └── ci.yml                # Runs all repository hooks and scans Git history
├── AGENTS.md                     # Domain logic, Python 3.13+ conventions, MCP schemas, validation gates
├── docs/
│   └── development/
│       └── plans/
│           └── 001-initial-architecture-and-deployment.md
├── src/
│   └── training_hub_mcp/
│       ├── __init__.py
│       ├── server.py             # FastMCP entrypoint (Streamable HTTP with hosted OAuth)
│       ├── config.py             # Typed settings and production Docker secret file paths
│       ├── state.py              # SQLite state store (/var/lib/training-hub-mcp/state.db)
│       ├── adapters/
│       │   ├── garmin.py         # garminconnect 0.3.22 token store in the service state directory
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
│   ├── stack.yaml                # Single-node Swarm service with native Docker secrets
│   └── bootstrap-droplet.sh      # Idempotent Ubuntu setup script (validated by shellcheck)
├── .env.template                 # 1Password `op://` secret references ONLY
├── .gitignore                    # Hardened rules blocking .env*, .garth/, *.db, data/, exports/
├── .pre-commit-config.yaml       # Python, shell, YAML, workflow and secret checks
└── pyproject.toml                # uv/hatchling build, strict mypy/pyright, ruff, pytest config
```

---

## 3. Quality, Typechecking & Security Standards
During the foundation review, commit directly to `main` and verify both hosted Python jobs on the exact pushed SHA. The maintainer performs this check under the current branch settings. The owner will decide when to switch to the PR workflow.

### Python (3.13+)
* **Dependency Management:** `uv` with pinned `uv.lock`.
* **Typing:** Strict static typing enforced via `mypy --strict` and `pyright` (strict mode). No `Any` escape hatches without explicit justification; all external API responses validated into `pydantic` v2 models at the adapter boundary.
* **Linting & Formatting:** `ruff check` (all standard rules + `S` bandit security rules, `I` isort, `UP` pyupgrade, `ANN` annotations, `ASYNC`, `PGH`, `RUF`) and `ruff format --check`.
* **Testing:** `pytest` with `pytest-asyncio` and `respx`/`pytest-mock`; 100% synthetic fixtures.

### Shell & YAML Validation
* **Shell scripts:** Use a Bash shebang followed by `set -euo pipefail`, quote expansions, and pass `shellcheck --severity=style` and `shfmt -d`. Use a `.sh` extension or an executable file with a shell shebang.
* **Configuration:** Check YAML with `yamllint --strict -d relaxed` and workflows with `actionlint`. In Phase 5, check the Caddyfile with `caddy fmt --diff` and `caddy validate --adapter caddyfile --config deploy/Caddyfile`.

### Security & Secret Hygiene (Public Repo Guardrails)
* **Production secret delivery.** The operator selects explicit 1Password references on the Mac and streams required values over verified SSH into versioned Docker Swarm secrets. An explicitly authorized GitHub Actions deployment may use scoped read access. The Droplet receives no 1Password credentials. Automation has no vault-write permission. The application reads the provider-session key-encryption key, OAuth client secret, signing key and OAuth storage key from service-specific files under `/run/secrets`. Use separate keys for these purposes. Docker and the application can start without contacting 1Password.
* **Endpoint Auth & Transport:** FastMCP serves Streamable HTTP at `127.0.0.1:8000/mcp` behind Caddy HTTPS. Use OAuth for the hosted clients. For a local static-bearer test profile, compare the supplied token with `hmac.compare_digest`. The loopback-only test profile uses `tests/local-bearer.env.template`. In Phase 2, reject static-token mode at startup if a public URL/host is configured or the bind address is not loopback. The tunnel and production profiles always require OAuth.
* **Provider session storage (production design).** Keep the renewable Garmin or Cronometer session for the authenticated owner on a persistent volume as an application-encrypted envelope. Use a maintained cryptographic library and authenticated encryption with a fresh random data key per save. Wrap that key with the versioned master key from the Docker secret. Bind the owner, provider and envelope version to the authenticated record. Store the ciphertext, wrapped key, key ID and required nonces/tags together and atomically replace the record after successful login or token refresh. Serialize writes and verify integrity before using a session.
* Keep passwords and MFA in the provider sign-in flow outside chat. A missing or provider-rejected session prompts the owner to reconnect. Report unreadable envelopes or missing keys as storage failures and preserve the record for recovery. Keep plaintext tokens in process memory or a private tmpfs if the SDK needs files. Account for swap and core dumps. SQLite application state and encrypted MCP OAuth state have separate storage requirements.
* Rotate the wrapping key with a new immutable Docker secret, rewrap the data keys, verify reads, then retire the old secret. Keep recovery copies of the required key versions off the Droplet under operator control for the lifetime of corresponding backups. Verify restore using synthetic envelopes before migrating live data. Docker-manager or host-root access can expose running secrets. Enable Swarm autolock on the production Droplet. The operator saves Docker’s separate Swarm unlock key in their private 1Password vault and enters it over SSH after a Docker daemon restart or host reboot. Replacing only the application container requires no unlock. [Docker secrets](https://docs.docker.com/engine/swarm/secrets/) · [Swarm autolock](https://docs.docker.com/engine/swarm/swarm_manager_locking/)
* **Leak Prevention:** `gitleaks` configured in `.pre-commit-config.yaml` and GitHub Actions CI.

---

## 4. Phased Delivery Milestones

### Phase 1: Governance, Tooling & CI Foundation (PR #1)
* Harden `.gitignore` and create `.env.template`.
* Author `.github/copilot-instructions.md` and `AGENTS.md`.
* Configure Ruff lint/format, strict mypy and Pyright, pytest, ShellCheck, shfmt, yamllint, actionlint and Gitleaks. Run the same hooks locally and in CI.
* Verify all CI checks pass on an empty/skeleton package before writing adapters.

### Provider feasibility and timing

Before adapter work, verify account eligibility for custom apps in Gemini and ChatGPT and schedule the following experiments. Gemini custom apps require History on. The owner accepts that setting for real training data in Gemini. Use synthetic data for client acceptance. [Gemini custom app requirements](https://support.google.com/gemini/answer/17209137)

Use synthetic test workouts where possible. Keep live credentials, IDs and health records outside the repository. Record only observed behavior, field names and pass/fail results.

* **Phase 2 client acceptance:** Expose the loopback test service through a temporary HTTPS tunnel with a stable hostname for the test. Configure that origin as FastMCP’s public URL, allowed host and Google OAuth callback base. Serve discovery, OAuth callbacks and `/mcp` through the tunnel, using synthetic provider data. Close the tunnel and retire its callback after the client check.
* **Phase 2 Garmin acceptance:** First test live login and saved-session reuse in local Docker. Before creating a disposable Ubuntu droplet, build the AMD64 variant from the same Dockerfile and lockfile and smoke-test it. After owner approval of spend and duration, transfer that tested image over SSH. Run the 1Password-backed login once on the droplet, then use fresh containers for the immediate, post-reboot and daily reads. Keep the session on the droplet. Restrict inbound access to operator SSH and clean up the test host, sessions and associated cloud resources at the end of the agreed window. Track multi-day access and observed refresh separately. [Operator procedure](../../../README.md#disposable-digitalocean-session-test)
* **Before enabling Stryd handoffs**, use an authenticated MCP Inspector session to capture the complete, paginated `tools/list` response and input schemas on the official Stryd MCP connection at `https://mcp.endurance.stryd.com/mcp`. Gemini reports observing `endurance_create_workout`, `endurance_update_workout`, `endurance_reschedule_workout`, `endurance_delete_workout` and `endurance_pair_activity`. The public help page still describes a read-only beta. Record the check date, tool names, argument constraints and granted capabilities, omitting account-specific values. Discovery establishes advertised capabilities. Verify permission to create with a synthetic workout. If discovery or permission fails, leave the Garmin original scheduled and surface the blocked handoff to the coach. The athlete has requested coach-driven creation through Stryd MCP. [Stryd MCP documentation](https://help.stryd.com/en/articles/17993725-stryd-mcp-explore-your-stryd-data-with-ai-si)
* **Enforce workout-only writes on each coaching connection.** Allow only `endurance_create_workout`, `endurance_update_workout`, `endurance_reschedule_workout` and `endurance_delete_workout` for the owner's standalone workouts. Omit the coached-athlete override. Review input schemas for indirect changes. Exclude all other writes, including gear creation, activity edits and pairing or unpairing completed activities. Verify the granted OAuth scopes or enforced per-tool restrictions before enabling handoffs and after catalog or grant changes. Keep handoffs disabled whenever a write outside the allowlist remains callable or the restriction cannot be verified. An instruction to the coach or a confirmation prompt alone cannot enforce this boundary.
* With create access confirmed, have the coach create one synthetic standalone Garmin-derived workout through Stryd MCP and read it back with the athlete’s existing plan in place. Record any actual account-level conflict before considering a plan change. Verify the date, steps, repeats, power targets and identifiers. Observe the Garmin mirror, sync latency, edits, activity linkage and watch prompts. Test how to find the workout after a lost response. Confirm the owner’s Stryd weight-sync settings independently. [Stryd workout sync guide](https://help.stryd.com/en/articles/8538812-getting-started-stryd-zones-update-workout-import-for-garmin-watches)
* **Before Phase 4**, test the GWT export adapter with account 2FA enabled. Verify whether it can complete the challenge, or resume an operator-authorized session if Cronometer permits session import. Test expiry and renewal before relying on either route. If access is password-only, retain 2FA and evaluate Cronometer’s own CSV export or the fields available through Garmin with the owner. [Cronometer account and export settings](https://support.cronometer.com/hc/en-us/articles/360018760151-Account-Settings)

### Phase 2: Core MCP Server & Garmin Adapter (PR #2)

#### Local Docker deployment and MCP smoke test

* Deliver one documented command that builds the service from the pinned Python runtime and `uv.lock`, starts it with Docker Compose, waits for readiness with a timeout, and runs the smoke test. Use the packaged server entrypoint, synthetic Garmin responses and a disposable state volume. Exclude secrets, provider sessions and personal data from the image and build context.
* Publish the container port only on the host's loopback interface so a developer can also connect MCP Inspector to `http://127.0.0.1:8000/mcp`. Exercise token validation with a local test issuer and ephemeral credentials. Keep the existing loopback-only restriction on static bearer mode. Run the automated test without a live provider account, Google OAuth registration or 1Password session.
* Use an MCP SDK client in a separate process over Streamable HTTP. Complete initialization, inspect `tools/list` for the four Phase 2 Garmin tools and their input schemas, then call `garmin_get_daily_readiness` and check its structured result against the synthetic fixture. Verify missing and invalid credentials return 401, invalid tool arguments are rejected, and a fresh client can reconnect and call a tool after a container restart.
* Run the same command locally and in Linux CI. A failed assertion or readiness timeout must fail the run. Tear down only that run's containers and disposable volume. Run the hosted OAuth chat acceptance check separately through the HTTPS tunnel.

#### Server and client acceptance

Hosted synthetic acceptance, 2026-12-07. ChatGPT and standalone Gemini both **passed** account linking, the initial readiness tool call, and a fresh readiness tool call after a server restart.

Garmin and container acceptance, 2026-12-07. Live login and a fresh-container readiness read **passed** on the Mac. The synthetic MCP checks **passed** on ARM64 and on emulated AMD64 before and after restart. A local image index contained both platforms. On the native AMD64 DigitalOcean test droplet, the 1Password-backed login **passed**. Fresh containers read Garmin using the saved session both immediately and after a verified host reboot. Daily checks are scheduled. Multi-day access, observed token refresh, and teardown are pending.

* Use stateless FastMCP Streamable HTTP and allow the public host behind Caddy. The athlete signs in to their existing Google account when linking Training Hub in regular Gemini chat or ChatGPT. FastMCP’s `GoogleProvider` issues client tokens after Google authorization. Register one Google Web application with the hub’s HTTPS `/auth/callback`. For the local hosted acceptance test, use FastMCP dynamic client registration with a server-wide list of exact chat callback URIs. Phase 5 replaces this test setup with per-client registration before production deployment. Authorize only the configured Google subject and OAuth client audience. Keep proxy signing keys in 1Password and persist protected OAuth state across restarts. Publish MCP protected-resource metadata, support authorization code with PKCE and the clients' redirect/registration requirements, and validate issuer, audience, expiry, scopes and the authorized athlete identity. Restrict future calendar writes to a separate write scope. Verify token rejection, the bearer challenge and reconnection after restart. [FastMCP Google integration](https://gofastmcp.com/docs/integrations/google) · [Gemini custom apps](https://support.google.com/gemini/answer/17209137) · [ChatGPT custom MCP authentication](https://developers.openai.com/api/docs/guides/custom-mcp-server)
* Pin `garminconnect==0.3.22` and define a typed `GARMIN_TOKENSTORE` directory defaulting to `/var/lib/training-hub-mcp/garmin/`. The service uses `Garmin().login(tokenstore=...)` with saved tokens. Missing, expired or rejected credentials return `reauth_required`. Respect rate limits and back off on transient failures. Never retry a password login from an MCP request.
* Provide an operator-only `training-hub-mcp garmin-login` command. Run as the service user with the runtime stopped during credential replacement. For Docker, resolve the Garmin Login on the operator machine with 1Password and mount its two fields only in the one-shot login container. For the droplet, target its Docker engine over verified SSH. Prompt for Garmin MFA with echo disabled when challenged. Keep the manual interactive login available. Keep secrets out of shell commands, process arguments, diagnostic output and the service environment. Construct `Garmin(..., return_on_mfa=True)`, call `login`, and call `resume_login(state, code)` if challenged. Keep challenge state in memory. After success use `client.dump(tokenstore)` and verify a fresh credential-free client can reload `garmin_tokens.json`. On failure preserve any usable session.
* Run one server worker. Dispatch synchronous provider I/O to bounded worker threads, serialize access to each provider session and apply timeouts and rate-limit backoff. Limit the Garmin adapter to named provider methods for the exposed tools. Forbid profile and weight writes, including indirect writes from body-composition readings. A strength exercise's load is a separate field.
* Return typed, selected fields and fixed error codes. Set Pydantic's `hide_input_in_errors=True` and keep validation details and raw exceptions out of client errors. Suppress provider log records containing request or account data, including warnings. Exercise both client and log output with a synthetic privacy marker.
* Implement initial tools:
  * `garmin_get_daily_readiness(date_ymd)` (sleep, HRV, resting HR, Body Battery, active calories)
  * `garmin_list_activities(start_date, end_date, sport_type)`
  * `garmin_get_activity_details(activity_id)`
  * `garmin_get_body_composition(start_date, end_date)`
* **Acceptance:** Use ChatGPT to link the account, initialize, discover tools and invoke a read-only tool over HTTPS. Confirm that the standalone Gemini app can run the same flow before primary-client rollout. Unauthenticated requests return 401 and unexpected hosts are rejected. Verify that a public host or tunnel URL plus local static-token mode fails settings validation before listening, even if the socket binds to loopback. Offline tests cover all four tools, successful session reuse, MFA, expiration, 429 backoff, concurrent reads, absence of weight/profile writes, and absence of the marker from errors and logs.

### Phase 3: Garmin Calendar CRUD & Rolling Stryd Handoff State (PR #3)

Calendar acceptance, 2026-12-07. The local Docker MCP test passed with a synthetic write-scoped client and independently targeted two occurrences of one running workout. An operator-run live check from local Docker also passed: Garmin created one disposable template, scheduled it twice, moved one occurrence, and returned the original calendar after both test entries were unscheduled. Reading the library confirmed the template survived. Hosted calendar writes require an operator-enabled profile and a connector grant for `training:calendar:write`. The local hosted-flow tests cover read-only consent, write consent and token refresh with a simulated Google account. In the interactive discovery check, Gemini listed the calendar read tool and all four calendar write tools (create and schedule, schedule an existing template, reschedule, and unschedule). In a live test through the Mac-hosted connector, Gemini scheduled the existing five-minute test workout and then unscheduled that occurrence. Each operation used “Allow once.” Independent Garmin reads confirmed the occurrence ID after scheduling, the original calendar for that date after cleanup, and the retained workout template. After refreshing its tools, the original ChatGPT registration exposed the calendar read tool. Reconnecting that registration offered read-only consent. A fresh ChatGPT registration for the same endpoint requested both OAuth scopes and offered calendar write consent. After consent, a fresh chat with that plugin attached listed the calendar read tool and all four write tools. In the same chat, ChatGPT scheduled the existing five-minute test workout without a separate confirmation prompt. Unscheduling displayed the occurrence ID in the approval details and completed with “Allow once.” Independent Garmin reads matched the ID after scheduling, confirmed the day’s calendar matched its baseline after cleanup, and verified that the template remained in the library. These live checks covered scheduling and unscheduling. Stryd handoffs remain pending.

Live Garmin edit acceptance, 2026-12-08. A local Docker run used the saved Garmin session to schedule one disposable timed run on two dates. Editing its saved template changed both occurrences. Previewing a single-date edit identified the other date. Applying the edit created a distinct workout and schedule for the selected date and preserved the other occurrence and its duration. Retrying the same request returned the same IDs. Cleanup restored the calendar to its baseline and verified removal of both disposable library workouts.

Stryd feasibility, 2026-12-08. Gemini listed 17 actions for the official Stryd Endurance connector, including `endurance_create_workout`, `endurance_update_workout`, `endurance_reschedule_workout` and `endurance_delete_workout`. The server advertised separate workout-write and activity-write OAuth scopes and required authentication for MCP initialization (HTTP 401). Gemini offered **Connect**. A fresh check of ChatGPT settings confirmed a primary Stryd account connected via OAuth on December 8. The selected **Allow low-risk tools** setting controls approval prompts. The inspected screens showed neither granted OAuth scopes nor individual tool-deny controls. Its catalog grouped 10 reads and seven writes. Three writes fall outside the workout allowlist, namely `endurance_create_shoe`, `endurance_update_activity` and `endurance_pair_activity`. A workout-only grant or enforced tool restrictions have yet to be verified for either client. Handoffs remain disabled. The Garmin mirror and retry checks remain pending. [Stryd protected-resource metadata](https://mcp.endurance.stryd.com/.well-known/oauth-protected-resource/mcp)

* Implement Garmin workout creation, scheduling, listing, and deletion tools:
  * `garmin_get_calendar(start_date, end_date)`
  * `garmin_create_and_schedule_workout(date_ymd, workout_spec)`
  * `garmin_delete_scheduled_workout(schedule_id)`
  * Edit the existing workout with `update_workout` and move its existing schedule with `reschedule_workout`. Unscheduling removes only the schedule entry and retains the template. Check whether a template is shared before editing it.
* Route all Garmin calendar mutations through a common occurrence lookup covering original IDs, mirror IDs and shared templates. In a short SQLite transaction, check state/version and reserve the mutation before provider I/O. Reject edits, moves and deletes affecting a `promoting` or `promoted_to_stryd` occurrence through general CRUD. Use the handoff reconciliation path for those changes. Finalize by version after the provider responds, and reconcile uncertain outcomes before accepting another mutation.
* Give each planned occurrence a local ID. Persist the original workout ID, schedule ID, current date, mirror IDs and activity link. A template can be scheduled more than once. Keep occurrence identity in SQLite and its backups. Offer candidates from today through today + 13 days in the athlete's configured IANA time zone.
  * Implemented read-only discovery with `garmin_list_due_runs()` for journal-tracked runs. The original scheduling request UUID identifies the occurrence across edits and moves. The listing requires a unique matching Garmin schedule ID, workout ID and date, running sport, and pending journal state. The athlete’s IANA zone determines the inclusive 14-day window.
* **Prepare in Training Hub MCP.** Validate the Garmin workout and eligibility. In one SQLite transaction, move `pending_garmin` to `promoting` and save the exact create payload and a unique opaque `request_id` for this creation attempt. Return these to the coach. Repeated preparation for the same in-flight handoff returns the saved payload and ID, including after a restart.
* **Create through Stryd MCP.** The AI Coach calls `endurance_create_workout` on its separate Stryd connection. Pass the stored `request_id` and a required, single-sentence `goal` free of identifying or health data, such as “Schedule the selected calendar workout.” Reject unsupported conversions before sending. After a timeout, reconcile the existing workout and reuse the same ID and payload for a retry within the verified idempotency window. If access is denied or the outcome remains ambiguous, keep the original scheduled.
* **Confirm in Training Hub MCP.** The coach reads back the standalone workout, verifies date, steps and power targets, and reports its Stryd ID against the local occurrence. Confirmation can wake the server-side reconciler immediately. A periodic task in the single service worker also resumes outstanding handoffs on startup and polls Garmin independently of the coach. Only this reconciliation path may unschedule the original during promotion. Re-read the calendar before marking the occurrence `promoted_to_stryd`. Exclude linked mirrors from future candidates. Before an update, reschedule or delete, verify the Stryd ID belongs to this occurrence and `from_plan` is false. Preserve plan-owned workouts and surface conflicts for reconciliation. Cancelling a Stryd plan is a separate athlete decision.
* **Match mirrors and recover interrupted sessions.** In the live sync experiment, test whether an opaque occurrence token carried in a Stryd title or description survives the round trip. Persist it before creation. Require a distinct Stryd-origin Garmin schedule with a unique exact token match (or a provider cross-ID verified in the experiment) and compatible date and workout structure. A title, date or coach assertion alone cannot authorize unscheduling. For zero or multiple matches, preserve the original and expose a stale-handoff status after a configured sync deadline. Recheck identity and state before the remote call, then verify the calendar. After a timeout, check whether the original was already unscheduled before retrying. If no reliable identity survives, keep automatic unscheduling disabled.
* Provide Training Hub MCP tools to list due items, prepare an occurrence, record the Stryd outcome and reconcile against Garmin. Re-read remote state after timeouts or crashes before retrying. Use compare-and-set transitions, handle edits on either calendar, and track `cancelled`, `missed` and `completed`. Determine completion from verified activity linkage or explicit owner confirmation.
* Use versioned SQLite migrations, transactions, WAL and a bounded busy timeout. **Acceptance:** Simulate a lost response after Stryd creates the workout, restart Training Hub and verify that a retry uses the original `request_id` and produces one workout. End the coach session immediately after creation, delay the mirror, and verify that the periodic reconciler completes exactly once. Test missing and ambiguous mirrors, stale handoffs and racing general calendar edits or deletes. Cover duplicate scans, unavailable writes, plan-owned workouts, cancellations and local-date/DST boundaries. Verify the idempotency behavior and single watch prompt with a synthetic standalone workout before enabling automatic unscheduling.

### Phase 4: Cronometer Adapter & Nutrition Tools (PR #4)
* Implement `CronometerAdapter` handling GWT-RPC login/nonce session management and daily nutrition / servings CSV parsing into typed Pydantic models.
* Use the production provider-session envelope for Cronometer. An operator completes sign-in or permitted session import. The running service uses only that session. Persist each renewed session through the same encrypted store as Garmin. Request operator reauthentication on a challenge or session expiry. Map unexpected GWT/CSV format changes to `provider_unavailable`. Preserve missing values distinctly from zero.
* Implement tools:
  * `cronometer_get_daily_nutrition(start_date, end_date)` (kcal, protein_g, carbs_g, fat_g, fiber_g)
  * `cronometer_get_biometrics(start_date, end_date)`
* **Acceptance:** Synthetic CSV contracts cover units, missing fields and changed headers. Expired sessions, two-factor challenges and protocol drift produce safe typed failures. Verify field coverage in the feasibility experiment before relying on this data for coaching.

### Phase 5: DigitalOcean Deployment & Smoke Verification (PR #5)
* Write an idempotent Ubuntu bootstrap, Caddyfile and stack definition. Use a single-node Docker Swarm on the Droplet with one pinned, non-root service replica and a persistent state volume. Docker supervises the service.
* Provide one deployment command for initial setup and subsequent updates. Use `doctl` to create the configured Ubuntu droplet with the deployment SSH public key, or reuse the existing droplet. Wait for SSH, run the bootstrap script, install the selected release, provision the required versioned Docker secrets from the operator machine, and start the services. Reruns must preserve provider sessions and SQLite state.
* Set `MCP_PUBLIC_URL` from the deployment’s HTTPS domain. Use this origin for OAuth discovery and register its `/auth/callback` with the Google Web application. The deployment command takes no Gemini connector ID or chat callback list.
* Before deploying, implement per-client redirect registration in the hosted authorization server. At registration, validate the HTTPS callbacks supplied by the client and persist their exact values under the issued client ID. At authorization, require an exact match for that client before redirecting or adding the issuer to the response. Preserve PKCE, owner consent for each new client, and owner-only tool access.
* Verify that a second client can register and link while the first stays connected, without an environment edit, service restart or redeployment. Verify that one client cannot use a callback registered only to the other and that both registrations survive a restart.
* Inject the DigitalOcean API token from 1Password on the machine running the deployment. Keep it on the deployment machine.
* Automate DNS setup when the deployment has access to the authoritative DNS provider. Identify any required DNS or account authorization up front. During initial Garmin sign-in, prompt for MFA only if the provider requires it.
* Finish by verifying the public HTTPS endpoint rejects unauthenticated requests and an authenticated MCP client can initialize and list tools.
* Run deployment from the operator machine with `op`, `doctl` and SSH. Check the domain, DNS permissions, DigitalOcean token, public key, required operator-supplied secrets and Google Web application configuration up front. Account setup, granting vault/DNS access and answering provider MFA challenges may require the owner. Confirm backup costs and the IP/DNS strategy before provisioning.
* Identify the droplet by project and deployment tag, verify the ID on reuse and stop on ambiguous matches. Verify the SSH host fingerprint over a trusted channel. Restrict SSH to operator access, expose HTTP(S) for Caddy, and wait for DNS to resolve to the intended address before certificate issuance.
* Build and test the Linux ARM64 and AMD64 variants from the same Dockerfile and lockfile. For production, publish one release image index, pin its digest, and verify the native AMD64 variant before rollout. Bootstrap installs Docker Engine and Caddy on Ubuntu. Deploy the chosen image as a Swarm service with explicit secret grants. Run the application as non-root with dropped capabilities and no new privileges. On this Linux host use host networking and retain the enforced `127.0.0.1:8000` application bind. Caddy terminates public HTTPS and proxies to that socket. Keep access logs disabled unless redaction is tested.
* Mount persistent storage for encrypted provider envelopes, encrypted OAuth state and SQLite. Verify refreshed credentials survive container replacement and host reboot, using the reboot drill below. With synthetic sessions, check for plaintext in the volume and logs; reject tampered or cross-provider envelopes and verify recovery with the correct key after rotation.
* Before migration, stop the service and take an encrypted, access-controlled off-droplet backup of the SQLite state and sessions. Retain the previous release. Restore the matching backup if rollback crosses an incompatible migration. Rehearse restoring to an empty state directory before production use.
* **Acceptance:** Rerun deployment on the same droplet, exercise rollback and restore, and check service UID, state and token permissions, absence of 1Password credentials from host bootstrap files and the service configuration (boolean checks only), and external inaccessibility of port 8000. After a restart, verify account linking and an authenticated read from the standalone Gemini app, then verify ChatGPT as the backup.

#### Production outage alert and reboot drill

Configure an external HTTPS monitor to request `/.well-known/oauth-authorization-server` through the public Training Hub domain. Expect HTTP 200 from the MCP application. This check needs no credentials or Garmin access and detects a locked manager even when Ubuntu and Caddy are reachable. Send the operator an SMS after five continuous minutes of failure and a recovery notification when the endpoint responds successfully again. Choose an SMS-capable provider and verify the recipient during deployment.

1. Confirm the monitor is healthy and Gemini can complete an authenticated Garmin read. Reboot the production Droplet during the deployment acceptance window.
2. Allow the five-minute alert window to elapse. Confirm the outage text arrives. SSH into the Droplet and run `sudo docker service ls` to confirm the manager reports a locked swarm.
3. Run `sudo docker swarm unlock` and enter the unlock key from 1Password at its interactive prompt. Keep the key off the Droplet’s disk and out of commands and logs.
4. Confirm the recovery notification arrives and repeat the Garmin read from Gemini using the existing connection. Record alert delivery, recovery and tool-call success without recording credentials or Garmin data.
