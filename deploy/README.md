# DigitalOcean operator runbook

The operator runs these commands on the Mac. Docker runs the application as UID 65532 on the Ubuntu VM. Caddy handles HTTPS and forwards to loopback. DigitalOcean's firewall permits public HTTP and HTTPS and limits SSH to the operator's current public IPv4 address.

## Provision and verify the VM

Export `DO_SSH_KEY_ID`, `OPERATOR_IPV4` and `DEPLOY_STATE` (a private absolute directory outside the checkout). Set `DIGITALOCEAN_ACCESS_TOKEN` locally using `op read` with the selected token reference. The default project needs no project-list permission. For a named project, set `DO_PROJECT` to its UUID and grant read access to its resource list.

Run `scripts/provision-production.sh` to create or reuse the SFO3 Basic Droplet with weekly backups. The script checks the deployment name, tag, firewall and locally saved Droplet ID. A saved creation request with no matching Droplet requires checking the control panel before retrying. If your network changes, update the operator SSH rule to the new address. The VM can be prepared before choosing a public hostname.

From the **DigitalOcean console** for this Droplet, run `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. Compare it to the fingerprint from the Mac:

```bash
ssh-keyscan -t ed25519 "$DROPLET_IP" > "$DEPLOY_STATE/candidate_host_key"
ssh-keygen -lf "$DEPLOY_STATE/candidate_host_key"
```

After an exact match, copy the candidate to `$DEPLOY_STATE/known_hosts`. Ensure your SSH client offers the private key corresponding to the public key selected for the Droplet.

## Release and deploy

1. From the clean, approved commit on `origin/main`, run `scripts/publish-release.sh` on the Mac with GitHub CLI signed in. The manually dispatched release runs synthetic MCP tests on native Linux ARM64 and AMD64 runners, pushes both tested variants to GitHub Container Registry and prints the verified image index as `MCP_RELEASE_IMAGE`. Only the release jobs receive package-write permission. The Droplet must have pull access to the package.
2. Point the chosen hostname's DNS A record at the Droplet. Verify the hostname resolves to the intended address. Register `https://<hostname>/auth/callback` on the Google web OAuth client. Both coaching clients use `https://<hostname>/mcp`.
3. Set `MCP_DOMAIN`, `MCP_RELEASE_IMAGE`, `MCP_ATHLETE_TIMEZONE`, `SECRET_VERSION` (e.g. `v1`) and `PROVIDER_KEY_REF`. The latter is a reference to a dedicated, base64-encoded random 32-byte key in the operator’s 1Password vault. Set `MCP_CALENDAR_WRITES=true` to offer the owner the existing opt-in write consent. The Google and OAuth storage secret references come from the tracked `.env.template`. Existing native Swarm secrets of the selected version are reused.
4. Run `scripts/deploy-production.sh`. The script resumes provisioning, checks the pinned SSH key, sets up Docker and Caddy, creates missing Swarm secrets and starts the service. It waits for service convergence and checks public discovery and the anonymous 401 challenge. Reruns retain the existing application volume.
5. After first bootstrap, use the verified SSH connection and run `docker swarm unlock-key` privately. Save the unlock key in your vault. After a daemon restart, use `docker swarm unlock` interactively. Keep the unlock key separate from the provider wrapping key.
6. Run one-shot provider setup with the service container's UID and mounts. Use `garmin-login` with an interactive terminal, or stream a verified operator token store via stdin to `garmin-import`. The command validates the session and saves an encrypted envelope. For Cronometer, stream the JSON username/password pair from the approved operator vault item via stdin to `cronometer-login`. On an active service, schedule a maintenance interval for credential replacement and restart the service afterward. The host requires no 1Password credentials.
7. Link Gemini and ChatGPT to the new hostname. Check an owner-authenticated read on both clients and confirm it survives service replacement. Keep the working Mac endpoint until production acceptance.

## Backup, restore, and rollback

The weekly DigitalOcean backup covers the VM. For an independent copy before a migration, use an RSA backup recipient certificate whose private key you control. OpenSSL 3 runs on the operator Mac. Keep the certificate, recipient key and matching Swarm secret versions available for recovery.

1. Schedule maintenance. Scale the service to zero with `docker service scale --detach=false training_hub_hub=0` over verified SSH and finish any one-shot login.
2. On the Mac, set `DROPLET_IP`, `DEPLOY_STATE` and `BACKUP_CERT`. Run `scripts/backup-state.sh backup /private/operator/location/state.der` with a fresh filename. It streams the state over SSH and encrypts the archive locally with AES-256-GCM. The backup recipient’s private key stays on the Mac.
3. Set `BACKUP_PRIVATE_KEY` and run `scripts/backup-state.sh restore /private/operator/location/state.der`. The script prints a new, private restore directory on the Droplet. Validate the restored SQLite databases with `PRAGMA integrity_check` and verify provider envelopes with the corresponding secret version. Preserve the original volume until acceptance. Bring the service back with `docker service scale --detach=false training_hub_hub=1`.
4. For a release rollback with a compatible state format, use `docker service rollback --detach=false training_hub_hub`. For an incompatible migration, stop the service first, select the verified pre-migration state and redeploy the matching image digest and secrets.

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

Configure the external five-minute SMS monitor and save the Swarm unlock key before the reboot drill in the [architecture plan](../docs/development/plans/001-initial-architecture-and-deployment.md). Confirm both coaching clients on the public hostname before retiring the Mac endpoint.
