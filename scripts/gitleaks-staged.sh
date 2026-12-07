#!/usr/bin/env bash
# pre-commit hook: scan staged changes for secrets with gitleaks (Phase 6a, chunk 39).
# CI always runs gitleaks over the full history; this catches them before a commit.
set -euo pipefail
if ! command -v gitleaks >/dev/null 2>&1; then
  echo "gitleaks is not installed, so staged changes were NOT scanned for secrets." >&2
  echo "Install it once with: brew install gitleaks   (CI still scans every push.)" >&2
  exit 0
fi
# --redact: never print a found secret.
gitleaks git --pre-commit --staged --redact --no-banner --config .gitleaks.toml
