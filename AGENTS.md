# Agent guide — KCD Mod Manager (Python)

Independent PySide6 rewrite of the KCD/KCD2 mod manager. Work in this repo only;
do not invent C#/WPF paths or copy from other checkouts unless the user points at them.

Longer design notes: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). User-facing install/run: [README.md](README.md).

## Layout

```
src/kcd_mod_manager/
  ui/               PySide6 only (widgets, dialogs, theme, tasks)
  application/      ManagerSession, library, settings, setup guide
  infrastructure/   FS, stores, Nexus, conflicts, detection, OS
  domain/           pure models + order/manifest/versioning rules
  resources/i18n/   en.json, de.json, fr.json, zh.json
bootstrap.py        composition root (no Qt)
tests/              pytest; never touches real game/user data
scripts/            build, changelog, nexus_release, smoke screenshots
```

Dependencies point downward only. Nothing under `domain` / `application` / `infrastructure` imports Qt.

## Dev commands

Requires [uv](https://docs.astral.sh/uv/). Prefer `uv run …` (or the project `.venv`).

```bash
uv sync --group dev
uv run ruff format src tests scripts
uv run ruff format --check src tests scripts
uv run ruff check src tests scripts
uv run pyright
uv run pytest -q
```

CI (`.github/workflows/ci.yml`) runs the same checks on Windows + Ubuntu with `QT_QPA_PLATFORM=offscreen`. Fix format/lint/types before pushing.

App from source: `uv run kcd-mod-manager` (optional `--offline`, `--data-dir`).

## Conventions for features

- **i18n**: user-visible strings go through `tr("Key")` / JSON keys in all four locale files (`en`, `de`, `fr`, `zh`). Add keys together; English is the source of truth for wording.
- **CHANGELOG**: under `## [Unreleased]`, **one bullet per change**. Nexus gets one plain line per bullet (no headings, links, or nested lists). See the header comment in `CHANGELOG.md`.
- **Load order**: `mod_order.txt` is source of truth on disk. Stage changes in the session; **Apply** writes. Do not silently overwrite the order file for discovery/sync (e.g. mods missing from the file → dirty + Apply, via `stage_unlisted_mods`).
- **Quiet mode**: `settings.quiet_mode` skips non-critical confirms. Deletes, stop-game, and destructive order changes still ask.
- **Settings / setup**: new first-run or post-update settings need `setup_guide` / wizard step bumps when users must opt in; prefer Settings toggles for power options.
- **Conflicts**: scanner may defer, use on-disk pak cache, and scan in parallel — merge winners back in target order. Do not block the Conflicts button when results are empty.
- **Tests**: extend `tests/` for behaviour changes; keep them headless and temp-dir only (`tests/conftest.py` redirects data dirs).
- **Types**: PySide signals/slots and `QAction` need care for pyright; prefer explicit types over `# type: ignore` unless unavoidable.
- **Scope**: change only what the task needs. No drive-by refactors, no unsolicited markdown docs.

## Release checklist

Do this only when the user asks for a release.

1. Bump version in **all** of:
   - `src/kcd_mod_manager/__init__.py` → `__version__`
   - `pyproject.toml` → `version`
   - `uv.lock` entry for `kcd-mod-manager` (run `uv lock` after the pyproject bump)
2. Move `## [Unreleased]` bullets into a new `## [X.Y.Z]` section (keep an empty `## [Unreleased]` above it).
3. Sanity-check notes: `uv run python scripts/changelog.py X.Y.Z` (must match `__version__` and be non-empty).
4. Commit, e.g. `release: X.Y.Z` (include code + changelog + lockfile).
5. Tag and push: `git tag vX.Y.Z && git push origin HEAD && git push origin vX.Y.Z`.

Pushing tag `v*` runs `.github/workflows/release.yml`:

- Validates changelog section ↔ tag ↔ `__version__`
- Builds Windows + Linux artifacts
- Creates the GitHub release from that changelog section
- Uploads to **both** KCD1 and KCD2 Nexus pages (portable / installer / Linux)
- **Portable** upload also sets the Nexus page changelog + version
- Tags with `-` (e.g. `v5.1.0-rc1`) stay GitHub-only

Do **not** invent Nexus API keys or file IDs; they live in GitHub Actions secrets/variables. Do not force-push tags or main.

### After release

- Nexus UI can lag or cache; verify files + changelog on the mod page before assuming failure.
- Quarantine/AV on portable ZIPs is separate from a missing changelog.
- If CI fails on the release commit (ruff/pyright/Node action deprecations), fix on `main` and only re-tag if the release workflow itself failed before publishing.

## What not to do

- Commit secrets, credentials, or real `mod_order` / profile data from a game install.
- Auto-Apply or rewrite `mod_order.txt` without an explicit user Apply path.
- Skip i18n or changelog bullets for user-visible behaviour.
- Use interactive git (`-i`) or destructive git unless the user explicitly asks.
