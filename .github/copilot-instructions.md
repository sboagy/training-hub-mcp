# Working in this public repository

These rules apply to every AI agent. Read the root `AGENTS.md` and the relevant
phase of the architecture plan before changing code.

- Make the smallest change that completes the requested phase. Preserve the
  author's edits, existing callers and unrelated files. Keep each PR reviewable
  on its own.
- When a check fails, read its first actionable diagnostic and inspect the
  relevant code or tool version. Retry after changing the implementation,
  inputs or environment. If the failure recurs, test a different explanation.
  Surface the evidence and blocker when further attempts need human input.
- Keep credentials, session tokens, personally identifying information and real
  health data out of source, fixtures, logs, screenshots, commits and PRs.
  Generate examples from scratch. Use synthetic identities and measurements.
  Never paste provider payloads, dump the process environment or enable shell
  tracing around secret injection. Report a suspected leak by location only.
- Use the tracked 1Password references for secret names. Keep resolved values
  in the runtime environment and local provider state outside the checkout.
  Run validation offline from the providers using synthetic inputs.
- Before finishing, inspect all changes including new files and run the quality
  gates in `AGENTS.md`. Fix the cause of each diagnostic. Keep lint rules,
  assertions, secret scanning and strict typing enabled. Report the commands,
  results and anything that could not be verified.
