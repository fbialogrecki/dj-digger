# Desktop and CLI architecture

The [project specification](../PROJECT_SPECIFICATION.md) describes the behavior
contract. This guide maps changes to the components that own them.

## Composition and execution

`services/runtime.py:ApplicationServices` composes lazy application resources.
Constructing it imports no Qt, opens no database/device and opens no
browser connection. Both front ends share the collection service. Synchronous
requests run in threads. The asynchronous store adapter stays on its creating loop.

`OperationCoordinator` admits one main job, one scan and one saved-playlist
refresh concurrently. It has no backlog. Downloads, analysis and audio export
use the main slot. Playback, prefetch and opening a single link run independently.
Workers report absolute counts by stage and unit through `OperationHandle`.
The desktop samples changes up to ten times per second, prioritizing main work,
then scanning, then refresh. Admission, cancellation and completion are immediate
updates. Cancellation targets a job ID and keeps its slot occupied until workers
and dialogs settle. A cancelled job retains its actual counts.

`ApplicationServices.worker()` counts running thread bodies. `io()` waits for
the thread even if the caller is cancelled. Shutdown stops admission, signals
all three slots and dialogs, waits for workers and closes SQLite last. A separate
three-second emergency guard covers shutdown stalls, including thread teardown.

## UI ownership

`gui/backend.py` orchestrates desktop services and sends view snapshots and
patches through the Qt signal boundary in `gui/bridge.py`. `gui/model.py` owns the
table rows, filtering, sorting and selection by track key. `gui/qml/Main.qml`
owns rendering and input, including the filter controls that drive the model.
Blocking network and disk work runs off the UI thread. The bridge applies
results on the UI thread.

- `player.py` owns the engine. `services/playback.py` owns prepared streams and
  `PlaybackQueue`. The queue captures occurrence order, position, source, skip
  scope and generations. Switching views leaves playback intact. Next advances
  without marking. Skip from the extension requires a current single-use position
  token. SQLite rechecks the playlist generation before writing. Undo restores
  the decision without rewinding.
- Profile dialogs return their answers to `AccountService`. Account verification
  and settings writes run there, and worker descriptions exclude token arguments.

## Persistent effects and identity

Workers use copied track inputs, source identity, destination and relevant
settings. Current consent and credentials are read at their request/action
boundary. A view generation rejects late presentation updates. A separate
session generation changes when a playlist is deleted, so a completed old task
cannot write into a new playlist with the same source.

`crate_models.py` keeps crate values and serialization independent of SQLite.
`LibraryService` owns listing, loading, reset/deletion and reconciliation. The
sidebar uses crate headers and request/view generations so an old load cannot
replace a newer choice. Local playlist and folder page loads batch metadata and
analysis reads via `Database.media_many()`. Folder pages reuse indexed metadata
while the file signature matches and apply delayed probe results in batches.

SQLite has one owning thread and explicit short transactions. Repositories read
current records when applying metadata, removal and refresh changes. No network,
browser or dialog occurs inside a transaction. A file assignment commits status and
provenance together. Mirrors change after commit. The scanner writes batches.
Missing-file observations compare a per-key revision before clearing provenance,
so a stale scan cannot erase a completed transfer or later manual decision.
Rendering reads the mirrors. Status changes patch rows by track key, preserving
unrelated download progress.

`schema.py` checks existing schemas read-only and rechecks under
`BEGIN IMMEDIATE`. Schema upgrades take a private, integrity-checked backup
from a separate committed SQLite reader, including committed WAL data.
Unsupported shapes fail without repair. Reopening the current version needs no
new backup. Backups remain available for manual restoration.

The current schema is **version 8**.

- Version 6 separates global played, opened and got decisions from
  `playlist_skips(scope, key)`. A skip masks every matching occurrence in that
  scope. Migration copies old skips into known memberships and preserves folder
  and unmatched decisions. Marking a skipped row new reveals its global state.
  Manually assigning a file sets got and records manual precedence in `manual_files`.
  Reset preserves file links by default. Detach leaves status and audio intact.
- Version 7 stores search decisions per track and store in `store_decisions`,
  independently of playlist deletion and artist links.
- Version 8 adds `csv_skip_recovery`. Deleting a provider CSV playlist with
  skips retains its scope and a SHA-256 digest of the provider and ordered input
  keys, including duplicates and removed rows, excluding local additions.
  `services/playlist_csv.py` offers matching scopes on import. Explicit recovery
  rechecks the file, scope generation, digest and skip set before commit. A new
  import gets a fresh scope. Changing the order or membership after deletion
  prevents matching. Restoring skips does not recover the old title, removals
  or additions. Migration cannot reconstruct earlier deletions.

HTTP, browser-extension downloads and local copies share validated temporary-file publication and
a filename lock. Publication and SQLite are separate effects.
`PublishedFileUnrecorded` identifies a completed file whose status write failed.
The file remains, transfer retry is forbidden, and other completed batch files
are still settled. Download batches have no durable queue. Audio exports in copy
mode persist the plan and per-file checkpoints in SQLite, so an interrupted
export can verify existing outputs and resume after restart.

`DownloadWorkflow` owns the single/batch shared attempt, HTTP pool, browser pass
and approved prerequisite retries. It receives copied tracks, a `DownloadRequest`,
a handle, current client/configuration access and narrow event/answer callbacks.
The pool belongs to the workflow and closes only when all submitted work settles.
`DownloadEvent` uses an operation ID and track key. The controller coalesces byte
progress and renders terminal outcomes individually. Downloaded, unrecorded,
failed, cancelled and waiting outcomes remain distinct. Unrecorded results carry
the published path. An account/profile wizard
can resume only the pending items it approved. Cancellation also waits for an
in-flight profile save. Old dialogs retain their originating cancellation event.

## Integration boundaries

- `services/playlist_csv.py` reads local provider exports. `services/youtube.py`
  overlays session metadata onto local decisions. `youtube_auth.py` handles
  read-only OAuth. API tracks are excluded from store search and summary export.
- `soundcloud.py` resolves discovery and media requests. Public transfers have
  separate sessions and parallel gates have separate cookie jars.
  `services/soundcloud_playlists.py` handles playlist writes.
  `services/unshare.py` verifies the account and full repost list, spaces
  removals and checks the result. Uncertain writes receive no automatic retry.
- `gates/` handles provider protocols and browser completion. `gate_models.py`
  contains shared typed outcomes. `services/acquire.py` coordinates downloads
  and carts. `acquire_holds.py` records uncertain effects across restarts.
- `services/store_search.py` handles Bandcamp and Beatport discovery.
  `services/purchases.py` coordinates cart batches, manual fallback and Soundiiz
  handoff. Store adapters in `stores/` handle selectors and cart verification.
- Extension 1.6.0 controls SoundCloud tabs independently. Native Messaging
  connects the extension through a local relay to `webext/link.py`. The
  background script verifies player state for mutual pause. Page scripts
  cannot issue arbitrary desktop commands. See [data flows](../PRIVACY.md).
- `http.py` checks URLs and redirects. Literal-address checks leave DNS
  rebinding as a limitation. `browser.py` handles OS handoff, `clipboard.py`
  runs clipboard processes and `private_json.py` publishes private JSON.
  `diagnostics.py` bounds external messages and redacts credentials and URLs.

See the [1.0 refactor verification record](refactor/verification.md) for historical comparisons.
