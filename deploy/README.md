# DigitalOcean operator runbook

The operator runs these commands on the Mac. Docker runs the application as UID 65532 on the Ubuntu VM. Caddy handles HTTPS and forwards to loopback. DigitalOcean's firewall permits public HTTP and HTTPS and limits SSH to the operator's current public IPv4 address.

## Routine image update

Deployment reads [the production template](../.env.production.template) directly.
Every worktree uses the same template and the same verified SSH host key on
the operator Mac. There is no per-checkout configuration or release file to copy.
The current public hostname and IP are temporary defaults in the template.
`DEPLOY_STATE` defaults to
`~/Library/Application Support/training-hub-mcp/production-deploy`. Export an
absolute path if you keep the verified `known_hosts` file elsewhere.

Use literal `KEY=value` lines without quotes or shell expansion. Spaces within
values are preserved. Nonempty exported variables take precedence. To move a
setting into the vault, replace its value with a reference such as
`MCP_DOMAIN=op://Training-Hub-MCP/Production/domain` once that field exists.
The operator's launcher resolves only the settings needed for the selected mode.
Keep credentials out of the template. Secret fields ending in `_REF` retain
their references until provisioning needs the corresponding secret.

### SSH access

Set `DEPLOY_SSH_HOST` to the SSH config alias for the operator account. The
default `do-training-hub` uses the Mac's existing SSH configuration for the
login user and YubiKey identities. SSH connects to `DROPLET_IP` and checks
that IP against the pinned key in `DEPLOY_STATE/known_hosts`. Keep both the
alias and the pin on the Mac across worktrees.

To test access before publishing, run this in an interactive Mac terminal.

```bash
scripts/deploy-production.sh --check-ssh
```

Touch the registered YubiKey when prompted. Enter the Droplet operator's
password at the remote `sudo` prompt. The check validates DNS, SSH, sudo,
and read access to the Swarm service with the expected public URL. It skips
release lookup, changes to the service and calls to the public endpoint.
A successful check does not test the new image. The operator needs permission
to run the deployment script with sudo. Leave direct root login disabled.

### Release commands

For each approved application release, run these commands on the Mac.

```bash
scripts/publish-release.sh
scripts/deploy-production.sh
```

Publishing requires a clean checkout at the tip of `origin/main` and GitHub CLI
authentication. The manual GitHub Actions workflow builds and tests Linux AMD64
and ARM64 images with synthetic MCP data, then publishes the verified image index
to GHCR. Both commands need authenticated GitHub CLI access.

If the commit is already published, run only `scripts/deploy-production.sh`.
It uses `gh` and `jq` to find the latest `release.yml` run for the exact checkout
commit on `main`. It requires success and a single Training Hub image digest
in the run log. Missing or expired logs, an unsuccessful run, or a conflicting
exported `MCP_RELEASE_IMAGE` stop deployment before SSH. To inspect the digest
without deploying, run `bash scripts/release-image.sh`.

The default deploy checks DNS, the pinned SSH host key and the existing
`training_hub_hub` service's public URL. It updates only the service image,
preserving the running configuration, calendar write policy, secrets and mounts.
It skips the update when the digest already matches. Both paths check service
health, OAuth discovery and the HTTP 401 challenge. Allow for a brief interruption
on the single node. The current public defaults require no local Docker engine,
DigitalOcean API token or 1Password CLI for routine updates. The update and health check share one
interactive SSH session and one sudo invocation. SSH and sudo handle their own
prompts. Never put a sudo password in a template or environment variable.
If the service is missing or locked, investigate before attempting provisioning.

## Provision and verify the VM

Use this path only for initial setup or deliberate infrastructure, stack or
secret changes. Review the backup procedure before a migration. For standalone
`scripts/provision-production.sh`, export `DO_SSH_KEY_ID`, `OPERATOR_IPV4` and
`DEPLOY_STATE` (a private absolute directory outside the checkout). Authenticate
`doctl` locally. The default project needs no project-list permission. For a
named project, set `DO_PROJECT` to its UUID and grant read access to its resource list.

Run `scripts/provision-production.sh` to create or reuse the SFO3 Basic Droplet with weekly backups. The script checks the deployment name, tag, firewall and locally saved Droplet ID. A saved creation request with no matching Droplet requires checking the control panel before retrying. If your network changes, update the operator SSH rule to the new address. The VM can be prepared before choosing a public hostname.

