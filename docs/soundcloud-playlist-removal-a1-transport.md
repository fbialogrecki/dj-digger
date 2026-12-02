# t_3c0ed6e4 — A1 transport decision handoff

> Historical (2026-12-02): removal is now enabled over the accepted Linux transport only;
> see PROJECT_SPECIFICATION.md §10.3. The Windows/macOS analysis below still applies.

Design review only. A1 is **not accepted** and no transport was changed or
exercised under backpressure in this review. A2 only classifies an already open
modal or already open, track-header-owned More dropdown; it does not dispatch
anything. Keep the removal capability, command and UI off.

## What the current sources establish

- Attachment 60 reverse-checks against the integration tree. The board's
  comment 90 records the queued-cancellation retest as passing after that
  correction. Attachment 57 is historical evidence for the two outstanding
  close failures, not a result on this change. Comment 96 keeps zero emission
  and lifecycle progress as separate requirements.
- `dj_digger/webext/link.py`: `Listener.start` selects `AF_UNIX` or `AF_PIPE`;
  `Connection._run` authenticates and runs the receive loop. `_send_frame`
  serializes on `_send_lock` and holds `_state_lock` across `send_bytes` for
  a guarded request. Permission/hello publication and `_shutdown` need that
  state lock. Reply bookkeeping uses a separate lock, but an earlier state
  event can keep the reader from reaching a following reply. The reader can
  itself synchronously write a player replay or a desktop callback reply, so
  only moving guarded writes off the reader does not establish progress.
- `services/soundcloud_playlists.py:remove_track` pins the view/browser and
  holds `guard_soundcloud_session` around submit; that guard includes the
  credential lock and cancellation check (`services/runtime.py`). The reply
  timeout starts after `submit` returns. An uncertain dispatch already maps
  to no retry and no local success; exact ordered membership and local CAS
  must still pass after a good browser reply. Don't move the write out from
  under the credential guard without re-establishing the check at emission.
- `webext/host.py:Relay` is a separate boundary: it maps app `recv_bytes`
  messages to Native Messaging frames and relays browser frames back, using
  the cached `hello` on reconnect. Keep that framing, peer authentication,
  limits and transport pinning. Desktop admission orders events received and
  processed by the desktop; it is not proof of the browser's real-time state.

The public `multiprocessing.connection` send API offers no timeout or
nonblocking write. `poll`/`wait` are for readable connections, not an outbound
frame reservation.[1][2] CPython 3.12.13 uses a blocking socket and length-prefixed
byte stream on Unix; on Windows it uses an overlapped message-mode pipe with
`PIPE_WAIT` and waits indefinitely for an outstanding write to complete.[1]
Keeping the same `send_bytes` with a lock, moving it to a thread, or adding a
reply deadline does not make that call bounded.[1][2] On Linux, closing a file
descriptor from another thread need not end an I/O call already holding a
reference to the underlying open file description.[5] Windows' CPython close
tries to cancel a tracked overlapped send, but the OS allows a cancelled I/O
request to complete normally; cancellation does not certify no delivery.[1][8]

## Smallest candidate that preserves the emission boundary

Keep the two existing endpoint families and wire formats. Scope changes to
app-side connection emission and lifecycle; leave the relay's protocol, the
service's uncertainty policy, and the extension unchanged. Use **one serial
writer per connection, a bounded outbox, and one nonwaiting write attempt at
a time**. Reader-produced responses/replays must use nonwaiting enqueue, not
wait for that writer or a full queue. Overload must have a defined terminal
outcome, not a silent drop of an admitted request or an automatic retry.

The writer holds no state or credential lock while queued or waiting for
progress. Immediately around a nonwaiting attempt, recheck cancellation,
closed/session identity, protocol, browser instance/capability/site access,
and the pinned account/view as applicable. Preserve credential → connection
state lock order. Publish incoming `hello`/permissions under that same short
connection gate; use a pinned epoch or equivalent invalidation so a queued
approval cannot survive withdrawal followed by regrant. A queued command is
not admitted just because a worker has dequeued it. Do not have a check on
one side of a wait and an unguarded write on the other. Close must mark the
connection dead, stop future admission, settle requests/sessions, and wake
reader/writer independently of peer progress. Preserve request/callback
ordering and settle futures outside internal locks.

| Family | Candidate and constraint |
| --- | --- |
| Unix `AF_UNIX` | Keep `mpc.Listener`/authentication and the CPython length prefix. Use a connection-owned socket handle and a single per-call nonblocking `send` (Linux and Apple expose `MSG_DONTWAIT`), not `sendall`, and do not toggle the shared socket's blocking flag under `recv_bytes`.[1][3][4][11] Readiness waits and deadlines live outside the gate; allow short writes, accounting for offset. A complete valid frame is the executable command; recheck every positive-byte attempt including the final one. If a partial frame is invalidated or times out, end the stream before the tail and do not send a cancel or another frame behind the incomplete one. Initiate socket shutdown to wake blocking reads, then dispose handles with owned lifetimes.[5][9] This is a bounded writer/framing shim, not a replacement for the Unix listener or receiver. |
| Windows `AF_PIPE` | A message-mode **nonwaiting** write is the compatible candidate: Microsoft documents that `PIPE_NOWAIT` writes no bytes when pipe space is insufficient, unlike byte mode.[6] A zero-byte result is not command admission. Do not toggle pipe mode around a concurrent `PipeConnection.recv_bytes`; wait mode also affects reads. Do not pass a null `OVERLAPPED` to the current overlapped handle and assume it works.[1][6][7][10] Prefer a small app-side native pipe adapter owning its server handle and wait mode, interoperable with the current `mpc.Client` and the same HMAC/messages. Validate a synchronous `PIPE_NOWAIT` message operation and a close-wakeable bounded receive/accept loop on Windows first; use no tight polling. Verify ordinary traffic through the existing frame limit: named-pipe buffer sizes are advisory, larger reserves cost kernel memory, and a guessed buffer quota is not a readiness guarantee.[12] If this isn't compatible or bounded, stop for design review rather than silently changing the frame cap or using pending overlapped writes as though they were complete. |

