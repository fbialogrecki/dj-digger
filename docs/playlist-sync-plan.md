# Two-way SoundCloud playlist sync: plan and what was built

Status 2026-12-03: built offline in the work tree, uncommitted; the shipped contract is in
PROJECT_SPECIFICATION.md §10.3 and §13.2. Not verified against a live account (no live write was allowed).

## Built differently from the design below

- **No outbox table, no schema v6.** Pending work is derived from rows that already exist and commit with
  each edit: a local SoundCloud addition the last server list lacks is a pending add; a removal marker for a
  track the list still holds is a pending remove. `db.remember_collection` settles agreed intent whenever a full
  server list is stored. This avoids migrating the owner's real database and cannot drift from the edits.
- **Review dialog** is the existing question dialog (Sync with SoundCloud… in the playlist menu), not new QML.
- **No push loop in the background.** Pushes happen right after the user's own edit (Remove, Send to) or from
  the Sync dialog; a failure stops and the rest stays derived-pending.
- **Windows/macOS removal works through the API** (decision 6). Only the browser fallback needs the bounded Linux
  transport; there a removal SoundCloud refuses through the API is left to the user. Lifting that is the separate
  A1 transport project.
- **One Remove** (decision 7): the separate "Remove from SoundCloud playlist…" entry and the Ask/Off choice for
  removals are gone.

## Owner decisions (2026-12-02)

1. Local **Remove propagates** to SoundCloud (same sync setting as additions: automatic / ask / local only).
2. Removal must work when the SoundCloud playlist **changed meanwhile** (other adds, removals, reorders).
3. The write path must be **independent of SoundCloud's interface language**.
4. Playlists added through a **private share link sync when the signed-in account owns them**.
5. ~~**No PUT** of the whole track list through the API.~~ Reversed on 2026-12-03 (decision 6).

## Owner decisions (2026-12-03)

6. **Writes go through the API without the browser:** GET the playlist, change exactly one track, PUT the whole
   track list, GET again to verify, one track at a time. The browser extension is only the fallback when the API
   definitively refuses, and it starts the "Open links in" browser when no extension is connected.
7. **One Remove** always removes here and, for an owned SoundCloud set, on SoundCloud too (not the sync setting).

### Request shape (read 2026-12-03 from SoundCloud's public web bundles, GET only)

- `a-v2.sndcdn.com/assets/55-7db75230.js`, endpoint table: `playlistUpdate: {method: "put", service: "api-v2",
  path: "playlists/:id"}`; playlist model `saveOrder`: `save({}, {url: saveUrl(), data:
  JSON.stringify({playlist: {tracks: soundsCollection.pluck("id")}}), contentType: "application/json"})`.
- `2-84464a6e.js`, the add-to-playlist row button: `addSound`/`removeSound` on the playlist model, then
  `saveOrder()`. SoundCloud's own panel therefore PUTs the whole list it loaded, possibly minutes earlier.
- `56-e9f98caf.js`, ajax prefilter for api-v2 URLs: `Authorization: OAuth <token>` and query `client_id`,
  `app_version`, `app_locale` (the desktop sends `client_id` only, as for its reads). No other header is set for
  api-v2 (`X-Session-Override` only with a staging override token); a 403 may be a DataDome challenge.
- The model drops `tracks` from the PUT's reply, so the desktop verifies only with a fresh GET.

### How each "Why not PUT" risk is handled

- Lost updates: the list is read, changed by one track and sent in one request with nothing in between; the read
  after the write reports tracks that vanished and nothing writes them back. An add elsewhere between the read
  and the write is still overwritten without a trace (no If-Match); that residual risk is in §13.2.
- Blast radius: the read is refused unless it is complete (`track_count` equals the rows, no `next_href`), owned,
  the right permalink and within 500 tracks; the new list differs by exactly one ID; no-ops are not sent.
- Credentials: the existing SoundCloud login (keyring/`auth.json`, §9.1) is sent only to the fixed api-v2 host,
  without redirects; nothing logs the token or the request URL.