From the **DigitalOcean console** for this Droplet, run `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. Compare it to the fingerprint from the Mac:

```bash
ssh-keyscan -t ed25519 "$DROPLET_IP" > "$DEPLOY_STATE/candidate_host_key"
ssh-keygen -lf "$DEPLOY_STATE/candidate_host_key"
```

After an exact match, copy the candidate to `$DEPLOY_STATE/known_hosts`. For a fresh VM, establish the operator account with sudo and its SSH key before using the deployment alias. The DigitalOcean provisioning key and the configured operator identity can differ. Verify the alias with the operator account before running the stack deployment.

### Data transfers

Full provisioning, backup and restore use a temporary private SSH control
socket to reuse the authenticated connection. Each privileged command may
ask for sudo again. A separate channel without a terminal carries secret
values or binary data through a private named pipe on the Droplet. The
pipe stores no file contents. Transfers time out after ten minutes. The
scripts request cleanup of the pipe and close the connection on exit.

## Configure or replace the full stack

1. Publish the release as above. The Droplet must have pull access to the package.
2. Point the chosen hostname's DNS A record at the Droplet. Verify the hostname resolves to the intended address. Register `https://<hostname>/auth/callback` on the Google web OAuth client. Both coaching clients use `https://<hostname>/mcp`.
3. Supply the provisioning variables above via exports or references in `.env.production.template`. Check `MCP_ATHLETE_TIMEZONE`, `SECRET_VERSION` (use the current version on redeploy), and `PROVIDER_KEY_REF` for the dedicated base64-encoded 32-byte provider wrapping key. The current `MCP_CALENDAR_WRITES=true` offers opt-in write consent. Use `false` to disable writes. The tracked `.env.template` supplies Google and OAuth secret references. To authenticate DigitalOcean via 1Password, set `DO_TOKEN_REF` to a vault reference. An exported `DIGITALOCEAN_ACCESS_TOKEN` takes precedence.
4. Run `scripts/deploy-production.sh --provision` yourself in the operator terminal. This mode may invoke `op read`. It resumes provisioning, verifies DNS and SSH, sets up Docker and Caddy, reuses existing versioned Swarm secrets, creates missing ones and deploys the stack. It retains the application volume. Confirm the resulting IP matches `DROPLET_IP` before routine updates.
5. After first bootstrap, use the verified SSH connection and run `sudo docker swarm unlock-key` privately. Save the unlock key in your vault. After a daemon restart, use `sudo docker swarm unlock` interactively. Keep the unlock key separate from the provider wrapping key.
6. Run one-shot provider setup with the service container's UID and mounts. Use `garmin-login` with an interactive terminal, or stream a verified operator token store via stdin to `garmin-import`. The command validates the session and saves an encrypted envelope. For Cronometer, stream the JSON username/password pair from the approved operator vault item via stdin to `cronometer-login`. On an active service, schedule a maintenance interval for credential replacement and restart the service afterward. The host requires no 1Password credentials.
7. Link Gemini and ChatGPT to the new hostname. Check an owner-authenticated read on both clients and confirm it survives service replacement. Keep the working Mac endpoint until production acceptance.

## Backup, restore, and rollback

The weekly DigitalOcean backup covers the VM. For an independent copy before a migration, use an RSA backup recipient certificate whose private key you control. OpenSSL 3 runs on the operator Mac. Keep the certificate, recipient key and matching Swarm secret versions available for recovery.

1. Schedule maintenance. Scale the service to zero with `sudo docker service scale --detach=false training_hub_hub=0` over verified SSH and finish any one-shot login.
2. On the Mac, export `BACKUP_CERT`. The script uses the same SSH alias, IP, and host pin as deployment. Run `scripts/backup-state.sh backup /private/operator/location/state.der` with a fresh filename. It streams the state over SSH and encrypts the archive locally with AES-256-GCM. The backup recipient’s private key stays on the Mac.
3. Set `BACKUP_PRIVATE_KEY` and run `scripts/backup-state.sh restore /private/operator/location/state.der`. The script prints a new, private restore directory on the Droplet. Validate the restored SQLite databases with `PRAGMA integrity_check` and verify provider envelopes with the corresponding secret version. Preserve the original volume until acceptance. Bring the service back with `sudo docker service scale --detach=false training_hub_hub=1`.
4. For a release rollback with a compatible state format, use `sudo docker service rollback --detach=false training_hub_hub`. For an incompatible migration, stop the service first, select the verified pre-migration state and redeploy the matching image digest and secrets.

## Rotate the provider wrapping key

During maintenance, back up the state as above. Mount the old and new base64-encoded 256-bit keys as separate native Docker secrets in a one-shot task using the release image. Give that task the service UID and the persistent state mount. Run the following command inside it:

```sh
/app/.venv/bin/python -m training_hub_mcp.rotate_sessions \
  --garmin /var/lib/training-hub-mcp/garmin \
  --cronometer /var/lib/training-hub-mcp/cronometer \
  --old-key /run/secrets/old_provider_key \
  --new-key /run/secrets/new_provider_key
```

Check that the reported count matches the connected providers. The command verifies each envelope and rewraps its data key. An interrupted run can be repeated with both keys mounted. Deploy the new secret version, verify each provider read and retain the old key for the lifetime of its backups.

## Rehearse before cutover

On the verified manager, place `smoke-stack.sh` next to `stack.yaml`, load the tested image and run `MCP_RELEASE_IMAGE=<loaded-image> bash smoke-stack.sh` before starting the public service. The rehearsal uses temporary synthetic Swarm secrets, a separate state directory and loopback port 8000. It checks OAuth discovery, the anonymous challenge, process restrictions, replacement and service rollback.

Save the Swarm unlock key in the operator’s private 1Password vault before the reboot drill in the [architecture plan](../docs/development/plans/001-initial-architecture-and-deployment.md). Confirm both coaching clients on the public hostname before retiring the Mac endpoint.