Windows overlapped issue/wait/cancel is useful for I/O lifetime, but a pending
message can complete after the state gate is released. Holding the gate
until completion undermines reader progress; cancelling on withdrawal does
not prove zero emission.[7][8] Treating issue of a pending write as emission
changes the acceptance boundary and is **not** the recommendation. An inert
prepare/commit protocol with a browser-side decision might prevent remote
mutation after a refusal but still emits commands; it needs separate approval
and doesn't replace these tests. No TCP/loopback migration or new dependency is
justified at this stage.

## Independent acceptance before enablement

Use authenticated disposable local peers on both real families, with no
browser or provider traffic for the transport checks. Observe peer receipts
and the listener's processed state independently; never infer either from a
sender's success or timeout. Make ordering observable with events, bounded
waits and a positive control; an unreached barrier is a failed test setup.

| Case | Required observations |
| --- | --- |
| Positive path | One exact guarded command at the peer and one correlated reply; no duplicate, framing regression or change in ordinary commands. Relay interoperability, authentication/reconnect and maximum supported ordinary messages still work. |
| Invalidation before emission | Independently observe processed permissions withdrawal, capability loss or changed instance while the command has not emitted. After releasing it, count **zero complete removal commands and zero cancel commands**, no leaked pending entry and zero simulated counter changes. Test user cancel before admission separately. Before any accepted bytes, count zero request bytes as well. Cancellation before admission must be distinguished from an I/O failure of unknown extent. |
| Partial output / uncertainty | Unix: report any prefix bytes separately, shut down without a final executable frame if invalidated between chunks; prove the peer did not decode a removal or receive a cancel. Never claim zero bytes in this case. If the owner requires all-or-none *bytes* up to completion as well as zero commands, an existing byte stream cannot give that guarantee with ordinary sends: keep A1 blocked for an explicit protocol/transport decision. Windows: zero/no space and full completion are distinct; a pending or ambiguous completion is not proof of zero bytes or commands. |
| Progress and close | While outbound progress is unavailable, an inbound state change and a following unrelated reply must both be handled before the peer is allowed to resume. Separately, close must return, end the session and settle outstanding requests within the agreed deadline before the peer reads again **or disconnects**; check reader/writer disposal and no later traffic. Don't accept mere return from `close` if background I/O still has an uncancelled command to deliver. |
| Emission wins | Observe one receipt before revocation/cancel, then lose the reply. A best-effort cancel is counted separately and cannot undo the receipt. No resubmit/local success. In subsequent offline staged integration, a fake mutation sink is a separate counter from receipts; only the unchanged independent provider postcheck and local CAS can establish success. |

**Decision/input still needed:** approve the nonwaiting-adapter direction,
then establish native Windows (and macOS Unix) behavior and budgets before an
implementation is accepted. If strict all-or-none bytes or a Windows pipe
adapter is out of scope, leave A1 blocked rather than weakening acceptance.
Comment 97 removes the need to ask the user to recapture the public track
More structure. Its anonymous sample and the separate modal fragments don't
prove the signed-in opener-to-dialog transition, selected-to-unselected
transition or any remote effect. These must not be inferred from A2's
reconstructed offline wrappers.

## Sources

[1] https://raw.githubusercontent.com/python/cpython/v3.12.13/Lib/multiprocessing/connection.py — CPython 3.12.13: multiprocessing.connection implementation
[2] https://docs.python.org/3.12/library/multiprocessing.html — Python 3.12: multiprocessing Connection API
[3] https://pubs.opengroup.org/onlinepubs/9799919799/functions/send.html — POSIX send: readiness, nonblocking I/O and return counts
[4] https://man7.org/linux/man-pages/man2/send.2.html — Linux send(2): per-call MSG_DONTWAIT
[5] https://man7.org/linux/man-pages/man2/close.2.html — Linux close(2): outstanding I/O on other threads
[6] https://learn.microsoft.com/en-us/windows/win32/ipc/named-pipe-type-read-and-wait-modes — Microsoft: named pipe message and wait modes
[7] https://learn.microsoft.com/en-us/windows/win32/ipc/synchronous-and-overlapped-input-and-output — Microsoft: synchronous and overlapped pipe I/O
[8] https://learn.microsoft.com/en-us/windows/win32/fileio/cancelioex-func — Microsoft: CancelIoEx cancellation and completion
[9] https://docs.python.org/3.12/library/socket.html — Python 3.12: socket lifecycle and shutdown
[10] https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-writefile — Microsoft: WriteFile and buffers/overlapped handles
[11] https://raw.githubusercontent.com/apple-oss-distributions/xnu/main/bsd/sys/socket.h — Apple XNU: socket flags including MSG_DONTWAIT
[12] https://learn.microsoft.com/en-us/windows/win32/api/namedpipeapi/nf-namedpipeapi-createnamedpipew — Microsoft: named pipe buffer quotas and allocation
