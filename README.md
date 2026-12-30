# Training Hub MCP

For production setup and recovery, see the [DigitalOcean operator runbook](deploy/README.md).
Check operator access without deploying using [`scripts/deploy-production.sh --check-ssh`](deploy/README.md#ssh-access).
For a [routine update](deploy/README.md#routine-image-update), run
`scripts/publish-release.sh` then `scripts/deploy-production.sh` on the approved commit.
Deployment reads `.env.production.template` directly in any worktree. Use `--provision` only for deliberate full-stack changes.

Training Hub provides Garmin readings to a coach in regular Gemini chat or ChatGPT through a Streamable HTTP MCP connection. The read-only tools expose scheduled workouts, daily readiness, activity search, activity details with strength sets, and scale measurements. The coach's Stryd MCP connection is separate. The [architecture plan](docs/development/plans/001-initial-architecture-and-deployment.md) covers subsequent phases.

## Local Docker acceptance

With Docker Compose, curl and uv installed, run from the checkout:

```sh
bash scripts/smoke.sh
```

The script builds the locked service, binds to `127.0.0.1:8000`, generates an ephemeral test issuer and exercises all five read tools with a separate MCP client. It checks invalid credentials, issuer, audience, expiry, scope, Host, invalid arguments and log redaction, then restarts the container and repeats. It removes the test project and its state at exit. Set `MCP_SMOKE_PORT` if port 8000 is occupied. The Docker test also issues a short-lived token with `training:calendar:write`. It creates a five-minute synthetic run, schedules the template twice, previews and applies a single-date copy, moves one occurrence, unschedules both and verifies the template can be scheduled again. The local bearer profile and default hosted configuration expose the five read tools. For interactive MCP Inspector testing on loopback, start the read tools with a private bearer from 1Password:

```sh
MCP_AUTH_MODE=local GARMIN_SOURCE=synthetic \
  op run --env-file=tests/local-bearer.env.template -- uv run --locked training-hub-mcp serve
```

Connect Inspector to `http://127.0.0.1:8000/mcp` using Streamable HTTP and the corresponding bearer in its Authorization header.

Use `garmin_get_calendar(start_date, end_date)` to read scheduled workouts for an inclusive date range. It returns the scheduled dates, names, sports and available workout and schedule IDs.

With the occurrence journal enabled, set `MCP_ATHLETE_TIMEZONE` to your IANA time zone (for example, `America/New_York`) in the Mac launch environment and restart the server. This exposes the read-only `garmin_list_due_runs()` tool. It lists runs scheduled through Training Hub from today through the thirteenth day after today, using the athlete's calendar dates. Each result includes a stable occurrence ID and its current Garmin schedule. Listing runs leaves both calendars untouched.

With the occurrence journal enabled, `list_workout_handoffs()` lets a fresh chat recover outstanding requests, their original Garmin schedule IDs and the last mirror observation. An empty list means the journal has no pending handoffs. In the synthetic Docker profile, the worker checks Garmin on startup, after a report, and periodically. It removes the original only after matching and reserving one standalone mirror. The coach can call `reconcile_workout_handoff` to recheck immediately or `resolve_workout_handoff` to record an athlete-confirmed completion, missed workout, or cancellation. Resolving an outcome changes the journal only. The hosted tool reads the journal without contacting either provider.

## Link the coach using Google sign-in

The athlete links Training Hub from the chat client's connected-app settings. The browser opens Google sign-in and returns to the chat client after consent. FastMCP checks the athlete's Google account on tool access. The Google scope is `openid`. Garmin's saved session stays on the server. [Google sign-in with FastMCP](https://gofastmcp.com/docs/integrations/google) · [Add a custom app in Gemini](https://support.google.com/gemini/answer/17209137)

1. Set up a stable HTTPS origin for the test tunnel. Forward the entire origin, including OAuth metadata and callbacks, to `127.0.0.1:8000`. Preserve the external Host header and disable request/header logging at the proxy.
2. Register a **Web application** in Google Auth Platform. Add the exact `https://<public-host>/auth/callback` to its authorized redirects. If the consent configuration is in testing, add the owner's Google account as a test user.
3. Populate the vault items referenced in `.env.template`. The owner subject is the stable `sub` from the owner's Google identity. Use an identity token obtained in a trusted Google sign-in for that account to read this claim locally. Keep tokens and claims out of chat, tickets and online decoders. Store a random signing secret of at least 32 characters and a separate Fernet key (32 random bytes encoded as URL-safe base64) in the vault.
4. On macOS, the launcher reads [.env.hosted.template](.env.hosted.template) directly. Supply the tunnel origin via a vault reference in the template or export it in the launching terminal. Nonempty exports take precedence. If migrating from a private settings file, supply the settings you want to retain this way before restarting. The default is synthetic Garmin with calendar writes disabled.

   ```sh
   export MCP_PUBLIC_URL='https://your-tunnel.example'
   ```

5. With the tunnel running, start the synthetic Training Hub server from the repository root:

   ```sh
   ./scripts/serve-hosted.sh
   ```

   The server is now reachable at `https://<public-host>/mcp`. In ChatGPT, choose **Dynamic Client Registration** and keep the discovered `openid` scope.

6. In Gemini’s Connected Apps settings, add a custom app with the same MCP URL. Leave **Client ID** and **Client secret** empty and choose **Next**. Each client registers its own HTTPS callbacks during setup. Subsequent starts reuse the encrypted client registrations at `~/Library/Application Support/training-hub-mcp/phase2/oauth`.

For acceptance, test ChatGPT first, then the standalone Gemini web app. In each linked client, list the five Garmin tools and request readiness for **2000-01-02**. Expected synthetic values include 27,000 seconds of sleep and 125 active kcal. Restart the service with the same state and keys and repeat the call. Record pass/fail only. Close the test tunnel and remove its Google callback when retiring the endpoint.

To switch the linked clients to live data on the Mac, first complete the local Garmin login below. Export `GARMIN_SOURCE=live` and restart `./scripts/serve-hosted.sh` with the same public URL and OAuth state. The launcher uses the Garmin session in `~/Library/Application Support/training-hub-mcp/garmin` by default. Set `GARMIN_SOURCE=synthetic` and restart to switch back.

### Cronometer daily nutrition and biometrics

Training Hub can read two CSV files exported by the owner. In Cronometer on the web, open **More → Account → Account Data → Export Data**. Choose the same date range for **Daily Nutrition** and **Biometrics**. Use an English-language export and keep the files as `dailysummary.csv` and `biometrics.csv` in a private directory outside the checkout. The tools reflect the most recently supplied files. To refresh them, replace the files after each export. [Cronometer export settings](https://support.cronometer.com/hc/en-us/articles/360018760151-Account-Settings)

Set `CRONOMETER_EXPORT_DIR` to the absolute directory in the server environment. For local Docker, mount the directory read-only and set the variable to its path inside the container. The synthetic Docker smoke profile already includes two example exports. For the Mac hosted launcher, exporting this variable and restarting grants existing authorized readers access to the exported data. Leave both Cronometer directory settings unset to keep the tools off that endpoint.

- `cronometer_get_daily_nutrition(start_date, end_date)` returns daily energy in kcal and protein, total carbohydrates, fat and fiber in grams. It uses the daily total when diary groups are included. Servings-only exports can lack nutrient columns.
- `cronometer_get_biometrics(start_date, end_date)` returns individual entries with their recorded units and optional local time. Both tools use inclusive dates. A missing amount is `null`. A date with no exported records returns an empty list when queried alone.

A missing file, unexpected header or invalid row yields `provider_unavailable`. Account sign-in, 2FA, and file export take place in Cronometer. Both tools have been checked against owner-supplied exports.

### Live Cronometer reads and measurement search

Select an absolute private directory with `CRONOMETER_LIVE_DIR`, unset `CRONOMETER_EXPORT_DIR`, and set `MCP_ATHLETE_TIMEZONE` to the athlete’s IANA time zone. On the Mac, the login and hosted launchers derive a Cronometer-specific wrapping key from the existing 1Password-managed MCP storage key. Restarting the server uses the same key. Changing that storage key requires a fresh Cronometer login or restoring the previous key. A dedicated base64-encoded random 32-byte `CRONOMETER_SESSION_KEY` can override the Mac default. On Swarm, set `CRONOMETER_KEY_FILE` to the dedicated native Docker secret. Use the same key source and private directory for login and serving.

Run `scripts/cronometer-login.sh "op://VAULT/LOGIN-ITEM"` in the operator environment. It reads the selected username and password locally and sends them to the one-shot login process through stdin. For containers the packaged `cronometer-login` command accepts the same JSON pair on stdin. The service reads the encrypted session on each query. Stop the service during credential replacement and repeat the operator login on `reauth_required`. If an envelope or its key is damaged, preserve the file while restoring the matching key. On the Mac, configure the hosted launcher with those settings and restart it to enable both tools for authorized readers.

For a bounded historical search, ask the coach, “During the past year, when was my weight last above 184 lb?” The biometric tool accepts `metric="Weight"`, `unit="lbs"`, `above=184`, and `latest_only=true` along with an inclusive date range. Comparisons are strictly greater than the threshold and use the recorded unit. The response is the latest match within the requested range, or an empty list. One request can cover up to 366 days.

Each live dataset refreshes on demand. A query needing recent data refreshes the recent seven-day window once per athlete-local day. Missing historical coverage is fetched in a date-range export. Both tools accept `force_refresh=true` to reread the requested range after a diary change. SQLite records coverage for empty days and atomically replaces the covered measurements, including deletions. A failed refresh returns an error and preserves the last successful data. Health measurements in the private SQLite volume and its backups are queryable in plaintext. Session cookies are stored in a separate authenticated encrypted file.

### Give a hosted connector calendar write access

On the Mac, export `MCP_CALENDAR_WRITES=true` and restart `./scripts/serve-hosted.sh`. Existing read-only registrations and tokens keep their permissions. The switch makes write access available for new authorizations. Google still receives only the `openid` scope.

1. Add a fresh Training Hub connector registration for the same MCP URL. In a client with a scope field, request `openid training:calendar:write`. A new registration that omits scopes receives both by default when the switch is on. A client that explicitly requests only `openid` gets read access.
2. On the Training Hub consent page, select **Allow calendar changes**, **Continue with read-only access**, or **Deny**. Complete Google sign-in. Choosing read-only starts a fresh read-only consent request for the same connector.
3. Ask the connector to list its available Garmin tools. A write grant adds `garmin_edit_workout_template`, `garmin_create_workout_template`, `garmin_create_and_schedule_workout`, `garmin_schedule_workout`, `garmin_reschedule_workout`, `garmin_delete_scheduled_workout` `garmin_edit_scheduled_workout`, and `garmin_delete_workout_template`. Listing tools leaves the calendar untouched.

For an edit such as “make Tuesday’s run 40 minutes,” the coach previews the change and offers a separate copy for Tuesday. The preview lists other dates recorded in Training Hub for the same saved workout. Garmin can also have dates scheduled outside Training Hub. After the athlete agrees, the coach submits the same schedule ID, original date, workout name, duration, and request ID with `apply_to=confirmed_date_copy`. Training Hub verifies the edited copy on the calendar before removing the original occurrence. Use the returned schedule ID for further changes to that date. For an explicit request to change the saved workout on every date, `apply_to=saved_template` edits it in place.

Editing currently covers Training Hub–tracked runs with one timed step. It preserves the step’s targets and the rest of the workout definition. If a copy or scheduling request times out before Garmin returns an ID, Training Hub keeps the original occurrence and blocks duplicate edits. Check the Garmin library and calendar to reconcile that request.

For live Garmin, the launcher keeps the SQLite occurrence journal at `~/Library/Application Support/training-hub-mcp/phase2/calendar.sqlite`. Set `MCP_CALENDAR_STATE` to override the path. Synthetic workouts and their journal last for one server process. To disable hosted writes across all grants, set `MCP_CALENDAR_WRITES=false` and restart. Enabling the switch again restores access for still-valid write grants.

## Garmin operator login

Routine reads reuse the saved Garmin session. For a first login or an expired session in **local Docker**, stop any live service sharing the session directory. Run this from your Mac terminal with the 1Password item reference for your Garmin Login. Replace the placeholders with your vault and item names.

```sh
./scripts/garmin-login-docker.sh "op://VAULT/GARMIN-LOGIN-ITEM"
```

The launcher sounds an alert before requesting 1Password access. It uses the Login item's standard `username` and `password` fields. Docker Compose mounts them as secrets for the one-shot login container. If Garmin challenges the login, enter the MFA code at the terminal. The verified session is saved under `~/Library/Application Support/training-hub-mcp/garmin`, or the host directory specified by `GARMIN_TOKENSTORE`. Keep the Garmin Login in an operator-only vault.

For a manual login outside Docker, stop the service and run the following as its operating-system user from a trusted terminal. Over SSH, allocate a TTY. The account identifier, password and optional MFA code are prompted with echo disabled.

```sh
uv run --locked training-hub-mcp garmin-login
```

The command verifies the new session with a fresh credential-free Garmin client before replacing the saved token file. The default directory is `/var/lib/training-hub-mcp/garmin`. Set `GARMIN_TOKENSTORE` to override it for both commands. Restart the service with `GARMIN_SOURCE=live` after verification. A tool response of `reauth_required` calls for another operator login. Rate-limit and transient errors impose a shared cooldown across tools.

### Disposable DigitalOcean session test

The laptop live read passed. The next experiment checks Garmin login from a native AMD64 cloud IP and reuse of that host's session over several days. It uses outbound HTTPS and operator SSH. Caddy, public MCP, and Google OAuth setup belong to the later production deployment.

1. On the Mac, build the AMD64 image and smoke-test **that tag** with synthetic data before creating a droplet. Use a free loopback port.

   ```sh
   image=training-hub-mcp:garmin-test-amd64
   archive_dir=$(mktemp -d)
   archive="$archive_dir/garmin-test-amd64.tar"
   docker buildx build --platform linux/amd64 --tag "$image" --output "type=docker,dest=$archive" .
   docker image load --input "$archive"
   DOCKER_DEFAULT_PLATFORM=linux/amd64 MCP_SMOKE_IMAGE="$image" MCP_SMOKE_PORT=18080 bash scripts/smoke.sh
   ```

2. Once the owner approves the region, size, cost and duration, run the provisioner with operator-authenticated `doctl`. Supply the registered key ID and the operator's public IPv4 address. Keep the printed run tag, firewall ID and droplet ID privately for cleanup. On interruption, look up resources by that tag before retrying.

   ```sh
   bash scripts/provision-garmin-test.sh "$REGION" "$SIZE" "$SSH_KEY_ID" "$OPERATOR_IPV4" "$archive"
   ```

3. Verify the new host's SSH fingerprint through the DigitalOcean console. Set `droplet` to its SSH destination (for example, `root@<droplet-ip>`). Wait for bootstrap to finish successfully. Stream the tested archive over SSH. The installer checks the SHA-256 recorded during provisioning, loads the image, verifies AMD64, and pins the local image ID for the timer. Use a fresh session directory on the droplet.

   ```sh
   ssh "$droplet" cloud-init status --wait
   ssh "$droplet" /usr/local/sbin/install-garmin-test-image <"$archive"
   ```

4. From your Mac, run the login launcher once for the remote Docker host. It checks the image ID, sounds the 1Password alert, and uses the operator's vault to supply the login container's secrets over SSH. Enter Garmin MFA if prompted. The container writes its verified session under `/var/lib/training-hub-mcp/garmin` **on the droplet**. Start the read immediately and check its status.

   ```sh
   ./scripts/garmin-login-docker.sh "op://VAULT/GARMIN-LOGIN-ITEM" "$droplet"
   ssh "$droplet" systemctl start training-hub-garmin-check.service
   ssh "$droplet" journalctl -u training-hub-garmin-check.service --no-pager -n 15
   ```

5. Reboot the test host, reconnect, and repeat the service start and log check. The systemd timer also runs a fresh container daily. Record the dates and pass/fail results privately through the agreed test window. A daily read demonstrates continued access. Mark token refresh as verified only if observed.
6. At the end of the approved window, retire the test session. Match the droplet and firewall IDs to the saved run tag, then remove the droplet, firewall and tag with `doctl compute droplet delete`, `doctl compute firewall delete`, and `doctl compute tag delete`. Verify removal. Charges continue while the droplet exists.

See [AGENTS.md](AGENTS.md) for the full local validation commands.

### Structured Garmin workouts

For strength training, start with [the coach's guide](docs/strength-workouts.md).
It includes [a full-body workout](tests/fixtures/strength_full_body.json),
[actual MCP output for synthetic sets](tests/fixtures/strength_activity_output.json)
and instructions for comparing an original prescription with a current template
and completed sets. In chat, ask for `garmin_get_workout_step_schema` and
`garmin_search_strength_exercises`.

Use `garmin_create_workout_template` to save a workout in the Garmin library.
Use `garmin_create_and_schedule_workout` with the same specification and a
`date_ymd` to save and schedule a new template. Both take a `request_id` UUID
that stays the same on retries. Use `garmin_schedule_workout` with an existing
`workout_id` to schedule another occurrence of the exact same template.

Set `sport` to a Garmin **Create a Workout** menu label. The default is Run.
The eleven menu choices are Run, Bike, Strength, Pool Swim, Multisport, Cardio,
HIIT, Yoga, Pilates, Mobility, and Custom. `garmin_list_workout_sports` lists
the native workout types currently advertised by Garmin. A walk or hike uses
Custom if its native type is absent. A trail run uses Run in that case. The
workout notes retain the requested activity name. Watch support varies by device.

A Multisport workout has ordered legs. For example, this schedules a bike-to-run
brick when passed to the create-and-schedule tool with a date and request ID.

```json
{"name":"Brick","sport":"Multisport","transitions":true,"segments":[
  {"sport":"Bike","steps":[{"seconds":1800,"target":{"unit":"rpm","low":80,"high":90}}]},
  {"sport":"Run","steps":[{"seconds":600}]}
]}
```

A Pool Swim can specify `"pool":{"length":25,"unit":"yard"}` and include steps
such as `{"meters":200,"stroke":"free"}`. Meters and yards are supported pool
units. Distances specified by `meters` are always in meters.

For example, this `workout_spec` creates a warmup followed by three intervals:

```json
{
  "name": "Practice intervals",
  "description": "Run on level terrain.",
  "steps": [
    {"kind": "warmup", "seconds": 600},
    {"repetitions": 3, "steps": [
      {"seconds": 60, "target": {"unit": "watts", "low": 200, "high": 220}},
      {"kind": "recovery", "seconds": 120, "description": "Easy jog"}
    ]}
  ]
}
```

Each step ends on time, distance in meters, calories, reps, or a lap-button press.
Time-only sessions have a calculated duration. Supply `duration_seconds` as an
estimate for other sessions. Power, heart rate, cadence, speed and pace targets
can be primary or secondary. A `percent_cp` target requires the athlete's
known `critical_power_watts` and lower and upper percentages. Garmin receives
fixed watts and a step note preserving the baseline. Without a known baseline,
put the original instructions in the workout or step description.

Read a page of saved templates with `garmin_list_workout_templates`. Use
`garmin_get_workout_template(workout_id)` for the full Garmin document,
including provider-specific fields, for any sport. Calendar reads also supply
the workout ID. For one tracked calendar date, use `garmin_edit_scheduled_workout` to preview
the change and confirm a separate copy. To change a saved workout template for
all dates (including a template with no scheduled dates), use
`garmin_edit_workout_template` with its library ID.

Both edit tools accept partial changes. For example, after reading the template
above, this `workout_spec` changes only the power range of its work interval:

```json
{"step_edits": [{"step_order": 3, "target": {"unit": "watts", "low": 210, "high": 230}}]}
```

Use Garmin's returned `stepOrder`, including inside repeats. Omitted fields
retain their values. Set a description or target to `null` to clear it. A
repeat edit accepts `repetitions` and `skip_last_rest`. To add, remove, or
reorder intervals, supply the complete new sequence in `steps` using the same
format as creation. For one leg, select its `segment_order`. To add, remove, or reorder Multisport legs, replace the `segments` list.
Changes to the timing of mixed or open steps require a workout-wide
`duration_seconds` estimate. Use the same request UUID for retries.

Use `garmin_delete_scheduled_workout` to remove one occurrence and keep the
template. Use `garmin_delete_workout_template` only for explicit library
deletion. Unschedule any active Training Hub dates first. Untracked Garmin
uses may also be affected by deleting their shared template.

### Garmin strength benchmarks

`garmin_list_strength_benchmarks` reads Garmin's full benchmark list for the
athlete, including exercises with no saved max. The list comes from Garmin on
each call. A missing max means **Not Set**. Each record includes its Garmin key
and any reported max, reps, unit and linked exercises. Use the exact
`benchmarkKey` from that list when specifying a workout load.

```json
{"name":"Squat session","sport":"Strength","duration_seconds":900,"steps":[
  {"repetitions":3,"steps":[
    {"exercise":"Barbell Back Squat","reps":5,
     "benchmark_load":{"benchmark_key":"BARBELL_BACK_SQUAT","percentage":75}},
    {"kind":"rest","seconds":90}
  ]}
]}
```

This writes a native benchmark reference and percentage. Training Hub checks
for a saved max and a matching exercise link. For a fixed load use `weight_kg`
or `weight` with manual mode and units of `lb` or `kg`. A step edit can
switch between the two or clear its load, without changing the athlete's max.

`garmin_set_strength_benchmark` creates or updates a saved value in kilograms
or pounds. Supply the recorded weight and reps. Use one rep to enter a known
max directly. For multiple reps, the tool calculates the same one-decimal
Brzycki estimate as Garmin Connect. Existing exercise links are preserved.
`garmin_clear_strength_benchmark` restores **Not Set** while keeping the exercise
in Garmin's list. Both tools verify the result by reading it back.

These two account-wide changes require `training:benchmarks:write`. Existing
calendar-only grants can still use a benchmark in a workout. To manage the
maxes, reconnect with a client registration that requests the new scope and
choose **Allow calendar and benchmark changes**. Read-only and calendar-only
consent remain available.

### Garmin calendar events and races

Ask the coach to list your races within a date range or find your primary event.
It can also create a race, move it to another date, update a finish-time goal,
or delete the event. Reads use the existing read grant and changes use the
existing calendar write grant.

For example, “Add a 10K race on April 18 with an 8 AM New York start and a
50-minute goal” uses `garmin_create_calendar_event` with the year supplied
by the athlete or conversation. The event accepts a name, date, sport, race
flag, local start and time zone, distance and unit, goal in seconds, primary
status, location, URL, and notes.

Use `garmin_list_calendar_events`, `garmin_get_primary_event`, and
`garmin_get_calendar_event` for discovery. Use the event ID returned by Garmin
for `garmin_edit_calendar_event` and `garmin_delete_calendar_event`. Send only
changed fields on an edit. Reuse the same request UUID on a create retry. If
Garmin's response was lost before an event ID was recorded, check the event
list before attempting another creation.
