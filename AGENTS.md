# AGENTS.md

Repository-wide routing and guardrails for `dj-digger`, a Python 3.12+
crate-digging headless CLI and Qt Quick desktop (`dj-digger-gui`).

## Start a task

- Before analysis, planning or edits, run `python3 scripts/spec_section_map.py --print-map`.
  Read only the relevant ranges of `PROJECT_SPECIFICATION.md` unless asked for
  an exhaustive audit. Reuse unchanged context across follow-ups.
- Check `git status -sb` and `git worktree list`. Preserve existing changes,
  keep `main` in the primary checkout and use worktrees for parallel branches.
- Before coding, apply [.agents/skills/ponytail/SKILL.md](.agents/skills/ponytail/SKILL.md)
  at `full` unless the user opts out or changes level. Skip for prose.
  Other skills require explicit invocation. Report missing skills or spec
  briefly and continue where possible without installing anything.

## Find the implementation

- For an unknown symbol or location, try `semble search "SQLite migration backup" . --top-k 3`
  with a task-specific query (3–5 hits). Indexing is automatic. Skip startup scans and manual refreshes.
- For identifiers, errors and paths go straight to `rg`, Git or the file.
  Fall back to those tools if Semble is unavailable. Avoid paired searches
  and repeats unless there is a specific gap.
- Read only the needed lines, expanding to callers, contracts and tests as
  required. Check search hits and the spec against current code and tests.

## Specification maintenance

- Use the spec for product, API, data, privacy and security requirements.
  Correct missing or inaccurate descriptions of shipped behavior.
- Update `PROJECT_SPECIFICATION.md` in the same change when altering product behavior, API
  contracts, data models, privacy/security behavior, or ownership boundaries, then refresh the
  section map's line ranges (a stale map sends the next reader to the wrong section) with
  `python3 scripts/spec_section_map.py`, followed by `python3 scripts/spec_section_map.py --check`.
- Do not put plans, target designs, open questions, acceptance checklists, or TODOs in
  `PROJECT_SPECIFICATION.md`.

## Repository map

- `dj_digger/cli.py`, `services/`, `models.py`, `crate_models.py`, `links.py`: entry, collection
  orchestration, shared objects, classification, and exports.
- `dj_digger/soundcloud.py`: SoundCloud API v2 inputs.
- `dj_digger/gui/`, `player.py`, `beats.py`: PySide6/Qt Quick desktop,
  in-memory audio preview, and the beat grid the desktop pulses with.
- `dj_digger/db.py`, `schema.py`, `state.py`, `scanner.py`, `config.py`: SQLite
  state, crates, local-file matching, and preferences.
- `dj_digger/auth.py`, `gates/`, `stores/`, `http.py`, `browser.py`: external
  authentication, gate/store integrations, URL handoff to the user's browser, and cart safety.
- `dj_digger/webext/`: the browser extension (`extension/`), its native-host relay, the app-side
  socket `link.py`, and the Playwright-shaped page adapter that gates, login, and cart drive.
- `tests/`: offline suite plus explicitly marked live contract checks.
- `site/`: the project website (static Astro) and the Linux install script it serves.
- `.github/workflows/`: CI, desktop installer builds, scheduled live monitoring, the website
  deploy, and PyPI and Chrome Web Store publishing.

## Engineering rules

- Prefer the standard library and small, direct diffs; do not add dependencies
  for behavior already covered by the platform or existing packages.
- Fix root causes. When a core signature or data structure changes, update every
  caller and the corresponding specification contract.
- Blocking network or disk work in `dj_digger/gui/` must not run on the UI
  thread; use background threads and return UI mutations to the UI thread.
- Keep SQLite migrations in `schema.py`. Preserve schema recognition,
  backup, integrity checks and rollback. Test upgrades on temporary databases.
- Offline tests must never reach live endpoints, real XDG application state, or
  the user's music/download folders. Use fakes and `tests/fixtures/`.
- Treat artist links, summary files, redirects, provider responses, and filenames
  as untrusted. Preserve URL scheme/domain-boundary checks, SSRF guards, private
  credential writes, download limits, atomic file replacement, and cart
  revalidation.
- Keep SoundCloud, Spotify, store, and managed-browser credentials out of logs,
  fixtures, documentation, and commits.
- If an intentional shortcut is accepted, document it locally as
  `# ponytail: <reason>`.
- Keep `AGENTS.md` concise. Put repository-wide rules here and detailed
  operational procedures in dedicated documentation; plans and TODOs go in `docs/`.

## Prohibited operations

- Do not publish, deploy, create a release, run production migrations, or invoke
  live/write-capable third-party flows unless the user explicitly requests it.
- Do not delete or rewrite user databases, config, credentials, managed browser
  profiles left by older versions, the user's browser data, downloads, or music files.
- Do not run live pytest markers as part of the default verification command.
- Do not weaken URL, credential, file-download, gate-consent, or cart-mutation
  boundaries to make a test pass.
- Never broaden `allowlist.json`/`host_permissions`, or add remote code, external
  messaging, or generic cookie access to the extension, without an explicit user request.

## Local Windows updates

Only on request, close the GUI and follow the [Windows x64 update runbook](docs/implementation/qt-quick-desktop.md#update-and-install-on-your-windows-pc).
Use `-SkipUpdate` to install local changes without pulling.

## Verification

From the repository root, `uv sync --frozen --extra dev` installs the
offline test tools. Start with the affected tests. Qt tests need the
`gui` extra and skip without PySide6.

| Changed area | Local check |
| --- | --- |
| SQLite upgrades and recovery | `uv run --frozen --extra dev pytest tests/test_db.py -k migration` |
| Desktop playlists, status changes and preview controls | `uv run --frozen --extra dev --extra gui --python 3.12 pytest tests/test_gui.py tests/test_gui_table.py tests/test_gui_player.py tests/test_playlist_workflows.py` |
| Audio decoding and seeking | `uv run --frozen --extra dev pytest tests/test_player.py tests/test_hls_audio.py tests/test_local_audio.py` (requires FFmpeg) |
| BPM and key analysis | `uv run --frozen --extra dev --extra analyze pytest tests/test_analysis.py tests/test_media_errors.py` (requires FFmpeg; without the `analyze` extra these tests skip) |
| Browser extension and native host | `uv run --frozen --extra dev pytest tests/test_webext*.py` (Node is required for the JavaScript checks). |
| Website, translations and SEO | From `site/`, run `npm ci && npm run build && python3 scripts/check-seo.py` (CI uses Node 24). |

For normal code changes, finish with the offline regression checks and review
the full diff for unintended changes and secrets. Build packages with `uv build`
when packaging changes. There is no separate type checker configured.

```bash
python3 scripts/spec_section_map.py --check
uv run --frozen --extra dev ruff check .
uv run --frozen --extra dev pytest
git diff --check
```

The default pytest configuration excludes
`live`, `shop_live`, and `hypeddit_live`; run those markers only when explicitly
needed to validate an external contract with explicit user approval.