- Unofficial endpoint, rate limits: one request per track, never retried; a 429 stops and shares the read pause;
  an uncertain answer (timeout, 3xx/5xx, wrong state afterwards) is reported and nothing else is tried. Only a 4xx
  with the playlist verified unchanged goes to the browser extension.
- Move between playlists: the desktop has no move (Send to copies); quick add's move on soundcloud.com stays in
  the user's own tab.

## Why not PUT (2026-12-02; superseded by decision 6)

`PUT /playlists/<id>` replaces the whole track list in one request.
- Lost updates: SoundCloud's API v2 has no ETag/If-Match, so a list computed a second earlier silently erases a
  track added meanwhile on the phone or website. Exactly the concurrent case decision 2 requires us to survive.
- Blast radius: one stale, truncated (paged list, 500-track limit) or buggy request can empty or scramble a
  playlist. A per-track panel click can at worst toggle one track, and it is verified before the next one.
- Credentials: the app would have to hold and use a write-capable OAuth token outside the browser. Today the
  desktop only reads; writes happen in the user's own signed-in browser, which SoundCloud itself validates.
- Undocumented, unofficial endpoint: shape and rate limits can change without notice, and automated bulk
  writes look like a bot to SoundCloud.
Cost of the chosen path: slower (one tab step per track) and DOM-dependent; decision 3 removes the language part.

## Design

**Merge base.** The crate's `record.tracks` is the last server list seen. Local intent is
`removed_track_keys` plus local playlist additions. A pull computes three-way: base, local, remote.

| Base | Local | Remote | Result |
| --- | --- | --- | --- |
| in | removed | in | pending remote **remove** |
| out | added | out | pending remote **add** |
| in | kept | out | removed on SC: drop locally (no longer hidden) |
| out | – | in | added on SC: add locally |
| in | removed | out | both removed: done, clear intent |
| out | added | in | both added: done, clear intent |

**Outbox.** New table (schema v6) `playlist_sync_ops(source, track_key, op add|remove, state
pending|sending|uncertain|failed, reason, created)`, written in the same transaction as the local edit, so a
crash or an offline app never loses intent. Pre-existing edits (your diverged playlist) have no synced bit: on
first run they go to the review dialog, never straight to SoundCloud.

**Push loop**, one op at a time, per playlist under the existing refresh lock:
1. Re-read the playlist (GET). If the op is already satisfied (decision 2), mark done without a click.
2. Mark `sending`, dispatch `writeTrack` / `removeTrack` to the extension.
3. Re-read and verify **only the target track's membership**; other changes in the list are tolerated
   (decision 2; replaces today's exact-order check). Duplicates of the target: refuse and leave for review.
4. Compare-and-swap commit, clear the op. Unclear outcome → `uncertain`, never retried automatically.

**Language independence (decision 3).** Replace label checks (`Dodano`, `Usuń`, `Dodaj do playlisty`) with
language-neutral hooks: row state from `sc-button-selected` and the API membership read before/after (the
source of truth), row identity from the playlist link `href`. The new layout's "+" is found today only by its
Polish `aria-label`; needs a neutral hook (icon, position next to the like/repost group, or the modal it opens).
Requires one read-only look at the new layout in a second language before building; changing SoundCloud's
language may be an account setting, so it needs the owner's consent.

**Private share links (decision 4).** Sync when the resolved playlist's `user_id` equals the signed-in
account. The secret token stays in the database only (never logs, hints or tab URLs beyond the write itself).
Open check: whether the panel row's `href` for a private set is the plain permalink; match by playlist id if
not.

**Review dialog** (once for existing divergence, then only for conflicts): Add on SC / Remove on SC /
New from SC / Removed on SC / Conflicts / Keep local only, with per-row choice and a summary count.

## Phases

1. P1: pull stops hiding SoundCloud-side removals; three-way merge on pull (no writes).
2. P2: outbox table + review dialog; local Remove enqueues (decision 1).
3. P3: push loop with target-only verification (decision 2) and owned private sets (decision 4).
4. P4: language-neutral selectors (decision 3) after the read-only second-language check.
Each phase ships with offline tests counting actual writes; no live write without the owner's consent.
