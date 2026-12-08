# Training Hub MCP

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

With the occurrence journal enabled, set `MCP_ATHLETE_TIMEZONE` to your IANA time zone (for example, `America/New_York`) in the hosted launcher's `.env.hosted` and restart the server. This exposes the read-only `garmin_list_due_runs()` tool. It lists runs scheduled through Training Hub from today through the thirteenth day after today, using the athlete's calendar dates. Each result includes a stable occurrence ID and its current Garmin schedule. Listing runs leaves both calendars untouched.

With the occurrence journal enabled, `list_workout_handoffs()` lets a fresh chat recover outstanding requests, their original Garmin schedule IDs and the last mirror observation. An empty list means the journal has no pending handoffs. In the synthetic Docker profile, the worker checks Garmin on startup, after a report, and periodically. It removes the original only after matching and reserving one standalone mirror. The coach can call `reconcile_workout_handoff` to recheck immediately or `resolve_workout_handoff` to record an athlete-confirmed completion, missed workout, or cancellation. Resolving an outcome changes the journal only. The hosted tool reads the journal without contacting either provider.

## Link the coach using Google sign-in

The athlete links Training Hub from the chat client's connected-app settings. The browser opens Google sign-in and returns to the chat client after consent. FastMCP checks the athlete's Google account on tool access. The Google scope is `openid`. Garmin's saved session stays on the server. [Google sign-in with FastMCP](https://gofastmcp.com/docs/integrations/google) · [Add a custom app in Gemini](https://support.google.com/gemini/answer/17209137)

1. Set up a stable HTTPS origin for the test tunnel. Forward the entire origin, including OAuth metadata and callbacks, to `127.0.0.1:8000`. Preserve the external Host header and disable request/header logging at the proxy.
2. Register a **Web application** in Google Auth Platform. Add the exact `https://<public-host>/auth/callback` to its authorized redirects. If the consent configuration is in testing, add the owner's Google account as a test user.
3. Populate the vault items referenced in `.env.template`. The owner subject is the stable `sub` from the owner's Google identity. Use an identity token obtained in a trusted Google sign-in for that account to read this claim locally. Keep tokens and claims out of chat, tickets and online decoders. Store a random signing secret of at least 32 characters and a separate Fernet key (32 random bytes encoded as URL-safe base64) in the vault.
4. For a first run on macOS, create `.env.hosted` in the repository root next to `.env.template`. Start with just your tunnel’s HTTPS origin. If you already saved a Gemini redirect URI for this connector, keep it in the file.

   ```sh
   MCP_PUBLIC_URL='https://your-tunnel.example'
   ```

5. With the tunnel running, start the synthetic Training Hub server from the repository root:

   ```sh
   ./scripts/serve-hosted.sh
   ```

   The server is now reachable at `https://<public-host>/mcp`. The script always includes ChatGPT’s callback. In ChatGPT, choose **Dynamic Client Registration** and keep the discovered `openid` scope.

6. **First time linking Gemini:** In Gemini’s Connected Apps settings, start adding a custom app and enter `https://<public-host>/mcp`. Expand **Additional settings** and choose **Copy redirect URI**. You can copy it while setup is still open. If Gemini already shows a redirect rejection, the same button is available there.
7. Add a line to `.env.hosted` with the complete URL you just copied:

   ```sh
   GEMINI_REDIRECT_URI='https://oauth-redirect.googleusercontent.com/r/your-connector-id'
   ```

   In the server terminal, press **Ctrl+C** and run `./scripts/serve-hosted.sh` again with the tunnel still running. The script now adds all six Gemini callbacks to `MCP_CLIENT_REDIRECT_URIS`. Return to the open Gemini dialog, leave **Client ID** and **Client secret** empty, and choose **Next** to finish linking. On subsequent starts, the script reads the saved URL, loads credentials from 1Password using `.env.template`, and reuses the OAuth state at `~/Library/Application Support/training-hub-mcp/phase2/oauth`.

For acceptance, test ChatGPT first, then the standalone Gemini web app. In each linked client, list the five Garmin tools and request readiness for **2000-01-02**. Expected synthetic values include 27,000 seconds of sleep and 125 active kcal. Restart the service with the same state and keys and repeat the call. Record pass/fail only. Close the test tunnel and remove its Google callback when retiring the endpoint.

To switch the linked clients to live data on the Mac, first complete the local Garmin login below. Set `GARMIN_SOURCE=live` in the private `.env.hosted` file and restart `./scripts/serve-hosted.sh` with the same public URL and OAuth state. The launcher uses the Garmin session in `~/Library/Application Support/training-hub-mcp/garmin` by default. Set `GARMIN_SOURCE=synthetic` and restart to switch back.

### Give a hosted connector calendar write access

On the Mac, set `MCP_CALENDAR_WRITES=true` in the existing private `.env.hosted` file and restart `./scripts/serve-hosted.sh`. Existing read-only registrations and tokens keep their permissions. The switch makes write access available for new authorizations. Google still receives only the `openid` scope.

1. Add a fresh Training Hub connector registration for the same MCP URL. In a client with a scope field, request `openid training:calendar:write`. A new registration that omits scopes receives both by default when the switch is on. A client that explicitly requests only `openid` gets read access.
2. On the Training Hub consent page, select **Allow calendar changes**, **Continue with read-only access**, or **Deny**. Complete Google sign-in. Choosing read-only starts a fresh read-only consent request for the same connector.
3. Ask the connector to list its available Garmin tools. A write grant adds `garmin_create_and_schedule_workout`, `garmin_schedule_workout`, `garmin_reschedule_workout`, `garmin_delete_scheduled_workout` and `garmin_edit_scheduled_workout`. Listing tools leaves the calendar untouched.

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
