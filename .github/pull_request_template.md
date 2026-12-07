## What and why

<!-- What this changes and why. Link the issue if there is one. -->

## How it was tested

<!-- Tests added, and any manual checks (demo dashboard, Claude). -->

## Checklist

- [ ] `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest` pass
- [ ] Golden evals pass (`uv run python -m evals.run_evals` and `--demo`)
- [ ] Web checks pass, if `web/` changed (`pnpm lint && pnpm check && pnpm test && pnpm build`)
- [ ] Only invented names and amounts; no secrets, `.env`, databases or backups
- [ ] Docs and `CHANGELOG.md` (Unreleased) updated if behavior or setup changed
