# t_3c0ed6e4 — A2 correction handoff

> Historical (2026-12-02): the classifier now has a caller (`soundcloudPlaylistRemoveStep`) and the worker
> handles `playlist.removeTrack`; see PROJECT_SPECIFICATION.md §10.3.

Scope: `work/digger-night-integration`, HEAD `cf6bef5`, correction to attachment 66 per board comment 100. No A1, board, feature registration, permission, manifest or click-path changes. The Add function remains a byte-identical prefix of `playlist-write.js`. The private classifier still has no caller, returns only a boolean, and does not click or mutate. The real worker still answers `unknown_cmd` for removal and does not advertise `playlistRemove`.

## Evidence and retained expectations

- Attachment 61 is the sole positive **row** evidence: selected class, one visible `.sc-button-label` reading `Dodano`, both `title` and `aria-label` exactly `Usuń`; absent `aria-pressed` is valid. Explicit `true` is compatible synthetic coverage, not an observed attribute; false, mixed and invalid values are refused. The observed unselected row remains ineligible. No other locale is inferred from translations.
- Attachment 64 is the positive **opener structure**: the already-open track toolbar More owns the external menu. The same toolbar, trigger and opener selectors stay in place. The intended trigger must name one ID token; any other element claiming that exact `aria-owns` token, including a hidden or out-of-toolbar owner, makes it ambiguous. A substring or `aria-controls` never counts. The playlist-context opener is still not track-page evidence.
- Attachment 68 and the original scratch report/probes are unchanged. Copies of `test_verifier.py`, `worker-cdp.js` and `offline.sh` were matched byte-for-byte to the archive and rerun. All five original failed cases passed: false press state, visible Add label, all labels saying Add, missing visible label, and competing menu owner. The unedited combined replay was **60 passed, 4 failed**: only the four former synthetic positives (English, German, Spanish, Russian) now expect `true` where the approved policy returns `false`. No unexpected failures. The old Add fixture bridge still passes (synthetic only); no SoundCloud session or remote write was used.

## Attachment-ready patches

| Patch | Apply to | Scope |
| --- | --- | --- |
| `t_3c0ed6e4-a2-correction.patch` | Dirty integration snapshot **with** attachment 66 (before correction) | Production classifier and permanent Chromium regressions (2 files) |
| `t_3c0ed6e4-a2-cumulative.patch` | Dirty integration snapshot **before** attachment 66, not clean HEAD | Classifier, browser test, fixture and worker-harness guard (4 files) |

Both patches applied forward with whitespace errors fatal in isolated snapshots; the resulting bytes match the integration tree. Reverse checks pass on the final tree, and reversing the isolated copies restores the exact bases. The pre-A2 snapshot was reconstructed from attachment 66 and matched the original pre-A2 snapshot. The 92 protected paths, index, input attachments and original probes were unchanged. Hashes and scope are in `patch-check.log`.

## CLI and logs

Run from `/home/peregrin/Projects/dj-digger-night-integration`. The copied runner uses bubblewrap with a read-only checkout, unshared network and scratch-backed browser state. `independent.log` includes Chromium's `chrome://sandbox` output confirming namespaces and Seccomp-BPF.

```bash
s="$PWD/.venv/t_3c0ed6e4-a2-correction"
set -o pipefail
bash "$s/offline/offline.sh" .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/tmp/chromium --junitxml=/tmp/chromium.xml -q tests/test_webext_soundcloud_chromium.py | tee "$s/chromium.log"
bash "$s/extension/offline.sh" .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/tmp/webext --junitxml=/tmp/extension.xml -q tests/test_webext*.py | tee "$s/extension.log"
bash "$s/full/offline.sh" .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/tmp/all --junitxml=/tmp/full.xml -q | tee "$s/full.log"
bash "$s/offline/offline.sh" .venv/bin/python -B -m pytest -p no:cacheprovider --basetemp=/tmp/recheck --junitxml=/tmp/independent.xml --tb=short -ra -s /tmp/test_verifier.py tests/test_webext_soundcloud_chromium.py | tee "$s/independent.log"
```

- Chromium: **36 passed**. Extension: **213 passed**. Full offline suite: **1,658 passed, 8 skipped, 78 deselected**. These runs overlap; do not add their totals.
- JUnit: `$s/offline/{chromium,independent}.xml`, `$s/extension/extension.xml`, `$s/full/full.xml`. `$s/independent-compare.log` records the exact disposition of the original failures and locale expectations; `$s/red.log` records pre-fix permanent test failures.
- `$s/static.log`: section map, Ruff, JavaScript syntax, real background harness, and whitespace check passed.

No new user evidence is needed for this correction. A2 remains inert; neither these fixtures nor the anonymous More observation establish the signed-in dialog transition or remote behavior. Independent acceptance remains with the manager.
