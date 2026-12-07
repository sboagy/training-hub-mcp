# Training Hub MCP

Training Hub provides Garmin readings to a coach in regular Gemini chat or ChatGPT through a Streamable HTTP MCP connection. Phase 2 exposes daily readiness, activity search, activity details with strength sets, and scale measurements. The coach's Stryd MCP connection is separate. The [architecture plan](docs/development/plans/001-initial-architecture-and-deployment.md) covers subsequent phases.

## Local Docker acceptance

With Docker Compose, curl and uv installed, run from the checkout:

```sh
bash scripts/smoke.sh
```

The script builds the locked service, binds to `127.0.0.1:8000`, generates an ephemeral test issuer and exercises all four tools with a separate MCP client. It checks invalid credentials, issuer, audience, expiry, scope, Host, invalid arguments and log redaction, then restarts the container and repeats. It removes the test project and its state at exit. Set `MCP_SMOKE_PORT` if port 8000 is occupied. This test uses synthetic Garmin data. For interactive MCP Inspector testing on loopback, start the same tool surface with a private bearer from 1Password:

```sh
MCP_AUTH_MODE=local GARMIN_SOURCE=synthetic \
  op run --env-file=tests/local-bearer.env.template -- uv run --locked training-hub-mcp serve
```

Connect Inspector to `http://127.0.0.1:8000/mcp` using Streamable HTTP and the corresponding bearer in its Authorization header.

## Link the coach using Google sign-in

The athlete links Training Hub from the chat client's connected-app settings. The browser opens Google sign-in and returns to the chat client after consent. FastMCP checks the athlete's Google account on tool access. The Google scope is `openid`. Garmin's saved session stays on the server. [Google sign-in with FastMCP](https://gofastmcp.com/docs/integrations/google) · [Add a custom app in Gemini](https://support.google.com/gemini/answer/17209137)

1. Set up a stable HTTPS origin for the test tunnel. Forward the entire origin, including OAuth metadata and callbacks, to `127.0.0.1:8000`. Preserve the external Host header and disable request/header logging at the proxy.
2. Register a **Web application** in Google Auth Platform. Add the exact `https://<public-host>/auth/callback` to its authorized redirects. If the consent configuration is in testing, add the owner's Google account as a test user.
3. Populate the vault items referenced in `.env.template`. The owner subject is the stable `sub` from the owner's Google identity. Use an identity token obtained in a trusted Google sign-in for that account to read this claim locally. Keep tokens and claims out of chat, tickets and online decoders. Store a random signing secret of at least 32 characters and a separate Fernet key (32 random bytes encoded as URL-safe base64) in the vault.
4. Set `MCP_PUBLIC_URL` to the HTTPS origin. Set `MCP_CLIENT_REDIRECT_URIS` to a JSON array containing the exact HTTPS callbacks supplied by the intended chat clients. These addresses send the browser back to the chat client after linking. Set `MCP_OAUTH_STATE` to an absolute, service-owned mode-0700 directory outside the checkout. Preserve this directory and both vault keys across restarts.
   For ChatGPT, allow `https://chatgpt.com/connector_platform_oauth_redirect`. Training Hub identifies its issuer on authorization callbacks (RFC 9207), so ChatGPT can use this stable address. In ChatGPT, select Dynamic Client Registration and keep the discovered `openid` scope. [ChatGPT OAuth callbacks](https://developers.openai.com/plugins/build/auth#redirect-url)
5. For hosted acceptance, start the packaged service with synthetic data. Run the tunnel separately. The service listens on loopback.

```sh
GARMIN_SOURCE=synthetic op run --env-file=.env.template -- \
  env -u OP_SERVICE_ACCOUNT_TOKEN uv run --locked training-hub-mcp serve
```

Add `https://<public-host>/mcp` in the chat client. Use ChatGPT for the first acceptance run, then repeat in the standalone Gemini web app under Settings → Connected Apps. Link the account, list the four Garmin tools and request readiness for **2000-01-02**. Expected synthetic values include 27,000 seconds of sleep and 125 active kcal. Restart the service with the same state and keys and repeat the call. Record pass/fail only. Close the test tunnel and remove its Google callback when finished.

## Garmin operator login

Before reading live data, stop the service and run the following as its operating-system user from a trusted terminal. Over SSH, allocate a TTY. The account identifier, password and optional MFA code are prompted with echo disabled.

```sh
uv run --locked training-hub-mcp garmin-login
```

The command verifies the new session with a fresh credential-free Garmin client before replacing the saved token file. The default directory is `/var/lib/training-hub-mcp/garmin`. Set `GARMIN_TOKENSTORE` to override it for both commands. Restart the service with `GARMIN_SOURCE=live` after verification. A tool response of `reauth_required` calls for another operator login. Rate-limit and transient errors impose a shared cooldown across tools.

### Disposable DigitalOcean session test

After the owner approves the cost and duration, run the following from a **published Phase 2 revision** with an operator-authenticated `doctl`. Supply the agreed region and size, a registered SSH key ID, and the operator's public IPv4 address.

```sh
bash scripts/provision-garmin-test.sh "$REGION" "$SIZE" "$SSH_KEY_ID" "$OPERATOR_IPV4"
```

The script creates a uniquely tagged Ubuntu droplet, restricts inbound traffic to SSH from that address, and installs the current Git revision and locked dependencies as the service user. Save the run name, firewall ID and droplet ID privately. If provisioning is interrupted, look up resources by that run name before retrying.

Connect over trusted SSH, wait for `cloud-init status --wait`, then run:

```sh
hub=/var/lib/training-hub-mcp/checkout/.venv/bin/training-hub-mcp
sudo -Hu traininghub "$hub" garmin-login
sudo -Hu traininghub "$hub" garmin-check
```

A systemd timer runs `garmin-check` daily from a fresh process once a saved session exists. It reads readiness and prints only pass/fail. Restart the test host and check the dated outcomes over multiple days with `journalctl -u training-hub-garmin-check.service`. Record dates and results privately. Retire the test session, verify the resource IDs against the run tag and remove the droplet, firewall and tag with `doctl compute droplet delete`, `doctl compute firewall delete` and `doctl compute tag delete`, respectively. The test host incurs charges until deleted.

See [AGENTS.md](AGENTS.md) for the full local validation commands.
