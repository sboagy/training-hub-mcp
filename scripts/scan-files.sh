#!/usr/bin/env bash
set -euo pipefail

# pre-commit supplies the candidate paths. Scan the complete file, even before
# its first commit, and keep ignored local sessions and exports out of the scan.
for path in "$@"; do
	gitleaks dir --redact --no-banner -- "$path"
done
