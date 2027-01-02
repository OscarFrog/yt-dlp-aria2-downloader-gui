# Architecture

This document is the current technical map of
`yt-dlp-aria2-downloader-gui`. It explains how components interact and where
the security and lifecycle boundaries live. Use `REPOSITORY_FILES.md` for the
path-by-path inventory, `TESTING.md` for validation procedures, and the READMEs
for user-facing behavior.

## System overview

The project is a GNU/Linux desktop application with a Bash CLI engine, a Zenity
front end, private Python helpers, managed per-user runtimes, native
RPM packages, and GitHub Actions release automation.

```mermaid
flowchart TD
    desktop[Desktop entry or packaged GUI command] --> gui[download-video-gui.sh]
    portable[Portable GUI invocation] --> gui
    launcher[install-gui.sh] --> launcher_helper[private-launcher-manager.py]
    launcher_helper --> xdg[Anchored per-user XDG launcher files]
    cli[CLI or packaged CLI command] --> engine[download-video.sh]
    gui --> engine
    gui --> monitor[progress-monitor.sh]
    monitor --> zenity[Zenity progress dialog]
    engine --> runtime[runtime-manager.sh]
    runtime --> ytdlp[Verified yt-dlp runtime]
    runtime --> deno[Verified Deno runtime]
    engine --> plan[yt-dlp metadata plan]
    plan --> helper[private-aria2-plan.py]
    helper -->|direct HTTP or safe HTTPS| aria2[aria2c private staging]
    aria2 --> commit[Validated helper commit]
    commit --> replay[yt-dlp load-info post-processing]
    helper -->|native or fragmented transport| native[yt-dlp native download]
    replay --> normalize[Normalized final path]
    native --> normalize
    normalize -->|YouTube HLS profile| remux[FFprobe guards and FFmpeg remux]
    normalize -->|Other profiles| validate[Final FFprobe validation]
    remux --> validate
    validate --> result[Final media and private result record]
```

`src/download-video.sh` is the single source of truth for application version and
download behavior. The GUI collects a request and supervises the engine; it
does not implement a second download pipeline.

## Entrypoints and installed layout

In the source tree, keep the application entry points and their private
helpers together in `src/`. Resolve the portable icon and public keys from
`packaging/` at the repository root. The RPM still installs the programs
side by side in its private directory. The standalone Fedora installer and
its public key remain adjacent release assets.

| Interface | Source | Installed form | Responsibility |
| --- | --- | --- | --- |
| Graphical | `src/download-video-gui.sh` | `/usr/bin/yt-dlp-aria2-downloader-gui` symlink | Collect one request, supervise it, render progress, and report the result |
| Command line | `src/download-video.sh` | `/usr/bin/yt-dlp-aria2-downloader` symlink | Validate inputs and runtimes, select transport, download, validate, and publish one result |
| Portable launcher management | `src/install-gui.sh` plus `src/private-launcher-manager.py` | Run from a Git checkout or ZIP | Validate the request, then install or remove the current user's desktop launcher through anchored filesystem operations |
| Fedora bootstrap | `src/install-fedora.sh` | Published beside release packages | Authenticate a release RPM on Fedora 45, install dependencies and the package, then prepare managed runtimes |

The engine, GUI, progress monitor, runtime manager and Fedora installer select their own
exit statuses for invalid input or failed startup. A failed diagnostic write
must preserve that decision. Isolate the stderr writer from SIGPIPE without
changing signal handling in the parent or its workers. The same rule applies
to fallback dialog messages, transfer failures, recovery notices and EXIT
warnings. Record an HLS cleanup veto before reporting the mismatch.
After successful publication and any requested receipt, isolate the final
human notice from write failures and SIGPIPE. Machine mode uses the isolated
stderr writer. For ordinary stdout, the engine retires the worker escalation
handler for CONT after the last worker is gone. It catches PIPE only for
this write and suppresses the builtin's own diagnostic so TERM can interrupt
the write even when stdout and stderr share a full pipe. Preserve the
download status and EXIT cleanup. Explicit help and version requests still
require delivery on stdout. Machine progress records retain their own
delivery rules.
Closing the Zenity reader ends the monitor normally on SIGPIPE. If the
parent ignored SIGPIPE, the monitor checks the pipe for reader loss after
a failed write. Other progress output failures return 74, including a full
capture or a full nonblocking pipe with a live reader. The monitor never
sets the download worker's status. A broken diagnostic sink during startup preserves
status 2 for invalid inputs or 66 for an unavailable log, including a
failed open after a successful readability check.
Requested help on stdout
and machine-readable outputs retain their own delivery contracts.

Native packages keep implementation files under a private libexec directory.
`packaging/install-tree.sh` creates the shared RPM payload, public symlinks,
desktop entry, icon, manpages, and user documentation. Python helpers remain
mode `0644` and are invoked explicitly with `python3`; they are not public
commands. The aria2 and timed-process helpers belong to the native package
payload; the launcher helper is specific to ZIP and Git installations.

The portable desktop entry uses the RPM entry's localized names, keywords,
categories and startup notification setting. Its stable per-user launcher
path is a single string in `TryExec` and a quoted command in `Exec`.

The installer checks the resolved data path before dispatch. When
`XDG_DATA_HOME` is unset or empty, it checks `$HOME/.local/share`.
A relative path in either case fails with status 1.

The portable launcher manager requires the data root and managed directories to
be owned by the current user and not writable by group or others, rejects the
filesystem root, rejects data paths that are not valid UTF-8 desktop-entry
input, and opens every `XDG_DATA_HOME` component with
`O_RDONLY|O_DIRECTORY|O_NOFOLLOW`. Parents must be readable and searchable.
Directory creation, opening and lock failures use a numeric errno and symbolic
code when available. The same applies to asset opens and backup link failures.
Keep the operation on the original OS error through rollback and cleanup.
This covers inspecting a child directory, preparing the desktop entry or
icon and publishing the link, icon or desktop entry. The helper reports
the failed operation with status 70.
Do not include the underlying exception text in these diagnostics.
When a second open fails for lack of resources, I/O or access, report that
the identity could not be confirmed. A missing entry or mismatched inode
still produces the path-change diagnostic.
Every ancestor, including the intermediate icon
directories, must be owned by root or the current user; group/other write
permission is accepted only with sticky protection. This ancestor exception
does not relax the stricter ownership and mode checks on the data root and
managed leaves. Each parent is checked before creating a child, and each opened
child is checked after its device/inode binding. It holds the data root and each
managed directory open for the complete transaction. Install and uninstall take
one exclusive advisory lock on that anchored data-root inode before opening managed
directories, serializing cooperating transactions without a removable
lockfile; lock acquisition is bounded. The helper also opens and retains the
regular executable GUI target,
then revalidates its identity and executable mode before success. Python
`dir_fd` operations perform staging, validation, publication, and known-file
removal. Desktop validation has bounded time and captured output. Private hard
link backups in each destination directory allow every already-attempted leaf
publication or removal to roll back in reverse order when a later step fails.
Each new backup uses `<prefix>recovery.<24 hex digits>.backup` from creation.
The owning transaction removes it after commit or successful restoration.
When publication or removal fails before changing the original, replacing
it with a hard link to itself leaves both names in place. The transaction
reports a failure to remove the extra name as a backup cleanup warning.
It leaves backups for unconfirmed restorations untouched.
Later sweeps never claim them. A rollback warning means restoration could
not be confirmed. A final check can fail after the original is back in
place. If restoration or cleanup fails, or the process
dies abruptly, a hidden copy may remain for manual recovery. Earlier
`<prefix><24 hex digits>.backup` files carry no restoration status and
remain subject to the historical cleanup rules.
The full path chain and strict managed-directory policy are revalidated before
stale cleanup, before publication/removal, and during final validation; refusal
never attempts to repair permissions on an unsafe ancestor. A refusal before
stale cleanup preserves the pre-existing temporary artifacts as well as the
managed leaves.
Inspections close their temporary descriptors exactly once. A failed close
after a successful inspection reports an I/O failure. After a failed inspection,
the original error takes precedence and the close failure is a warning.
The Bash entrypoint isolates diagnostic writes so a closed descriptor or a
broken pipe cannot replace the original refusal. It supervises the Python
helper and keeps ordinary helper failures normalized to status 1.
When only the helper returns 129, 130, 137 or 143, the wrapper reports
that code and returns 1. The files may already have changed. A status of
137 can also arise from an abrupt termination before cleanup. The wrapper
reports the status without inferring the cause. HUP, INT and TERM
received by the wrapper retain their public 129/130/143 statuses. Before forwarding
TERM the wrapper checks the requested PID and direct parent in the complete
procfs stat record.
The process name may contain a newline or a closing parenthesis. A failed
read permits one fresh check. Neither an unverified PID nor an observed
non-child is signalled. The isolated signal sender checks its own parent,
opens a Linux pidfd and rechecks the target's PID, direct parent and start ticks.
Only that descriptor can receive TERM. A changed identity or unavailable
pidfd operation never triggers a numeric PID fallback.
Once the helper has started and cancellation is pending, the wrapper
ignores further HUP, INT and TERM while checking identity and starting
the sender. The sender inherits this protection from creation. The wrapper
restores its handlers even when the identity check refuses delivery.
A signal that interrupts the first handler before it records the status
leaves that handler in control. Later requests cannot change the status
or start a second cancellation.
During registration the first signal is deferred. The wrapper disables
inherited job control locally before starting the helper. Otherwise Bash
can report a stop status even with `wait -f` when the helper resumes and
exits before Bash processes both changes. The helper stays in the wrapper's
process group and owns its transaction until it terminates. The wrapper
uses `wait -p` with the exact child PID and restores shell options on return.
With job control already disabled, adding `-f` can leave Bash 5.3.15
repeating a missing-process diagnostic inside the builtin after SIGKILL.
The wrapper resumes an interrupted wait even if procfs was unreadable.
Persistent observation failure can prevent cancellation, so the helper may finish normally while
the wrapper preserves the requested signal status.
A late signal can also leave the wrapper reporting 129, 130 or 143 after
the helper has committed the transaction.
The Python helper installs its own handlers for HUP, INT and TERM even
when it inherits an ignored disposition, including an ignored HUP.
The Python handler records the first request without
raising at an arbitrary bytecode; explicit checkpoints convert it into a
transaction exception only after the affected resource is registered. Later
catchable requests leave that first flag unchanged and return without mutating
signal dispositions until bounded validator termination, rollback,
temporary-artifact cleanup, and descriptor cleanup complete, so interruption
cannot publish only a subset of the three managed leaves. The validator
uses a poll-based selector for the nonblocking pipe, including descriptors
above 1023. Readability and hangup both require a read. Only an empty read
establishes EOF. Validator cleanup
observes child exit with `waitid(WNOWAIT)` without releasing the leader's PID.
It sends KILL only while that unreaped child still anchors the private session.
After the original group signal, even if the group disappeared, it inspects
the entire SID. A member in a different group receives KILL through a pidfd
only after a second SID and start-time check. A terminal leader with other
threads still counts as busy. Two successive scans must find no live member
before normal collection and pipe closure. A failure to confirm this within
the cleanup deadline still requires an attempt to collect the direct child.
Group inspection requires a PID-prefixed, LF-terminated stat record with
decimal group, session and start fields. A truncated SID cannot exclude a
member from the group. ESRCH or the kernel's transient reap tuple allows a
single fresh read. Only a missing path establishes disappearance.
Capture, exit observation and deadline failures retain priority over later
group and wait errors. If the clock fails while waiting after EOF,
the launcher still attempts to stop the session, collect the child and
close the pipe. A signal ending only the validator yields no verdict.
The helper reports the signal number and keeps validation status 65
(wrapper status 1). A positive exit code remains a validation failure.
A failed wait still closes the capture pipe. Neither
closing it nor reporting a warning establishes successful child reaping.
This covers descendants retaining stdout or the directory FD in the validator
session. A process that creates a separate session is outside this contract.
Once all mutation,
cleanup, and diagnostic work is finished, the helper atomically enables
immediate delivery and its process entrypoint covers the final function-return
window.
Launcher transaction diagnostics are best effort on stderr. A missing
or broken stream must preserve the outcome and pending signal, keep stdout
free of diagnostics and let rollback and descriptor cleanup finish.
The launcher reports a committed installation, removal or confirmed absence
on stdout. These messages are informational. A missing or broken stdout
must preserve the transaction result and any pending signal through
interpreter shutdown. Transaction errors retain their diagnostics and status.
An absent optional branch remains represented by `None` only at orchestration
boundaries; backup and rollback helpers explicitly reject or skip it so Python
can never reinterpret it as the process working directory.
Installation checks the link type before setting launcher directory permissions
or clearing stale entries and checks again after the sweep.
Before the uninstall sweep or any backup, check that an existing `launch`
entry is a symbolic link, as required at installation. A conflicting file
or directory stops the transaction before removal of any launcher component.
An absent link or an absent launcher directory permits partial cleanup.
Uninstall attempts removal and rollback only for entries that had a backup.
A missing entry has no prior contents to remove or restore.
Stale cleanup recognizes only the current and legacy private token formats.
After that sweep, transaction cleanup owns a launcher stage only once its
`mkdir` succeeds, even if opening the new directory subsequently fails.
A name collision leaves the existing directory and its contents untouched.
File-shaped artifacts are never treated as directories. A launcher stage's
contents are inspected and removed non-recursively only when its mount identity
matches the parent and they contain at most the single expected `launch`
symlink. When mount identity is unavailable, content is preserved and only an
already-empty stage may be removed with `rmdir`; unknown contents are always
preserved. Renaming the validated root and replacing its pathname during an
operation therefore cannot redirect mutations into the replacement tree; root
identity is checked both around managed-directory validation and last, and a
rejected install restores its prior managed leaves.

The advisory lock coordinates invocations of this helper; it is not a security
boundary against an unrelated process running as the same UID, which retains
normal authority to mutate its own files after the helper's final checks. The
closing validation sequence checks target, managed paths, target again, and the
visible data root last to cover mutations during the transaction without
claiming post-return immutability.

## Graphical session lifecycle

`src/download-video-gui.sh` supervises one download session:

1. Resolve physical GUI temporary, XDG configuration, and state paths; accept
   only system/current-user-owned chains whose shared writable components use
   sticky-bit protection; and validate required host commands, adjacent engine
   files, and `setsid` capabilities. Unsafe optional roots fall back to the
   independently validated standard locations. Before exporting the GUI
   temporary root, require the allocator to succeed and emit exactly one
   LF-terminated absolute path in fewer than 65,536 bytes including the LF.
   Reject NUL or extra lines before shell substitution can discard them.
   Apply the same record limit to `locale charmap` for Zenity. Require one
   nonempty line on stdout, no stderr bytes and status zero. A failed
   session probe stops startup with 69. A failed fallback probe rejects only
   that candidate. Change character encoding only for the Zenity child.
2. Load `gui.conf` only when it is a regular non-symbolic-link file within the
   64 KiB and 128-line limits. Require EOF at the measured byte count and
   reject embedded NULs before applying either preference. Split each line at
   its first equals sign and compare keys and profiles case-sensitively.
   Failure to reopen or write the settings staging file preserves the
   previous preferences. Report it after restoring signal handling and
   continue with the current request even if stderr has lost its reader.
   Before trimming the URL, reject raw ASCII controls, including line
   breaks. Use the same C.UTF-8 space class as the engine for trimming and
   syntax, with literal lowercase schemes even under inherited nocasematch.
   Scope the locale to parsing so the dialogs keep the session locale.
   Only a valid entry updates the request. Classify its normalized host
   with the engine's exact YouTube host set, and offer exactly two profiles:
   authenticated Firefox HLS video and native audio for YouTube, complete MKV
   video and native audio for every other host. Accept only an exact match
   for one of the two displayed rows. A remembered audio profile stays
   selected; every other saved value, including absent or invalid preferences,
   selects the compatible video profile for the current URL. When no saved
   directory is usable, accept an XDG suggestion only after a successful
   probe and one complete path record under the same byte limit as the
   allocator. Try Downloads before Videos, then the home defaults.
   Collect the destination,
   then persist only the destination and selected compatible profile; never
   persist the URL.
3. Create a private temporary session containing a mode-`0600` URL file, live
   log, result record, and process-group record. Register the session directory
   and live log only after GNU `mktemp` succeeds and emits one complete path
   under the intended parent. Check the name, type, owner and private mode.
   The new log must be empty with a single link. Replay a pending signal
   after accepting or rejecting each path. This assumes a trusted allocator
   and does not protect against a later replacement by the same UID.
4. With shell job control explicitly disabled, start `src/download-video.sh` as the
   directly supervised leader of a dedicated session using no-fork
   `setsid --wait`; the registered PID, PGID, and SID are therefore identical.
   The GUI passes the URL through `--url-file`. Both entry points disable
   automatic export and strip inherited export attributes from request
   variables before assignment to keep the address out of child environments.
   For videos outside the track catalogue workflow, audio can confirm the
   expected end when video packets cannot.
   The engine stages an empty `.audio-tail` directory next
   to the receipt in the private GUI session before publishing the receipt.
   A late cancellation can then still show the warning on confirmed success.
   Only the success dialog checks the marker. It uses fixed text and ignores
   log messages. The CLI warns on standard error after publication.
5. Feed the private live log to a separately supervised
   `src/progress-monitor.sh`, which emits Zenity's numeric/text protocol through a
   private mode-`0600` FIFO. Before launching either child the GUI opens
   both directions on one descriptor. Each child reopens its own direction
   through `/proc/self/fd` and closes the inherited descriptor. The parent
   closes its copy after registering both PIDs, before replaying signals.
   Neither open depends on the other child surviving to its first redirection.
   Initial refusal requests worker shutdown before any error dialog. An
   unconfirmed stop goes directly to EXIT cleanup with the worker registered.
   EOF still requires the last writer to close.
   The monitor receives no dedicated URL argument,
   but can read URLs present in the raw log; it belongs to the same private
   session trust domain. It renders parsed progress fields, not arbitrary log
   lines. Only separately sanitized snapshots are offered for viewing or
   published in the persistent log directory; an unconfirmed shutdown can
   separately require preservation of the private live session.
   When appending a child diagnostic, measure the private tail snapshot
   including one extra byte. Drop its first line above 64 KiB even if the
   producer crossed the limit after the initial file check. Discard a copy
   whose bound cannot be established. Redirect shell diagnostics before
   opening the append target or either Zenity capture file. A broken
   stderr cannot replace the original dialog error with SIGPIPE.
6. Run captured Zenity dialogs as registered children with 64 KiB in-memory
   ingestion bounds. Record the private capture directory's device and inode
   before writing. Read stdout under a byte limit even after measuring it.
   Reject NUL, a changed byte count or a failed read without returning a
   partial answer. Strip one terminal LF for a successful folder choice
   and at most one for URL entry so validation can see extra line breaks.
   Other text loses all terminal LFs. A capture error sets dialog status 70
   so callers can report their own failure and preserve its exit status.
   For captured dialogs and both progress readers, set up the streams in
   the child before replacing it with Zenity. A failed redirection exits
   with 70. This keeps the original child PID and prevents an open error
   from being interpreted as Cancel (1).
   If removal fails, keep that registration for the next
   dialog or EXIT. Refuse a new capture or re-exec while ownership or removal
   is uncertain. If capture or session cleanup blocks New download, report
   the saved file and the failed restart. Preserve the cleanup status and
   let EXIT retry. A blocked capture can leave only the stderr fallback.
   This check detects a replaced directory at inspection time
   and does not exclude a concurrent same-UID rename.
   After session cleanup, check for Bash and a readable regular GUI script
   before handing off New download. Report the saved file and return 127
   for a missing program or script, 126 for an unusable script. A change
   after this check can still prevent the next interpreter from starting.
   A separate temporary diagnostic owns one private directory and its
   single-link `diagnostic.txt`. Record both devices and inodes, plus birth
   times where supported. Write the sanitized text through the original
   creation descriptor. Recheck before offering the viewer, after the
   question and before unlinking. Remove the empty directory with `rmdir`.
   Preserve foreign entries and keep an incomplete removal registered for
   EXIT. These are point-in-time checks. They cannot exclude a concurrent
   rename, inode reuse without a distinct birth time or in-place edits.
   On cancellation, HUP, INT, TERM, or failure, signal and
   reap Zenity and the monitor, and stop the worker's consumers before retiring
   the engine. Record each dialog and monitor start time before replaying
   deferred signals. Require the same direct child and start ticks before
   delivery, then recheck the ticks and session through the pidfd helper.
   A missing identity or a refused send never permits a numeric fallback.
   Before waiting for Zenity or the monitor during bounded shutdown,
   confirm process directory absence after a failed `kill -0`. For a terminal
   leader, require two matching inventories of terminal tasks.
   After normal progress-dialog closure, allow the monitor up to twenty
   100 ms pauses and a final observation before bounded shutdown. Collect
   its natural status only after confirmed termination. Failure to confirm
   exit or to pause is a technical error even if cleanup later succeeds.
   The monitor waits for its foreground 400 ms idle timer before handling
   HUP, INT or TERM (129, 130 or 143). The GUI requests TERM. The timer
   inherits neither the open log nor the progress channel. A failed timer
   preserves its own status. After normal dialog closure the GUI reports
   the monitor failure. Otherwise the dialog outcome retains priority.
   A monitor failure after normal closure, a dialog timeout or another
   technical dialog error yields status 1. Advise checking the destination
   before retrying because the worker may already have saved the file.
   After a normal dialog and monitor exit, the same advice applies if
   the worker wait expires or its exit status is unavailable. A later
   successful stop cannot erase the timeout. Only Cancel can be reconciled
   with a completed download.
   When a startup group error, monitor failure, technical dialog error or
   worker wait timeout coincides with an unconfirmed worker stop, the GUI
   warns that a download may still be active. A monitor failure alone
   cannot trigger that warning.
   This ordering covers signals Bash can catch, excluding forced KILL and
   dispositions already ignored on entry.
   Graceful delivery targets the authenticated session leader's group
   through its pidfd, with independent checks for other members. KILL
   escalation under `WORKER_ENGINE_SUPERVISION` starts with a CONT request
   if the GUI can identify the engine. Otherwise the GUI can
   act on targets it authenticates individually. Both paths require two
   matching thread inventories before sending KILL. If retirement fails
   after STOP, the helper tries to resume the process with CONT. Neither
   path sends KILL to the whole worker group. If bounded waits
   cannot confirm shutdown, the GUI preserves its private session and reports
   the uncertainty; the admitted engine retains its reservation descriptors.
   A lost leader or unreadable descendant token revokes signaling authority,
   not the observation-only cleanup veto. The GUI checks both the group and
   the session in two complete, matching inventories. ESRCH for the original
   group allows empty inventories. Any remaining members must be revalidated
   as zombies. Neither observation grants permission to signal the group.
   During ordinary cleanup, if the tree appears inactive and both worker
   and group IDs remain registered, repeat an inconclusive exit check once.
   A second veto keeps the identities and private resources intact.
7. Require a successful worker and a private record naming a valid final path.
   A no-fork worker may finish before the GUI observes its group. If startup
   reports an early exit and the tree appears inactive, the GUI can repeat
   the complete observation once before giving up on the child's status.
   A second inconclusive check still prevents collection. Only the
   early-exit verdict with confirmed shutdown, collected status zero and an
   exact published launch PID may go directly to normal result validation.
   This grants no signaling authority. Videos awaiting a track selection
   still require that choice before completion.
   If the analysis dialog closes successfully before the GUI confirms
   the catalogue, report a nonzero engine status only after confirmed
   shutdown and collection. Repeat an inconclusive observation once.
   Otherwise report that the catalogue could not be confirmed. The file
   may already exist when the dialog check fails. The GUI returns 1 for
   either failure.
   A late Cancel may also accept a collected status of 143 after confirmed
   shutdown and path resolution. A readable record never turns a missing
   status or a technical failure into success. If the worker returns zero
   but the final path cannot be confirmed, advise checking the destination
   before retrying, even when the worker finished before the progress dialog.
   The completion dialog offers Open folder, New download and Close.
   Only a diagnostic dialog can offer View log. If log removal fails, the
   cleanup warning and viewer must preserve the original completion choice.
   New download requires an exact label even under case-insensitive matching.
   Open folder requires status zero and an empty response.
   Once the final path is confirmed, a timeout or technical failure of the
   completion dialog leaves the download successful. The diagnostic tells
   the user the file was saved. Ignore any button text from the failed dialog.
   The engine, GUI and progress monitor count the
   bytes read including actual LF separators and compare against the size of
   the regular record. A NUL silently skipped by Bash must invalidate the
   record. The last nonempty line may lack a final LF. Compare the canonical
   destination prefix including its slash byte for byte, even under inherited
   case-insensitive shell matching. The root directory admits any absolute path
   that passes the remaining checks.
   Retain a sanitized diagnostic log only when useful;
   when its source exceeds 8 MiB, discard the first potentially partial tail
   line before URL redaction and abandon retention if no useful safe payload
   remains. After validating the state directory's owner and mode, assemble the
   payload in a hidden private staging file and reserve space inside the same
   8 MiB limit for a final section containing the future file's exact basename
   and canonical absolute path. Compare that section byte-for-byte, publish the
   completed inode atomically without overwriting, and revalidate identity,
   containment, ownership, mode, type, and size before viewing. Keep the
   staging inode open through the publication decision. Write only through
   that pin, verify the exact assembled size, and recheck the directory and
   inode before renaming, advertising or unlinking a log. This detects
   observed replacements without making pathname operations atomic against
   another writer with the same UID. Failure to unlink a private session
   diagnostic must still allow error reporting and session cleanup. Every
   interactive error with such a safely retained diagnostic uses one shared
   View log/Close path. Pre-session Zenity failures with bounded technical
   output use that same dialog with a mode-`0600` diagnostic inside a private
   temporary directory, then remove it immediately after the interaction. The
   GUI never falls back to the private raw worker log.
   Pruning uses case-sensitive log patterns in an isolated shell scope.
   Missing matches are harmless. The caller's glob options and ignore list
   cannot widen the set of removable files or suppress eligible names.

`LOG_FILE` always identifies the private live session log;
`RETAINED_LOG_FILE` identifies a separate sanitized point-in-time snapshot.
The worker appends to the initially empty log so that a late write cannot
overwrite a diagnostic appended by the GUI. Writes from the two producers
can still interleave.
Retention does not unlink or retarget the live path. If worker or GUI-child
shutdown remains unconfirmed, cleanup preserves the session and live log, so
later producer writes remain accessible by the same path. Only confirmed
shutdown permits normal session removal; the snapshot is not automatically
refreshed and does not claim to contain later writes.
If a snapshot copy, window trim or redaction fails with a deferred GUI
signal, confirmed shutdown permits one fresh attempt during cleanup.
This applies only before staging begins. No retry follows a possible
publication. A failure during cleanup preserves the original exit status.
The GUI opens the track analysis FIFO for reading and writing before
launching Zenity. The child opens its input before closing the inherited
writer. A ready catalogue can therefore finish before the reader runs,
without losing progress or holding the channel open after the last write.
After closing its writer, the GUI waits for the analysis dialog to finish.
It checks once more after the last allowed pause and collects the status
as soon as exit is confirmed. A later probe cannot override that result.
A channel open failure launches no analysis dialog. A failed polling pause
before or after closing the channel is a technical failure (status 1).
The GUI closes its writer before requesting shutdown. If a pause fails
or a dialog stalls, the GUI confirms shutdown before opening an error
window. Otherwise it reports
the fixed message on stderr and keeps the original PID for EXIT cleanup.
The bounded GUI shutdown and analysis-dialog waits distinguish liveness
from permission to send a signal. If a registered PID is reachable but its
identity cannot be read, it holds up cleanup without authorizing delivery.
A reused dialog or monitor PID can therefore delay retirement or leave
the session preserved. The GUI passes the worker's start ticks, when known,
as the monitor's optional sixth argument. A different generation permits
a final log drain, never a worker verdict. For collection the GUI also
requires the replacement to be outside its direct children. An unreadable
identity or a surviving session still vetoes a blocking wait.
Only a wait attributed to the worker supplies its status. A missing result
is different from exit 127 and cannot confirm success, even with a valid
media receipt. The first collected status remains authoritative.

The GUI recognizes legacy audio-profile values solely to migrate old settings
to the current single native-audio profile.

## Engine pipeline

`src/download-video.sh` owns the end-to-end download contract:

1. Parse one URL from a direct argument or a private `--url-file`; stdin is not
   a URL input interface. Reject
   raw control characters, line breaks, non-HTTP(S) schemes, and URL user
   information while preserving Unicode and percent-encoded URL data.
   Match the URL syntax in C.UTF-8 regardless of the inherited locale.
   Neither engine input route trims surrounding spaces. File input binds
   ownership, permissions and the complete read to one regular file descriptor.
   A final newline is optional. Read errors, an extra line and a missing
   record terminator are fatal before runtime preparation.
   For a rejected short option with a conventional spelling, the diagnostic
   distinguishes a known flag in an unsupported form from an unknown flag.
   Both return 2 and show only the two-character flag.
2. Ask `runtime-manager.sh prepare update` for an attested yt-dlp/Deno pair, or
   `prepare require` when automatic managed-runtime updates are disabled. This
   command is supervised as a signal-aware child and writes its output through
   a private mode-`0600` capture file. Only a successful allocation in the
   selected private directory, with an empty, single-link file owned by the
   caller at that mode, registers the path for writing and cleanup. Defer
   cancellation until this registration decision is complete.
3. Validate the yt-dlp, Deno, aria2c, and `setsid` versions or capabilities used
   by the current option contract, and require FFmpeg, FFprobe, and the other
   host commands used later in the pipeline. At an equal numeric triplet,
   an explicit alpha, beta, pre, preview or rc suffix after a hyphen falls
   below the stable threshold regardless of ASCII case or build metadata.
   This also governs direct HTTPS eligibility for aria2 with GnuTLS.
   Pass `--no-netrc=true` when advertised. Only a successful inspection with
   no matching option permits omission. A failed search stops admission.
4. Resolve and record the final destination identity, then acquire the stable
   same-user destination lock in shared mode for legacy compatibility. Fine
   filename-family reservations follow metadata planning. A shared media destination need not have private
   permissions. `private-aria2-plan.py media-local-safe` checks the actual
   filesystem and physical owner/write chain to decide whether external tools
   may safely work there. The engine requests `--print-verdict` and requires
   status 0 plus one LF-terminated record. `local` keeps processing in place.
   `workspace` selects a separate private disk and keeps the chosen destination
   as the final publication target. Only filesystem or directory-chain
   policy refusals produce `workspace`. A relative path or a `..` component
   gives status 65 without a verdict. Inspection or output I/O failures give
   helper status 70. The engine preserves 129, 130 and 143 and stops with 73
   on any other failure or malformed reply, before workspace creation.
   Without this option, the standalone check remains silent and returns 0
   for local or 1 for refusal, including a failed inspection. `report_abandoned_private_aria2_staging` reports old
   destination residues for manual inspection; it does not recover or delete
   them by pattern, age or a marker alone.
5. Use the shared `private-root` allocator for local mode-`0700` metadata
   sessions, independent of either media directory. File creation probes verify
   actual mode `0600` before secrets are written. The allocator opens directory
   components without symlink traversal, validates owner/mode and filesystem
   on descriptors, and never changes existing user-directory permissions.
   The helper sends each validated root to Bash as filesystem bytes followed
   by LF, independent of Python's stdout encoding. All coordination roots
   must pass admission before the first record is emitted. Callers discard
   the entire response if the helper fails.
   `XDG_RUNTIME_DIR`, `/tmp` and `/var/tmp` are metadata candidates. If the
   runtime path contains a dollar sign, choose the transfer metadata root from
   the latter two. This avoids environment expansion in yt-dlp's batch, cookie
   and JSON paths while retaining all historical coordination roots. Disk workspaces
   use existing XDG/default cache directories, then `/var/tmp`, excluding tmpfs.
   Export the private session as yt-dlp's TMPDIR/TMP/TEMP so Firefox temporary
   database copies also stay private. Catchable signals are deferred while
   workspace/path-record descriptors and identities are registered. The media
   staging acquisition also registers its complete ownership marker before
   replaying a signal. For HLS remux, require successful allocation and one
   complete name in the source directory before changing permissions. The file
   must be empty, regular, owned by the caller, single-linked and no more
   permissive than 0600. An ambiguous reply vetoes workspace cleanup before
   deferred signals resume. Cross-check the registered pathname, inode and
   open descriptor before signal replay or FFmpeg launch. Failed
   directory descriptor/path bindings discard the observed pathname identity
   before cleanup: an inode seen after replacement is not deletion authority.
   Acquisition failures preserve ambiguous resources rather than weakening
   cleanup checks, and deferred signals keep their original exit status.
6. Run a metadata-only yt-dlp planning pass and ask
   `private-aria2-plan.py classify` whether the selected formats may use the
   direct aria2 path.
7. Execute exactly one selected transport, while publishing structured progress
   records when the GUI requested machine progress. Native video/audio checks
   all planned native inputs, components and final names against admitted
   ownership. Replay uses the frozen selected formats, with no webpage
   re-extraction fallback and a literal output template bound to the plan.
   Codec/container postprocessing remains yt-dlp's job. Every destination
   template escapes literal percent and dollar characters before yt-dlp receives
   it. The HLS/Firefox profile keeps its separate remux path.
8. Validate the produced media with FFprobe. The ordinary probe returns one
   record with two stream flags, start and duration in microseconds. Tail
   intervals always carry an explicit end past EOF. FFprobe 9.0 leaves part of
   an open-ended interval uninitialized and can then return no packet for
   complete media. Only an explicit `-` marks an unavailable time. Reject
   an incomplete read or a malformed record before the tail check. The
   repaired YouTube HLS profile additionally checks duration/tail consistency
   and remuxes to a temporary MKV with FFmpeg before no-overwrite publication. The temporary inode is held by
   an authenticated open descriptor from before FFmpeg starts, preventing
   unlink-and-recreate inode reuse from satisfying the identity checks.
   Publication first links from that descriptor; filesystems without hard
   links use the compatible no-clobber rename only after the protected parent
   chain and temporary pathname identity are revalidated.
9. For a local-disk fallback, copy the validated media through opened source
   and destination descriptors into an exclusive destination temporary. Check
   source identity, size and modification timestamps, all writes and fsync,
   then use actual `renameat2(RENAME_NOREPLACE)` or atomic hard-link publication.
   After confirmation, synchronize the destination directory before the caller
   can remove the local source. A filesystem that does not support this operation
   keeps the publication. Any other failure makes the outcome uncertain.
   A successful rename consumes the temporary name. If cleanup of the
   temporary link fails after a successful hard link, preserve the first
   failure, the local recovery source and the destination. Do not request
   wider read permissions or emit a success path.
   Unsupported primitives and ambiguous remote results fail closed, retaining
   the valid local source. An unsupported rename has no effect, so check for
   cancellation again before attempting a hard link. Check after the atomic
   operation and after confirmation/descriptor cleanup and handler restoration,
   before emitting a success path. Both publication routes attempt every
   handler restoration. An existing failure or cancellation observed at the
   first restoration failure takes precedence. A restoration failure alone
   prevents a success receipt. A server-created final name is preserved
   when acknowledgement fails or cancellation arrives during publication.
   I/O failures expose the publication stage and numeric errno, never raw
   exception text or filenames. This is one-file atomic naming, not a multi-filesystem
   transaction. Then atomically publish the private result record only after the final media path
   is normalized, contained in the selected destination, and validated. Its
   canonical parent chain and inode are authenticated before use. Reads,
   rewrites, and primary no-overwrite publication remain bound to the opened
   descriptor; the filesystem-compatibility fallback revalidates the parent and
   temporary pathname immediately before a no-clobber rename.

The engine, GUI and progress monitor may resolve directory aliases. The
reported media file itself must not be a symlink. Each reader rejects CR
or LF in the canonical name before rewriting a record, starting a remux or
announcing completion. A record descriptor identifies the receipt alone.
It does not establish ownership of a different file named through a link.

For GUI configuration and state, check the requested and resolved root
before adding the application directory. Preserve the final byte through
canonicalization. A rejected XDG root uses the independently checked HOME
fallback. These checks and the GUI runtime root reject ASCII control bytes
and UTF-8 C1 controls without changing the dialog locale.

### Shared destination reservations

The CLI and GUI keep umask 077. Only a validated final media file gets a
read request for owner, group and others. For local output, bind the name
to the reserved directory and planned basename, and check the file identity
recorded before FFprobe. For publication by copy, wait for confirmation,
descriptor closure and removal of the temporary name. Reopen relative to
the anchored destination without following links and compare the inode.
Use fchmod on a single-link regular file, adding only read bits. A denied
or ineffective mode change produces a MEDIA_READ_ACCESS warning without
retrying the transfer. Mode bits cannot prove access from another SMB client.
Never apply this step to a workspace source, receipt, log or earlier download.

The engine implements the same protocol for GUI and standalone CLI. Before
planning, only per-instance private metadata may be written. PLAN gives the
already sanitized, byte-truncated basename and selected components. Admission
reserves its normalized filename family (Unicode NFKC/casefold, conservatively
excluding some names that are distinct on a case-sensitive filesystem).
The root stem covers final extensions, native inputs, `.fFORMAT` tracks,
`.part`, `.ytdl`, `.aria2`, fragments, and merge/remux/metadata suffixes. Private
aria2 staging, probe captures and random HLS remux temporaries belong only to
the instance. Component names that exceed the supported filesystem budget are
rejected before transfer. No false final file is created as a reservation.

Use the literal basename for filesystem operations. NFKC can turn a leading
ellipsis into three dots, a fullwidth solidus into a slash and ℅ into c/o.
These are comparison characters in the alias. Only a nonempty family is
required at this step. The literal basename still passes the component,
parent and control-character checks. Skip the empty prefix before a leading
dot. Previously supported families keep their lock keys and resume bindings.
NFKC followed by case folding does not model every filesystem's equivalence
rules, especially for Greek letters with multiple combining marks.

Each dot-delimited ancestor family has a shared intention lock; the exact
family has an exclusive lock. Thus `name` and `name.f137` conflict even when
their final names differ, while `name.a` and `name.b` may coexist. Keys bind the
physical destination device/inode and normalized family. All keys are acquired
in sorted order without waiting; partial acquisition is closed on failure.
Canonical symlink/dot aliases converge. Lock inodes live in both historical
private UID roots, `/tmp` and `/var/tmp`, independently of HOME/XDG settings,
and are never unlinked as stale. Temporary storage can fall back; coordination
cannot select a different namespace after an I/O failure. Both roots must pass
the private-directory and write-probe checks, otherwise setup refuses with 73.
Creation uses exclusive names and authenticates existing directory identities;
physical aliases are deduplicated only after both paths have been validated.
The engine appends an end marker after a successful helper exit and
requires a complete final record and marker before opening the first lock.
This keeps a truncated list distinct from a single authenticated root.
Every root's exact historical canonical-path lock remains shared throughout
the transaction, excluding an old instance's exclusive lock in either root
and either launch order. Fine family locks are acquired in both roots before
admission; independent families still run concurrently.
For family locks, the planner itself appends a final dot after the
newline-terminated keys when the engine requests file identities.
The engine checks this marker and the nonempty list once, then uses the
same keys in every registry. A failed key read aborts before activation.
The runtime update lock is unrelated and never spans the media transfer.

Ownership checkpoints additionally bind the destination's incarnation to an
opaque Linux file handle obtained from its authenticated open descriptor.
The destination descriptor stays open through admission or checkpoint saving,
so the inode cannot be recycled between that observation and the decision.
Each resource inventory checks the device and inode of its own open directory
before listing entries through that descriptor. It keeps the descriptor open
while verifying the physical path again before returning the inventory.
These observations cannot prevent a subsequent rename.
This leaves lock keys unchanged across aliases and keeps records for distinct
incarnations separate. Two valid handles from the same provider establish that
an inode reused for a newly created directory is not the older destination.
Neither directory timestamps nor disappearance of the old path supplies that
proof. Missing or denied handle support and older active records without this
identity remain uncertain; they cannot authorize clearing a reservation.
Only the integer checkpoint versions 1 and 2 can authorize a resume. Version 1
uses the original binding and carries no directory incarnation. Records of other
or missing versions still supply active-owner and completed-file vetoes.
A passive checkpoint must also identify the same directory and filename family.
When present, its incarnation must be valid and match the current one. Records
without an incarnation require the original media binding. Each saved file
must match all five integer stat fields exactly, including both timestamps.
Boolean or floating point values cannot establish ownership. These checks
apply to positive evidence and preserve independent active and completed-file
vetoes. No file handle is used to open a file
or bypass path, permission, publication or ownership checks.

Under all reservations, admission reads the complete checkpoint inventories
from both roots before deciding once. A conflicting active checkpoint remains
a refusal (75); malformed or unreadable observations fail explicitly. A passive
checkpoint in either historical root may prove an unchanged resume, but a
completed-file veto in the other root still applies. A missing or empty
completion marker is allowed. Other values must be valid basenames.
Native preflight derives the final name from the plan and profile again,
then checks it against the reservation and both directories. Admission also checks
completed names across coexisting records in the same root when directory
handle support changes. A record for a proven different generation under its
own distinct name does not veto. A completed name read at the selected record
path remains a veto even if the embedded identity is inconsistent. A superseded
record cannot grant additional resume authority. An active record at the
exact path to be replaced blocks admission even if its identity, family or
handle contradicts the path. Admission activates both
registries with the same transaction nonce before any media command launches.
Partial activation grants no transfer authority. Cleanup attempts each registry,
making passive only its own active nonce after confirmed consumer shutdown;
a failure remains a nonzero helper result even if another copy is saved. A
failure opening or reading a registry determines the save diagnostic even if
the shared inventory or a later write also fails. A note on the first failure
identifies that secondary error without replacing the original cause. As with
other cleanup failures, the engine warns and preserves its original exit status.
A single remaining active checkpoint can still block a later request for the
same media in that folder with 75, even if no partial file remains.
No active or ambiguous historical record is moved or silently adopted. This coordinates
new/old engines while their locks exist and leaves active records in both roots
for checkpoint-aware older engines after a crash. It cannot repair two old
engines choosing different roots, or make pre-checkpoint engines understand a
record after every lock holder was externally killed.

Admission rejects existing final entries (status 1), foreign
native inputs and ambiguous partials. A native local resume requires an exact
request/format/profile binding, the full extracted media ID and available
`extractor`/`extractor_key` identity, and an unchanged
device/inode/size/mtime/ctime snapshot from a prior confirmed stop. Per-download
identity fields override inherited plan fields, including explicit null values.
Missing or malformed media/extractor identity permits a fresh transfer but
cannot authorize a resume. Filename truncation never supplies media identity;
signed transfer URLs are excluded from the binding so they can refresh.
Checkpoints made without the full identity binding cannot authorize resumption.
Names or `.part` files alone confer no ownership. Records contain digests, never
a URL or credential. Admission invalidates the prior checkpoint before launching
tools and binds it to a private transaction nonce. The shell registers possible
activation before starting the helper, so cancellation between atomic publication
and its acknowledgement can safely checkpoint only its own transaction. Native
preflight temporarily revokes the binding before inspecting its paths and restores
it only after success. A collision, interrupted inspection or failed restoration
cannot turn an unexamined file into resume authority during cleanup.
The engine marks preflight as pending before admission and only clears
it at native transfer or replay after a successful direct commit.
If cleanup runs in that interval, `resource-state`
receives `--preflight-pending`. Even if the helper failed before it could
revoke the binding, the passive checkpoint cannot authorize a different
inventory from the one admitted. Saving never restores a revoked binding.
For ordinary and track-selected plans, preflight compares the complete
reserved family with the admitted inventory, including partial files and
sidecars. A separate local workspace must have no files in that family.
This observation cannot prevent a later write by an unrelated program.
Selected-download fields inherit the root metadata when omitted; the same merged
view supplies planning, classification, disk-space estimation and the resume
binding. Replay uses selected formats in a private frozen plan without yt-dlp's webpage re-extraction fallback;
its literal output template remains bound to the planned name for direct and
native replay, including live titles that yt-dlp would otherwise timestamp again.
For selected tracks and audio-only plans, the resource writer keeps the
compact UTF-8 representation used at selection. The 16 MiB input limit
still applies to each document, including the complete replay.
Compare the complete replay with the resource writer's projection
using the canonical JSON digest. Sort object keys for the comparison and
preserve array order and JSON value types. This keeps Boolean metadata
distinct from numbers even when Python would compare them equal.

Normal cleanup checkpoints passive owned media only after consumers stop and
closes reservation descriptors only after cleanup. It never calls `LOCK_UN`:
that operation would release an open file description still inherited by a
consumer. After admission (`RESOURCE_STATE_ACTIVE`), an unconfirmed stop keeps
the engine alive with both historical and fine reservation descriptors until
consumer quiescence is established. Thus an old executable is still excluded
even if a consumer closed every inherited lock FD. Bounded escalation does not
imply a bounded time to closure when a consumer cannot be stopped. The active
ownership checkpoint remains in place until a confirmed stop permits a passive
checkpoint and normal cleanup; preserved final media can then cause a distinct
status-1 collision.

An external SIGKILL or crash can destroy these supervisors and close their
descriptors without running cleanup. A retained active checkpoint still refuses
overlapping requests from the new protocol with status 75 pending inspection,
but 2.3.29 cannot read it. Legacy exclusion after such a failure lasts only while
a historical lock holder survives; neither crash-proof legacy exclusion nor
repair of old shutdown defects is promised. These local same-user guarantees
do not provide multi-host exclusion or resolve F1 BIS for arbitrary external
writers.

Standalone engine commands use a dedicated session and authenticated sentinel;
GUI-owned engine wrappers reuse the GUI worker session. Timed commands have the
separately supervised private sessions described below. Child registration is
signal-atomic. In autonomous mode, job control remains disabled and an outer
`env` ignores HUP, INT, and TERM until the no-fork `setsid --wait` process
becomes the new session leader. An inner `env` then restores default signal
dispositions before the worker command is exposed as ready. In GUI-owned-session
mode, readiness is likewise published only after default dispositions are
restored. The critical section ends when the engine confirms the readiness
marker or PGID, or when registration fails. This protects the first shutdown
request during fork and exec. A repeated request triggers escalation and
ends the registration wait while preserving the first requested status.
This status also survives a later registration section. A second signal
during URL batch removal after the worker has been reaped cannot replace
the transfer's cancellation status, even when removal fails.
GUI, engine and runtime entry points verify usable pidfd, WNOWAIT and procfs
operations on a disposable private child before admitting media work. The check
actually stops, continues, kills and reaps that child; API names alone are not
sufficient. Admission requires the default SIGCHLD disposition before fork
so that the supervisor retains exclusive collection. ECHILD at any probe
wait ends PID ownership, including non-consuming stop, poll and exit
observations. Cleanup still closes the pidfd and restores the signal mask.
If the probe's blocking wait fails with ECHILD, no further lookup is safe.
For other OS errors the parent makes one nonblocking consuming waitid
attempt for that same child. Recovering a pending exit cannot admit the
command. Unavailable capabilities cause status 69. The supervisor's
bounded diagnostic is best effort on stderr only. An absent, closed or
broken diagnostic stream must preserve that status and leave stdout alone.
Failure after admission
never grants cleanup permission. The initial stop observation also waits for
exit without reaping the probe. An early exit fails admission. Both process
and thread start ticks must be decimal before they can identify a generation.
A zombie thread leader remains active while
any sibling thread can still use resources.

The engine and GUI load `src/private-process-signals.sh` beside the physical
entry point. Both launchers require the direct-child, session-leader, group
and thread checks before starting work. The library also checks for absent
process directories and provides identity-bound signaling and escalation.

Both launchers read the parent and start time of a direct child from one
procfs record. The engine records the start time without a signal probe.
For its download worker the GUI also requires a successful signal-zero
probe before storing either the start time or the optional session ID.
A refused probe leaves both outputs untouched. For Zenity and the progress
monitor the GUI reads the same record without a signal probe and rejects
terminal states. The separate session-leader check verifies the process
group, session and any expected parent before returning the start time.

Each caller validates its own group ID and owns its traps, grace periods and
cleanup decisions. The CLI sentinel runs in a separate shell and keeps its
own thread check. A Bash startup file can enable job control again in that
shell. The sentinel disables it before launch so the command stays in its
process group and a stop followed by a resume cannot replace the final
exit status. The fresh shells that publish the CLI and GUI process group
IDs or the engine readiness marker also disable job control. They start
the worker only after `mv` succeeds. If the rename fails, they exit with
status 125.
The engine, GUI and owning runtime manager save the incoming exit status
and ignore HUP, INT and TERM before disarming EXIT. A later request at
that boundary cannot skip worker retirement or lock release. During
interrupted catalogue analysis, the GUI also closes its FIFO writer before
waiting for workers and dialogs. EOF does not replace a child status.
The engine, GUI and launcher installer split the fields after the command
name in a complete LF-terminated procfs stat record on explicit spaces.
A signal handler can inherit the temporary IFS of an interrupted read.
That must not change the process identity check. A newline or closing
parenthesis inside a member name does not change its session or start ticks.
Only the GUI requires a single-line leader name when it has no confirmed
parent. Incomplete evidence never grants delivery authority or confirms
that the last consumer has exited.

Timed runtime and FFprobe commands use `src/private-process-supervisor.py`.
The supervisor CLI rejects a missing or empty program name with status 2
before probing capabilities. It preserves empty arguments after the name.
It remains in the caller's outer SID. Its direct child resets signal dispositions
with shutdown signals blocked, creates a private SID and checks that its owner
is still the parent before unblocking and executing the command. Cancellation
and timeout cover registration. If the command fork fails, the parent
restores its signal mask. A recorded cancellation takes precedence, otherwise
the original fork error propagates even if restoring the mask also fails.
If the parent cannot restore its mask after a successful fork, retirement
starts immediately with the normal grace period. The supervisor retains
ownership through collection before reporting capability failure (69).
An already recorded cancellation still takes precedence.
Until the private SID or leader exit is
observed, only the unreaped direct child can be targeted through its pidfd.
On handoff, newly created descendants receive the outstanding request.
A successful direct delivery excludes that leader from this one replay.
A fresh cancellation during timeout delivery targets the whole session,
even if it repeats TERM.
Registration never restarts the grace period or limits KILL. The helper pins
that child with `waitid(WNOWAIT)`, including after early leader exit. This
unreaped session leader authenticates signaling across every process group in
the private SID. Each target is attached to a pidfd before PID/start/SID
membership is revalidated and the signal is delivered through that descriptor.
Once registration is complete, a successful nonblocking wait with no exit
event can defer the next inventory for at most one poll interval, shortened
to the time left before the deadline. This observation alone never authorizes
delivery or collection. A failed wait, a pending request, escalation or expiry
keeps the normal session checks.
Observed live members or unreadable/malformed process state veto return. The
helper requires two complete inventories with unchanged private-session member
identities and no live member before reaping its direct child and returning.
This catches a fork after the first enumeration. The supervisor is not a
daemon or production subreaper.

If the final `waitpid` fails while the child is still owned, one consuming
`waitid(WEXITED)` can recover its exit or signal status. ECHILD ends that
ownership immediately. A missing status is a supervision failure (69),
subject to the existing precedence of cancellation, mask failure and expiry.
No signal or new session lookup follows a collection failure.
After the command fork, a mask or collection failure can occur even if the
command has already run. Its diagnostic distinguishes that possibility from
a refusal during the capability probe.

Monotonic TERM/KILL deadlines govern timed commands. A failed polling sleep
falls back to a delay without descriptors. If both delays fail, the helper
continues observing the session with the same deadlines and wait ownership.
The supervisor preserves the first shutdown signal and the original grace
deadline. Requests pending at a poll share one delivery attempt. A request
received during that attempt schedules another pass even if the first
delivery failed. Failure alone does not schedule a retry.
An outer supervisor requests escalation with CONT. The helper treats CONT
as a force request only after a graceful signal has already been recorded,
then sends KILL to its own pinned private session. Before that first
signal, CONT has no force effect. An outer supervisor does not KILL this helper
while it still has children, including the pinned zombie leader; it must reap
them first. After the deadline or force request, KILL delivery repeats while
the helper remains alive, so newly observed private-session members are included.
If KILL cannot stop a consumer, the helper keeps waiting. Expiration
returns 124 unless the kernel accepted at least one KILL through a pinned
descriptor, in which case it returns 137. A failed inventory or send alone
cannot establish this. Acceptance does not prove which process exited from
the signal. Quiescence and collection remain independent. A requested signal
retains its first 128+signal status. No PID service, systemd or cgroups are required.

A child can also exit with 124 or 137 before the deadline. A child killed
by SIGKILL can produce 137. For the final FFprobe summary and the
supervised track probe, `probe-timeout` groups these statuses. It cannot
establish elapsed time or who stopped the process. An incomplete track
probe cannot establish a track mismatch. For `probe-error` and
`probe-tail-error`, the engine reports that verification failed. Startup
errors and malformed probe output can reach the same diagnostic.
The media helper can also reach
its own time limit and return 65. For ordinary source and remux failures,
the engine identifies the affected stage and leaves the cause
to the helper diagnostic. Source, remux and final checks still fail
before publication. After track analysis, selection, subtitle acquisition
or preparation, audio planning and component timing checks, the engine
honors its own shutdown request first. A helper interruption (129, 130
or 143) also ends the step without a generic failure message. Other
failures retain the step diagnostic and the original status.

When a track validation helper alone returns 129, 130 or 143, the
engine preserves that interruption status before translating other
failures to a media refusal. This applies to the supervised track probe,
the source, remux and final validators, and the audio-only check.
The same status rule applies to supervised FFprobe for the summary,
duration and stream tail, and to the summary and tail parsers. An
interruption cannot become an unknown duration or a short stream.
After validation the local `share-media` helper follows the same rule.
Missing source identity prevents the call. Missing identity or an ordinary
helper refusal yields 73. Neither path publishes a success receipt.
Local validation registers the actual final name for the checkpoint before
sharing. Audio extraction can change the extension, so the reserved name
alone cannot prevent a completed file from being resumed. A separate workspace
records the actual destination name after publication and receipt
verification, before emitting the final publication event. A failed
event cannot erase the name or authorize a success receipt.
On save, an ordinary file with that exact name can veto a
future admission even if a mount maps its UID. A separate workspace save records no
owned files or resume binding, even if the receipt was interrupted. All other entries retain the normal checks.
Admission, native preflight and local saves still require matching ownership.

When the completed name is missing from a successfully read and revalidated
destination inventory, cleanup reports the failure and attempts to retire
its own active records with no resume binding. The name still vetoes admission
if it returns before the next admission. A new transaction replaces that
history. A failed inventory cannot establish absence. If shutdown intervenes
between publication and recording the name, an ambiguous entry can keep the
reservation active and a later attempt can still return 75. A server may also
report a different spelling of the name. No alias grants ownership.
An engine shutdown request takes precedence. A numeric status alone
cannot identify the sender or prove which signal was delivered.

The engine's GUI-session liveness check excludes the engine itself, but retains
all other live session members after a wrapper exits. Standalone commands retain
their existing authenticated session sentinel until the complete session is
quiescent. On a failed member stat read, only a confirmed missing process
directory permits skipping the member. Lookup errors keep the engine, GUI
or sentinel supervising the session. The GUI observes the whole outer worker SID, including additional
process groups; it authenticates individual targets through the inherited
worker token and revalidated start identity. The complete marker must match
byte for byte even if Bash inherited case-insensitive pattern matching.
A missing task list does not suppress the process's own marker check.
The engine, its sentinel and the GUI require a positive task inventory
to establish thread quiescence. Missing tasks veto cleanup without
interrupting the supervisor under `failglob`. Private timed-command SIDs remain
the helper's responsibility, with the live helper connecting their lifetime to
outer supervision. If an external SIGKILL terminates the helper, its private
command session can outlive it. The outer session checks in the engine and
GUI cannot establish that the private command session has ended in that case.

Graceful fallback to a single wrapper or child uses
its observed start ticks and SID, which can still be the launching session
before setsid. A failed pidfd send never retries that PID by number or
establishes quiescence. If the helper refuses the GUI's request because the
launch child has just entered its own session, the GUI authenticates that
session as in normal registration and repeats the request once with the
registered group. A refusal in an unchanged session stays final.

For a group request, the helper accepts only HUP, INT or TERM and requires
the leader's PID to equal the SID. It opens the leader's pidfd, then checks
the PID, SID and start ticks again and verifies that the PGID equals the PID.
The Linux PIDFD_SIGNAL_PROCESS_GROUP flag selects that group.
Status 75 means that a group or individual request was refused before
delivery or by the kernel. After a group refusal it permits individual
delivery only with separate authority.
If closing the pidfd fails after delivery, the same request must not
send the signal again. A later request can try again after rechecking
the target's identity.
If a separate launcher exposes its child only during cancellation, the
GUI records the recovered group and start ticks even after such a failure.
It avoids resending to that child generation, including through its group.
Other marked members remain eligible for their first request. A group
request also covers the primary group, but not its subgroups.
The CLI checks its standalone anchor after observing each candidate.
The GUI rechecks marked survivors, including the primary group after refusal,
and binds direct children to their launcher. Neither retries by numeric PGID.
A single census cannot guarantee exactly one delivery to a process changing
groups concurrently. Session liveness and escalation remain independent.
For forced escalation the engine opens a Linux pidfd for an
authenticated PID, checks its start identity and SID, sends STOP through the
pidfd and verifies a stopped state (`T`/`t`) with unchanged identity. While the
target is frozen, two complete task inventories must find every thread stopped
and the same nonempty set of task IDs/start identities. Children of every thread
are inspected. A stat record needs its numeric PID prefix, decimal start
ticks and final newline, and each child ID needs its terminating space.
A child must name the frozen
parent both before and after the child pidfd is opened. Authenticated children
in the same session are stopped recursively
while their parent remains frozen, preventing a startup wrapper from recreating
a sleep between escalation attempts. Child state is then rechecked; only stopped
zombies or absent same-session children permit parent retirement. A child in a
different session, including a pinned zombie owned by a timed helper, vetoes
retirement: that helper must finish its own private-session wait. The session
leader additionally requires two complete quiescent inventories of every other
session member. A protected parent receives pidfd CONT; a missing/unreadable
task, non-stopped thread or changed inventory refuses KILL. This closes the fork
window between inspection and KILL. The path requires Python's
`os.pidfd_open` and `signal.pidfd_send_signal` plus kernel support; missing APIs,
errors or failed stop/identity checks refuse force delivery and leave uncertain
resources protected. A stop already sent is released with CONT when possible.
Both shared signal helpers close each acquired pidfd once, even after a
failed resume. A close error alone yields status 1. During exception unwinding
it adds only an errno note to the original exception. Callers still observe
process liveness independently of the helper status.
Process names or a shared UID never authorize a target. Admission reads the stat
of each visible process and validates its session/start identity fields before
starting work; only vanished pathnames are skipped. An already unreadable or
malformed stat causes early refusal 69. A stale stat descriptor returning ESRCH
or a coherent kernel reap sentinel (PPID 0, PGID/SID -1, numeric start and a
known task state) permits one fresh read. These transitions share the same
two-read limit per pathname; only a now-missing pathname can be skipped. A fresh
normal identity is validated, while persistent sentinels or errors still refuse
admission. The state may precede reap because the kernel samples it before
locking the identity. This observation does not prevent later
permission changes, which retain the existing shutdown veto.
The Bash child and session identity checks read the NUL-free Linux stat record
through its final newline before locating the last closing parenthesis and
interpreting state, parent, group or start time. A newline inside a directly
owned child's name does not end the record. A terminal state is evidence
of exit only when the record begins with the requested PID and a delimited
command name, even if the start ticks match. This also keeps the progress
monitor from mistaking a name fragment for a zombie state. The engine
uses the full record both to discover and to revalidate session members
before requesting individual delivery or escalation. A failed field
split cannot publish truncated start ticks. The GUI still refuses a multiline
leader name when revalidating a group without a confirmed parent.
A refused signal-zero probe cannot establish exit. Before a worker wait or
a final progress drain, distinguish an absent process directory from an
uncertain lookup. A visible process still requires its own state check.
The standalone monitor waits one 400 ms polling interval before retrying
a failed absence reader, even when the last log read returned data.
A second consecutive failure ends monitoring with a technical error, without a final drain.
During engine startup, both PGID and readiness polling retry a failed
10 ms pause with isolated Python. Failure of both timers refuses registration
and enters supervised shutdown. Neither timer can establish readiness.
If registration is still pending, each poll checks for exit before
sleeping and for PID reuse when launch ticks are available. Either
observation ends registration polling without supplying an exit status.
Only a wait result attributed to the launched child supplies its status.
The engine keeps the first such result and defaults to 125 if none is
available. A shutdown request already recorded when the engine chooses
the final status takes precedence.
During shutdown, the engine, GUI and standalone sentinel retry a failed
polling pause with the required Python interpreter in isolated mode.
This covers both GUI child slots and the worker tree. Neither timer can authorize
retirement or replace the command result. If both are unavailable, the
inventory continues without a guaranteed pause. Repeated double failures
can shorten the grace period and increase polling load.
The engine, GUI and standalone sentinel examine complete process and task
records in both shutdown inventories. A newline in an unrelated name cannot
keep a session alive. An incomplete record for a still-present process or
a failed field split vetoes cleanup even if some fields look usable.
Before comparing session IDs as strings, the Bash inventories require ASCII
decimal digits with no leading zero except for the single value 0.
The three inventories and the GUI's final check before retiring the leader
require the scanned PID and a parenthesized name at the start of each record.
Only then can a foreign session exclude a process without checking its start
ticks. An ambiguous observation blocks retirement. For session members, the
process and each thread must supply decimal start ticks even when repeated
reads agree. The engine skips individual delivery and escalation for a
member whose start ticks are malformed.
The timed helper and GUI/engine Python predicates read procfs identity fields as
ASCII independently of the locale, preserving arbitrary bytes in the unused process/thread name with
surrogate escapes. A name truncated inside a multibyte character is not a
failure to read its session/start identity. Actual read errors and invalid
identity fields retain their admission refusal or post-admission shutdown veto.
The Python cleanup checks require a complete record even for an unrelated
process. Only the timed helper's session census also requires decimal start
ticks for processes outside the target session.
Admission refusals expose only an allowlisted builtin exception category and a
bounded numeric errno, never the exception message, pathname or procfs content.

On each force attempt, the GUI needs a registered group and a confirmed
engine identity to delegate. If it has both, the GUI requests escalation
with CONT and leaves freezing to the engine for that attempt, even if the
send fails. The engine's CONT trap can trigger repeated escalation only
after the engine has recorded a shutdown request.
If the GUI cannot identify the engine, it may instead escalate against
targets it authenticates independently. Without a registered group, it can
select only its direct child. This fallback also handles generic workers
and surviving consumers after the engine exits. It can overlap with
escalation by a running engine the GUI can no longer identify.
Engine/sentinel retirement remains last, after other live members and remaining
children are quiescent; no global worker-group KILL is used. A numeric SID alone
grants no signal authority, but observed live members still veto cleanup.
For individual GUI delivery the start time verified across the token read
stays pinned through member selection and leader retirement. A short stat or
a different generation revokes that attempt. Neither proves termination.
Shell wrappers around producer/redactor pipelines catch
graceful signals and keep waiting for the pipeline instead of abandoning it.

Signals are relayed during runtime preparation, transfer, and post-processing,
and cleanup removes only state owned by the current invocation after worker
shutdown is confirmed. If bounded termination cannot confirm shutdown, cleanup
warns and preserves active temporary files and the original requested exit
status. An admitted engine continues waiting with its reservation FDs; the GUI
may report unconfirmed closure and preserve its session. The supervisor
checks the direct parent where applicable. The delivery helper rechecks
the PID, SID and start ticks. Group delivery requires matching PID, PGID and SID.
Discovery binds the direct session leader to the launch ticks captured at
registration. For a forked session the child has its own ticks. The parent
must still match the launch before discovery and after the child probe.
Neither a marker nor a child list can restore a missing launch identity.
Both launchers assign the authenticated group and start ticks in a single
shell command so a trap cannot observe the group without its generation.
An unreadable identity does not authorize a blocking wait on a live child.
The GUI checks the possible no-fork session even if publication never
completed, without turning that observation into permission to signal.
GUI, engine (including GUI session reuse) and CLI sentinel quiescence checks
require two complete scans with identical zombie PID/start identities; any live
consumer, changed inventory or uncertain observation vetoes cleanup.
The autonomous engine keeps an authenticated session-leader sentinel alive
until every live same-session descendant has exited. If that leader disappears
unexpectedly, its numeric PGID remains a cleanup veto, never renewed signaling
authority. The engine can repeat a refused identity observation once for
the registered no-fork sentinel before attempting a graceful group signal.
Registration takes effect before a deferred signal is replayed. A failed
attempt to remove the marker leaves cleanup pending while the worker
remains registered. An interrupted wait preserves that state until the
engine releases the tracked identifiers. The second observation never
retries a delivery attempt.

Observed live PGID/SID members prevent quiescence. After a negative inventory,
the GUI treats a newly confirmed token holder as evidence of a live consumer.
When the leader cannot be authenticated, the engine and GUI check both group
and session members in two complete inventories. Only ESRCH for the original
group permits two empty inventories. A descendant in a different group may
still hold resources in the same session. A successful signal-zero probe
can also describe an already stopped, unreaped zombie group. In that case the
engine/GUI require two complete inventories with the same matching PGID/SID
members and start identities, followed by membership and zombie-state
revalidation. Both IDs must be complete, unpadded decimal fields (including
the single value 0) before either can identify or exclude a member.
A live member, a changed inventory, permission/read/parse
errors or any other uncertainty preserves the state. This proves no live
consumer remains, not that the application reaped every descendant. Before readiness
adoption, the no-fork worker PID supplies the same observation-only candidate.
For the GUI worker, a refused signal-zero probe alone cannot establish exit.
An inconclusive absence check blocks the wait. If the process directory
is visible, the GUI needs a stat record showing a terminal state or a
confirmed replacement. These checks do not authorize a signal.
Unconfirmed shutdown preserves remaining readiness records and the private
aria2 input as well as media resources; a new supervised command cannot discard
the pending tracking. If Bash has already harvested the GUI's leader
asynchronously, the GUI can still authenticate
a surviving member by its inherited private token, PID, SID and start ticks.
The member can belong to a different process group in the same session.
This lets cancellation reach a child that outlives the wrapper without
granting authority to a recycled numeric process group.
Only a successful, nonempty allocation registers a record for cleanup.
The engine handles deferred cancellation after taking ownership and before
launch. The empty reservation cannot match a PID. The wrapper replaces it
atomically. Once readiness is in memory, the engine attempts removal before
registration ends. If removal fails it retains the path for another attempt
after shutdown and on exit. A new command cannot replace a pending record.
An uncatchable signal can strand a record whose removal failed.

The engine opens private stdout captures before starting the supervised
runtime preparation, format plan or destination copy. An open failure stops
that stage with 70, 13 or 73 respectively, regardless of earlier worker
status. A failed publication setup retains the validated local source and
reports its recovery location. Supervision runs with the capture on stdout
and the extra descriptor closed. Bash restores that descriptor on return.
For a destination copy, the engine requires a fresh private `published-path`
and binds its identity to the creation descriptor. It reads the receipt
through that descriptor only after the worker succeeds and the name still
matches. A replaced or malformed receipt fails with 73. Closing the capture
can report 74 only when the worker and receipt checks succeeded. An occupied
or replaced name vetoes the metadata sweep during EXIT.

### Session state and ownership

These globals represent resources spanning acquisition, external commands,
publication and EXIT cleanup; making them local independently would lose that
ownership information. An empty pathname, missing identity and open FD are not
interchangeable states. Registration defers catchable signals until the
identity/descriptor binding is complete; failed authentication grants no
deletion authority. An unconfirmed worker stop vetoes resource cleanup before
individual inode checks even begin. Once the engine starts its EXIT handler,
a new HUP, INT or TERM leaves the original status intact. The signal handler
checks its immediate caller until cleanup masks these signals.
The EXIT handler sends its warnings
through a separate writer so a failed write or a broken diagnostic pipe
cannot interrupt the wait, checkpoint or cleanup, or replace the saved status.

| State | Creator / users / publisher | Cleanup owner and preserve condition |
| --- | --- | --- |
| `FINAL_OUTPUT_DIR`, identity, FD | `prepare_output_directory` records the canonical user destination; final validation and publication use it | Engine closes its FD; never recursively deletes the user's destination |
| `OUTPUT_DIR` | Initially the requested destination; after output preparation it is the processing directory, either that destination or `MEDIA_WORKSPACE` | This name must not be used to infer the final destination after workspace selection |
| `OUTPUT_LOCK_FD`, `RESOURCE_LOCK_FDS`, `RESOURCE_STATE_ACTIVE` | Engine holds the historical shared lock and fine filename-family reservations; admission writes an active ownership checkpoint | After admission an uncertain stop keeps the owner alive with its FDs. Confirmed quiescence permits checkpointing, cleanup and FD closure without explicit unlock; an external crash can leave only a checkpoint understood by new engines |
| `MEDIA_WORKSPACE`, identity, FD, cleanup-safe flag | Output preparation allocates local media storage; tools process there; `publish-media` copies the validated result | Engine/helper remove only authenticated owned contents; unknown identity, mount, retained media or unsafe child cleanup preserves remaining state |
| `PRIVATE_ARIA2_METADATA` and `PRIVATE_ARIA2_STAGING` triplets | `prepare_private_work_files` allocates and registers them; plan/credentials live in metadata, transfer bytes in staging | Engine removes current-session state only. Flat Bash staging cleanup checks identity, owner, mode, marker, regular types and its name allowlist; it does not recurse or inspect mount IDs. Metadata uses `cleanup-workspace`, including mount-ID checks, and can remove other authenticated regular files. Failed required checks preserve state |
| `HLS_REMUX_TMP`, identity, FD | `remux_hls_result` registers before FFmpeg; publication consumes the verified inode | Engine removes the authenticated temporary or records its retained identity; failed publication does not authorize deleting the verified result |
| `RESULT_FILE_TMP` / `INTERNAL_PATH_FILE_TMP` / `PATH_RECORD_TMP` | Exactly one first-choice temporary is allocated: beside the requested result record, or internally when none was requested. `PATH_RECORD_TMP` selects that same inode; its identity/FD bind yt-dlp reporting and validation | Finalization publishes the external record or removes the internal record; EXIT uses the common selected path, not three independent files |
| `LOG_FILE` / `RETAINED_LOG_FILE` | GUI owns the private live log and separately published sanitized snapshot | Confirmed shutdown permits session cleanup; snapshot retention never removes a live producer's path |

The result record, internal path record and remux share a bounded reader.
Require a successful allocator and one complete LF-terminated name in the
selected directory, with the expected prefix, eight alphanumerics and the
matching suffix. A missing or malformed external reply fails with status 13
before opening the record. It cannot select the internal path. An ambiguous
internal allocation disables recursive metadata cleanup before signal replay.

HLS recovery defers shutdown while registering the repaired source and
while moving a verified remux into retention. EXIT needs the path and
identity together to protect each file during workspace cleanup. If the
first identity check after FFmpeg fails, the engine leaves the uncertain
path in place and disables workspace removal. A later successful lookup
cannot establish duration parity or validate the selected tracks. Once
publication starts, `HLS_REMUX_PUBLICATION_PENDING` directs EXIT to retain
the verified remux even if a signal interrupts the collision diagnostic.
Only confirming the final inode restores ordinary temporary removal.

`run_supervised_command` normally returns shell status zero even when its
command fails: this lets the caller handle failures under `set -e` without
disabling error handling throughout supervision. The command/startup/requested
signal outcome is in `DOWNLOAD_STATUS` (initially internal failure `125`), not
`$?`; every caller must inspect it. `DOWNLOAD_WAITED_STATUS` records an observed
wait result only when Bash `wait -p` identifies the registered child. An
interruption retains the child and session for a fresh observation. Status 127
without a PID requires independent confirmation of absence or a different
process generation before releasing tracking. It supplies no child result, so the command
keeps internal failure 125 unless a requested signal takes precedence.
Neither value alone proves shutdown: retained PID/PGID state remains a separate
cleanup veto. These names and the path-record aliases are retained to avoid a
large cosmetic rewrite of their callers.

## Transport boundary and Python helper

The engine, GUI, installer and runtime manager launch the project's Python
helpers in isolated mode (`-I`). This keeps inherited Python import paths,
the user site and the working directory out of their module search. Script
dependencies between adjacent helpers use explicit paths. Both interpreter
invocations in a supervised Python operation need their own flags.

The initial yt-dlp pass resolves formats and filenames but does not download.
The Bash engine reads short helper replies before command substitution can
strip NUL or trailing LF. It requires fewer than 65,536 bytes including the
engine's completion marker. The helper must succeed. Path and classification
replies end with LF. Reservation and build receipts end with their own dot
and no trailing bytes. Only the reader uses the C locale for byte counting.

`src/private-aria2-plan.py` provides the shared storage allocator and these transport commands:

- `resource-plan` derives normalized filename-family locks and the full
  media/request/format/profile resume binding, and writes the private frozen
  replay plan; `resource-state` admits under those locks and checkpoints owned
  files only after confirmed shutdown. The engine reports a reservation
  failure for an invalid receipt or lock record (65), a record read failure,
  a missing registry, or a failure to open or verify a resource lock (73).
  Lock conflicts keep their own diagnostic and status 75.
- `classify` validates the plan and selects `direct` only for representable
  direct HTTP(S) formats whose headers can be safely replayed. Its records
  and reservation keys use ASCII, while the progress plan uses UTF-8.
  The helper writes every byte before indicating success. Output failure
  returns 70 even if the private plan files were already written. The
  engine preserves interruption statuses 129, 130 and 143 from the
  classifier and maps other classification failures to 65. All these
  failures stop the engine before any transfer.
- `check-native-final` refuses an existing ordinary-video MKV or planned native
  audio input filename (`--mode audio`) in the actual
  final directory using its recorded identity and an opened descriptor. On
  success it returns an absolute yt-dlp output template with a fixed basename,
  dynamic video extension or validated literal audio extension. The engine pairs
  the latter with `(ba/b)[ext=EXT]` as the last format option. Literal percent and dollar characters are escaped for
  yt-dlp's template/environment expansion. The engine passes this override last
  so refreshed native metadata cannot select a different basename;
  both replay admission and native transfer require one absolute template
  with a final LF. The helper uses filesystem bytes even when Python's text
  stream would replace or drop characters. A marker after successful output
  keeps that LF observable.
  The engine rejects NUL, CR, extra lines and records reaching 65,536 bytes
  including the marker. Only the framing reader uses the C locale;
- `build` converts the validated plan into a mode-`0600` aria2 input file and a
  version-2 manifest inside the separate mode-`0700` metadata directory.
  Media staging stays in a private child of the processing directory.
  With `--with-identities`, it reports the input and manifest in that
  order using the ownership line described below and a final period.
  Without this flag it reports the transfer count as before.
  The manifest binds output/staging identities and existing component and
  assembled PLAN names are refused. For ordinary direct video, a preflight also
  checks the known MKV result in the actual final directory by descriptor and
  recorded directory identity, even when processing uses a private workspace;
- `commit` validates completed staging files and publishes every component to
  the exact yt-dlp-selected destination without overwriting an existing path,
  rolling back partial publication when possible. A real kernel no-replace
  rename supports local filesystems without hard links; no unsafe rename
  emulation is used. In `publish_without_overwrite`, the source inspection
  immediately before linking, the link and its no-replace fallback can
  raise validation errors (status 65) with the failing operation's errno.
  If removing the staging name fails, the helper keeps the published name
  for rollback unless both names still identify the original component.
  A source unlink error returns 70 after successful rollback. Incomplete
  rollback returns 65 even when a collision or interruption triggered it.
  The engine maps both 65 and 70 to 65 and preserves any collision or
  interruption status the helper returns.

Private plans, manifests, and staging directories must belong to the effective
user. Commit rejects duplicate staging sources before publishing any component,
and still handles destination collisions that appear after the build check.
When checking direct destinations, private plan outputs, native inputs or an
ownership record, only a missing entry establishes absence. A lookup error
stops preparation, replacement or publication before changing the checked
entry. Native preflight still invalidates its resume binding first. Dangling
links count as present. These checks do not replace exclusive creation,
ownership validation or atomic publication.
The early assembled-name check prevents a known final from triggering fresh
component downloads or metadata rewriting, and does not report existing media
as a newly validated success. It is not an atomic publication mechanism: direct
and native local yt-dlp postprocessing still have a pathname collision window
after that preflight. A separate private POST/rebased-plan transaction would be needed to
close it while preserving interrupted-download resume. The same-user advisory
lock does not exclude unrelated writers; descriptor-bound workspace publication
and the separate HLS/Firefox remux publication already refuse late collisions.
Before transport classification, replay planning and native preflight, selected
HLS must satisfy the shared metadata admission policy. The plan validation
checks inherited/root metadata and the selected components, including live
signals that survive the frozen replay; unselected formats do not authorize or
veto the selected transfer. Each selected component needs an explicit false
live flag or recognized non-live status, with a finite positive duration accepted
as a compatibility hint when Generic VOD metadata omit both flags. This duration
is not proof that every referenced manifest is non-live, and it never overrides
a live or malformed flag. A sibling component's non-live flag does not grant
admission. The common replay shape check also rejects a present `_type` other
than `video` and nested download/format lists in selected components, so replay
cannot reach an unexamined extraction or selection level.
Live, conflicting or uncertain HLS is refused with
status 65 and the controlled `HLS_LIVE_UNSAFE` diagnostic, without copying URLs
or headers into the diagnostic. This includes public live URLs and the
YouTube HLS/Firefox profile: a missing token-like query is not evidence that a
URL is public. Discovery may already have used the network, but the rejection
precedes media transfer, the FFmpeg downloader and successful-result publication.
yt-dlp can select `FFmpegFD` for live HLS before honoring the configured
`--downloader 'dash,m3u8:native'`; the native option alone is not an argv privacy
boundary.

An admitted recording can still reach FFmpeg. yt-dlp reads the media playlist
first, then delegates an encryption method that it does not implement. It also
delegates every protocol without a native downloader. The classifier therefore
returns `transport=isolated` unless every selected protocol is in
`SELF_CONTAINED_PROTOCOLS`. The engine then runs two passes on the same frozen
plan. The transfer pass sets `--ffmpeg-location` to the private metadata
directory, which contains no program, and receives no postprocessing option.
yt-dlp finds no FFmpeg there, so it transfers the media itself or refuses it
with `YTDLP_FFMPEG_REFUSED`. The media pass starts only after status 0. It finds
the completed components, merges, repairs, remuxes and tags them, and owns the
result record. `--fixup force` restores the HLS repair that yt-dlp otherwise
reserves for media transferred by the same process. The planning and subtitle
passes use the same FFmpeg location because an extractor can request a test
transfer.

Two requests need an external tool whatever the protocol. A clip or a start
offset (`section_start`, `section_end`) makes yt-dlp cut the remote media with
FFmpeg, and RTMP uses rtmpdump. The helper refuses both before media transfer
with status 65 and `TRANSPORT_UNSAFE`. When the selected protocol is absent,
null or an empty string, the helper also checks the URL scheme for RTMP.
Direct HTTP(S), DASH and other native transfers retain their existing transport,
supervision and publication contracts.

The classifier sends other unsupported transport features to native yt-dlp. Malformed
URL/header fields encountered during direct classification remain validation
errors; an earlier native fallback does not inspect every remaining field and
leaves unsupported transport handling to yt-dlp. Subsequent build/publication
path checks remain mandatory on their respective paths. Header names repeated
with different casing are not replayed through aria2. Rejected protocol fields
are never copied into diagnostics.

Component format IDs accept Unicode word characters, dots, hyphens and colons
as literal filename data; separators, whitespace and control characters remain
invalid for both resource reservation and direct/native component preflight.
IDs remain unchanged in the replay and component names; NFKC/casefold applies
only to reservation families. Network destinations process components in a
private local workspace. This admission does not qualify colon-bearing names
against every SMB/Windows server's filename rules.

URLs and replayed HTTP headers are written to private files rather than command
arguments. aria2 diagnostics pass through byte-oriented, scheme-case-insensitive
URL redaction, including malformed UTF-8 input. GUI snapshots and Zenity
diagnostics apply the same case-insensitive masking without changing URL data.
The stderr boundary of `run_supervised_ytdlp` instead emits only closed,
constant diagnostics. Neither an apparently safe prefix nor removal of known
secrets permits external text to pass through. Unsupported URLs, selected HTTP
errors, unavailable formats and streams that need FFmpeg receive useful
categories; other messages receive a generic privacy notice. Categories describe a yt-dlp report, not an
authenticated fact about the remote server. HTTP reasons, Generic identifiers,
URLs and arbitrary suffixes never enter the emitted messages.
The pipeline shell waits directly for the producer and the filter, including
during graceful group cancellation. The filter keeps draining until EOF.
The filter is embedded Python in the engine, using the existing Python runtime;
there is no new installed helper or raw diagnostic log. Lines are limited to
4096 bytes; output is limited to 64 messages (including a limit notice) and
16384 bytes per invocation. Parsing retains at most one bounded line; overlong
lines are discarded through their newline. The filter continues consuming through EOF
after its emission limit. Producer stdout bypasses the filter byte-for-byte,
preserving JSON, results and progress. The pipeline captures `PIPESTATUS`
immediately, prioritizes filter failure and otherwise preserves the producer's
status. The unbuffered writer requires the full diagnostic byte count before
flushing and accounting for a message. A short or missing count fails the
filter even if the producer succeeded.

Both diagnostic pipeline shells disable job control and `errexit` so they
can wait for every stage and inspect the final statuses. Each last filter
runs in an explicit subshell so its `exec` cannot replace the shell that
collects the statuses, even with `lastpipe` enabled.
The aria2c shell captures the `pipefail` result and the number of
entries in `PIPESTATUS` in one command. It exits with 125 unless all three
statuses are present. Otherwise the rightmost failure wins, so a filter
failure takes precedence over the aria2c result.

The GUI and engine enable pathname expansion for procfs inventories, including
the sentinel launched with exported `SHELLOPTS`.
Local phase/status diagnostics and GUI log viewing remain available.
This boundary covers stderr from supervised yt-dlp calls; it does not sanitize
structured stdout, personal titles or local paths elsewhere in the application.
Diagnostic filters ignore cooperative termination signals
until the producer closes its pipe, draining its final cancellation output;
unexpected filter failures remain fatal. Fragmented DASH and admitted non-live HLS,
unsafe headers, URL user information, unrepresentable formats, and HTTPS on an
aria2 build that lacks the required safety capability stay on yt-dlp's native
transport. Cleanup revalidates the recorded filesystem identities of the
transaction-owned plan, cookie jar, aria2 input, and transfer manifest
immediately before pathname removal. Only a successful batch allocation
can register the URL file for cleanup. Both the post-transfer and EXIT
paths recheck its parent and file identities. An ambiguous removal also
prevents recursive disposal of the metadata directory. Remove the registered
replay by identity along with the other known secrets even in that case.
For resource planning the engine requests a framed receipt. The helper
pins its exclusive creations, writes an ASCII `owned DEV:INO DEV:INO` line
(initial state, signed replay), then the sorted lock records and a final
period. The engine defers signal handling through registration and compares
both identities with regular files before taking any lock. A collision or
an incomplete identity line cannot authorize removal. A mismatched replay
stays untouched. The initial state can later be replaced by checkpointing.
If an exclusive open succeeds but the first metadata read on the new
descriptor fails, the writer reports `PRIVATE_STORAGE` with the original
error number and closes the descriptor. No payload was written. An empty
private file can remain because its name alone cannot authorize removal.
On output or state close failure the helper rolls back the signed replay
by identity. A failure closing the last replay pin can leave private
state without signed URLs in a preserved directory. Standalone callers without
`--with-identities` still receive only lock records.
An earlier transfer failure or cancellation takes priority over a secondary
error removing the URL batch or the private aria2 input. After a successful
transfer either removal error is fatal (13). A changed input blocks commit
and recursive cleanup regardless of transfer status. The engine registers
both build identities before replaying deferred signals. A single stat
must confirm both identities, owner and mode 0600 before launching aria2.
Neither build pathname is eligible for marker-only cleanup. If the receipt
is missing or truncated, unregistered files stay in the private directory
for recovery. An output error inside the helper rolls back both creations
by identity. A failure closing the last input pin can leave the manifest.
Negative shell file tests cannot distinguish absence from a lookup error.
For a missing registered file or a marker fallback, confirm absence with
`lstat`. Check unclaimed names together before allowing a recursive sweep.
Only ENOENT counts as absent. A dangling link, an inaccessible parent,
failure of the probe or an empty reply vetoes that cleanup.
This also applies to the temporary path record and HLS remux. An
inconclusive lookup protects the corresponding workspace. The remux
name, identity and open descriptor remain available for EXIT cleanup.
Both the browser-assisted HLS and selected-track paths use the same MKV
remux. If the engine requests shutdown while supervising FFmpeg, the
interruption message reports the engine's exit status. The same status
from the tool alone does not establish a shutdown request. A failed
launch and a tool exit can yield the same status, so the error reports
the remux status without identifying which process returned it. Both
paths keep the error event and the last known source path. A retained MKV
is reported as verified only after its identity is checked again.
A failed move can still have renamed the file. If the location cannot be
confirmed, the diagnostic gives the last known path and asks the user to
check the same directory for the renamed file.
The temporary MKV remux is kept open from
before FFmpeg starts, the result record is likewise opened and authenticated,
and their primary no-overwrite publications are bound to those descriptors
instead of their mutable names. A replacement that is visible at an identity
check is preserved for diagnosis. As with the installer transaction, a process
running under the same Unix UID remains in the same trust domain and can race a
later path-based cleanup after its final check.
If an otherwise owned staging directory must be preserved because it contains
an unknown artifact, validated private authentication metadata is still removed
before the directory is left for diagnosis.
Flat transfer-staging cleanup acquires one NUL-delimited inventory. If pipe
creation leaves the background PID unset or unchanged, cleanup preserves the
staging and the original exit status without waiting on a previous job.
A newly registered producer is reaped even if the reader's redirection fails.
Both sides must succeed before validation of every entry and any deletion.
Removal uses only that inventory; an incomplete enumeration or unknown
entry preserves the staging, and a later added entry is never swept by a second
scan. Sensitive metadata lives in the separate authenticated metadata directory.

The helper is Python because structured JSON parsing, URL decomposition,
file-mode inspection, and transactional manifest handling are clearer there
than in Bash. JSON shape and transfer-count checks follow `json.load`; there
is no explicit pre-parse byte or nesting-depth bound. Large metadata can
therefore consume substantial memory, and transfer-count limits must not be
described as a parsing-memory limit. When the JSON decoder refuses a numeric
field or nesting depth, the helper reports a controlled data-validation error.
Its SPDX-plus-module-docstring header is the project-wide Python identity
contract; `SHELL_STYLE.md`'s Bash banner does not apply.

`private-root`, `media-local-safe`, `check-space`, `publish-media` and
`cleanup-workspace` reuse the same installed storage helper. Disk capability uses a conservative
ext2/3/4/XFS/Btrfs/ZFS allowlist; metadata also permit tmpfs. Filesystem identity
is checked on opened descriptors, not inferred from HOME/TMPDIR or a `cifs`
name alone. The disk-space estimate is three times known component bytes plus
64 MiB. Unknown sizes and later ENOSPC remain explicit runtime limitations.
During setup, `private-root` (including `--disk`) and `coordination-roots`
must complete successfully before any returned directory is used. The
engine exits on helper interruptions (129, 130, 143) before the callers
can translate an ordinary storage refusal to 73.
Before transfer in a separate workspace, `check-space` must return 0.
The engine preserves 129, 130 and 143, maps other failures to 73 and
leaves the specific insufficient-space diagnosis to the planner.
The planner opens private JSON inputs and local media sources with
`O_NONBLOCK` so a substituted FIFO cannot stall the open waiting for a writer.
It checks the open descriptor for a regular file before reading any bytes.
This does not bound ordinary disk I/O. After the initial private-file
check, a system error while opening, reading, inspecting or closing a
JSON input produces PRIVATE_STORAGE with the available errno. Invalid
JSON or UTF-8 produces PLAN_INVALID. Both retain status 65 and the
original failure takes precedence over subsequent cleanup errors.
Cleanup requires a child name under a verified physical parent. It rejects
a filesystem root or a final `..` before opening the parent. It then
authenticates the live session's workspace identity and snapshots its tree;
foreign ownership, links, mount boundaries or replaced entries are preserved.
Both the portable launcher and workspace cleanup require LF termination
on every ASCII fdinfo line, no CR and exactly one decimal `mnt_id` field.
Directory mount boundaries are checked with the opened descriptors' Linux
`/proc/self/fdinfo` `mnt_id`, not `st_dev` alone: a same-filesystem bind mount
still has a distinct mount identity. The workspace must share its immediate
parent's mount; every opened subdirectory must share that workspace mount
before recursion in both the inspection and removal passes. Missing, malformed
or ambiguous mount identity stops cleanup conservatively. Mounts elsewhere in
the ancestor chain, such as a separate `/home`, remain legitimate. Open
descriptors stay anchored if a mount subsequently covers their pathname; no
distinct mounted directory is recursively traversed through those validated
descriptors. This is not a transactional deletion or a defense against a
hostile administrator: a late change can preserve the remaining tree after
already-validated siblings have been removed. The kernel interface is described
in [the Linux proc documentation](https://docs.kernel.org/filesystems/proc.html).
An ambiguous component stage, path record, HLS temporary or repaired source
also prevents recursive cleanup of its parent workspace. These preservation
decisions survive finalization even after a component clears its path variables.
The final native transfer and the yt-dlp replay after aria2 both clear the
previous wait status before launch. A successful worker reap protects the
local media workspace even if a signal arrives before the caller returns.
Until validation or remux binds the file name and inode, EXIT reports and
preserves the workspace without claiming a valid result. This also covers
an unreadable path record or a new MKV awaiting identification. An earlier
planning or aria2 success alone cannot protect partial files. After a collision,
a positively identified regular file can be kept alongside the repaired
source and verified remux while unrelated scratch files are removed. A
workspace remux must still match its recorded name and inode at validation.

Native yt-dlp `.ytdl` state currently contains fragment position/count and opaque
extra state; HLS WebVTT may add timing/deduplication state. aria2 HTTP control
files contain binary piece/transfer state, including transient `.aria2__temp`.
Neither extension alone establishes safety. In network sessions all of these
remain on the local private media disk. Native partial resumption is unchanged
for trusted local outputs; isolated network sessions restart after cancellation.

No-replace rename cannot bind its source name conditionally to an open inode.
For a shared destination, the copy remains descriptor-bound and publication
checks the temporary before and final inode after the atomic operation. A
concurrent replacement is an error with the local source retained; no claim
is made against a malicious server or writers modifying deliberately shared
media after publication. Advisory locks coordinate this user's local launches,
not separate hosts. Normal HLS/DASH fixtures are qualified, and HLS with live
or inadmissible live-state metadata is refused before downloading. A delegation
after a non-live manifest is read fails in the isolated transfer, where yt-dlp
cannot find FFmpeg. This covers the downloader selection of the qualified yt-dlp
versions. It is not a general confidentiality certification of yt-dlp or FFmpeg.

### Private helper exchange formats

These are local interfaces between the adjacent engine and helper, not public
network protocols. Data files are private regular files; syntax never replaces
owner/mode/path/identity checks. Diagnostics go to stderr. CLI usage errors use
status `2`, validation failures `65`, OS failures `70`, existing destinations
`1`, and handled publication signals `128 + signal`. Unsupported transport
features can select native transport before all fields are inspected;
malformed fields encountered during validation are errors, while native
fallback leaves unsupported transport handling to yt-dlp.

For the private aria2 helper and its subcommands, `--help` writes to
standard output and exits with 0 only after delivery. A closed descriptor,
a full destination or a pipe without a reader yields 70. The helper sends
only a short error to standard error if available. Argument errors still
use status 2. Neither help nor invalid usage runs a transfer handler.

When writing a machine reply fails outside media publication, the helper
keeps `IO_ERROR`, errno and status 70, and identifies the output channel.
For `commit` the components were already published before that write.
A failed `publish-media` receipt identifies standard output as the failed
channel and keeps its publication context and recovery advice. Handler
registration failures precede publication. A handler restoration failure
can follow a completed transfer. Neither failure diagnoses a storage fault.

Human diagnostics are separate from these machine interfaces. Stable bracketed
identifiers classify important failures without changing their numeric status.
The helper renders controlled reasons, operation labels and bounded system error
numbers; raw OS exception text and private header/component names do not cross
this boundary. Publication context distinguishes work that has not reached an
atomic attempt from an uncertain final outcome, and does not promise a validated
recovery source before its identity/content checks. Advice cannot authorize a
retry, cleanup, overwrite or process signal. The engine preserves its existing
status/validation lines and machine events, and adds only contextual advice.
GUI advice to open a log is attached only after a safe diagnostic is available;
the fallback must never offer the raw live log.

| Exchange | Producer / consumer | Schema and rejection policy |
| --- | --- | --- |
| yt-dlp plan | Planning pass / `classify`, `build`, `check-native-final` | UTF-8 JSON from `--dump-single-json --no-clean-info-json`; upstream schema, not a project version. Exactly one `requested_downloads` object is required. Unknown yt-dlp metadata is not globally rejected; selected fields, component count and paths are validated before use |
| Classification | `classify` / engine | Two LF-terminated `key=value` lines containing `transport=direct`, `transport=native` or `transport=isolated`, then `transfer_count=N` where N is 1–16 without leading zero. The reader accepts either order and requires each key exactly once with a valid value. Unknown keys are rejected |
| Direct-transfer manifest | `build` / `commit` | JSON version `2`, six top-level fields described below; no v1 compatibility. Unknown keys are ignored, not a strict closed-key schema |
| aria2 input | `build` / aria2c | aria2's line format: one URL followed by indented `out=...` and allowed `header=...` options per item. Contains sensitive replay data; it is not the manifest and never belongs on a shared destination |
| Build receipt | `build --with-identities` / engine | ASCII `owned DEV:INO DEV:INO`, LF and a final dot. The engine checks both identities, owners and private file modes before transfer. Without the flag the helper emits `transfer_count=N` plus LF |
| Commit summary | `commit` / engine | ASCII `published_count=N` plus LF. The engine discards the summary and checks exit status. It preserves 129, 130 and 143 even when only the helper received the signal. No failed commit starts replay. A failed summary write returns 70 from the helper and preserves completed files |
| Published media path | `publish-media` / engine | Require the selected directory and source basename byte for byte, followed by exactly one LF. A helper write failure returns 70 with `PUB_UNCERTAIN` at `result-record`. The engine rejects an inconsistent receipt with 73 before recording success. The destination can already exist. Preserve the local source and inspect the destination before retrying. |
| Native final preflight | `check-native-final` / engine | One absolute yt-dlp output template plus LF, frozen basename with literal-template escaping; dynamic video extension, literal validated audio extension paired with the final format selector. Used as the last output option; nonzero status aborts before native download |

When `classify`, `build` or the final `check-native-final` returns 129, 130
or 143, the engine preserves that status even if only the helper received
the signal. No reply from a failed helper authorizes a transfer. During
`build` the engine handles its own deferred stop first. A destination
collision still returns 1 for the builder and native preflight. Other
helper failures at these three steps return 65, except that the Firefox HLS
preflight passes through the helper status.

The manifest producer emits `version` (integer 2), `output_dir` and
`staging_dir` (absolute path strings), `output_identity` and `staging_identity`
(two-element `[st_dev, st_ino]` arrays), and `items` (1–16 objects). Each item
has `staging_name` (`item-NNN.download`, three decimal digits) and `destination`
(contained absolute path). Names and destinations must be unique. There is no
absent/unknown sentinel for these required values. The consumer compares the
version and identity arrays to expected values. The version and both
directory identity pairs require JSON integers. The consumer rejects
changed directory identities, unsafe paths, empty/nonregular/symbolic sources,
remaining `.aria2` control files and existing destinations before publication.
Only a missing control entry allows that component to proceed. A dangling
link counts as present. Any other lookup failure stops the entire plan
with an I/O error before the first publication.
Before resolving either directory, `commit` rejects embedded NUL or a path
that cannot be encoded for the filesystem. The filename checks still apply
separately to each destination.
The manifest contains no URL, cookie or header. JSON whitespace has no meaning;
neither plan nor manifest parsing has a pre-parse size bound.

Future incompatible manifest meanings need a new version with an explicit
reader policy. Classification and summary records have no version field: adding
classification keys would break the current strict reader, so their producers
and consumers must change together. Ignored JSON keys are not authority to
change the meaning of existing fields.
The engine disables inherited Bash `nocasematch` on entry. Protocol keys,
transport names and ownership receipts use literal case in every locale.
The engine validates each classification field as it arrives. An empty
transport fails immediately even if followed by a valid one. The capture helper
requires and removes exactly one final LF. The reader rejects every blank
line, including one left by an extra final LF, and any unrecognized field.

### Track catalogue, selection and assembly

`src/private-art-tracks.py` owns the selection policy identifier. The transfer
classifier loads it only for a provider plan requiring this binding. The
media validator reads it from the same adjacent module used for track roles.
An obsolete binding requires a new selection. The engine validates the
explicit YouTube profile before it infers any default track preset.

Discovery and media validation share the language grammar. A primary code
can carry a four-letter script, a two-letter or three-digit region, or both
in that order. Extractor keys and track-local accessibility suffixes use the
same prefix grammar. For a script without a region the key parser uses the
registered public script codes in the [IANA language subtag registry](https://www.iana.org/assignments/language-subtag-registry/language-subtag-registry).
For example, `zh-Hans` identifies a script and
`zh-Hans-acc` also marks adapted subtitles. Earlier catalogue bindings
require a fresh analysis. The muxer and final probe compare
the primary language only after validation of the whole tag. Extractor
suffixes such as `-forced` and `-acc` describe roles separately.

For video accepted by the track-selection helper, the GUI starts the ordinary
supervised engine with private `--track-catalog` and `--track-selection` paths.
After metadata extraction the
engine calls `src/private-art-tracks.py` inside a timed supervised worker. The
helper reads the HLS rendition metadata, normalizes languages and roles,
excludes hearing-impaired subtitles, comfort audio and audio description before
ranking or deduplication, and identifies exact aliases without fetching subtitles.
Positive evidence follows a resource across its aliases. Language alone never
establishes a role. The extractor may mix ordinary and adapted tracks under
one key. Explicit evidence localizes the adapted resource in a mixed group.
For a supplied DASH manifest only an exact representation can inherit its
adaptation set's roles and audio purpose. Ambiguous identities stop discovery.
The diagnostic contains counts by role only. Absent or indistinguishable
metadata cannot establish a role from the contents of a recording.
On a direct programme URL, plain video uses automatic audio without subtitles.
Audio-only replay is restricted to one eligible source. Recheck partial files
before transfer and the output stream roles with the final duration probe.
An indirect extraction
without the required selection binding fails before transfer. Reanalyse old
catalogues and plans to obtain the new policy and source identities.
Track language takes precedence over a global version label. Complete and
forced subtitles remain separate; `transcribes-spoken-dialog` alone is not
an exclusion. Explicit provider-specific rendition roles take precedence over
a narrowly scoped resource-name fallback, including `_st_VA-MAL_` in a raw
`de-forced` key.
For each metadata body returned by the HTTP opener, the fetcher reads to EOF
within the request and aggregate byte limits. It refuses incomplete bodies and
charges bytes delivered to its reader, including partial data reported on error.
It takes the bytes already received at each read, so a slow server cannot
postpone the check of the analysis deadline between two reads.
It caches a complete body only after its stream closes successfully. The opener
handles intermediate redirect bodies separately. A refusal by the track header
or URL policy closes its intermediate response without consuming its body.
During discovery, urllib computes a new Host for each destination. Its
non-forwarded Host matching the current authority is local to that request.
An explicit Host still requires the same origin. All other fields retain
their usual origin checks.
For discovery, compare HTTP requests without client-side URL fragments.
Check all aliases of each master for conflicting headers before the first
fetch. Fetch the first spelling once per request and associate the DASH
representation table with every alias.
Normalize the scheme consistently with and without a fragment. Preserve
queries, including an empty query delimiter. Earlier private catalogues
and replays require fresh analysis. A shared DASH manifest,
including one named with a fragment, still requires a representation match.
Keep each chosen source URL intact for the private plan and replay checks.
Reject previous catalogue policies at apply and replay, including audio-only
replay, so a saved duplicate cannot re-enter through an old selection.
Group exact subtitle aliases only after accessibility filtering. Compare
all keys for one request and representation before choosing a reliable
language. Conflicting reliable primary languages require quarantine.
Cross-host subtitle aliases require content identity. The HLS proof binds
each segment's bytes, length, order and preceding clock discontinuity.
Each selected native HLS subtitle playlist must pass the shared segment
parser before handoff and again on replay. The proof and cue readers use
the same parser. It requires a finite list of 1 to 4096 segments and refuses
encryption, initialization maps, byte ranges and gaps. Alias content
comparison retains its stricter limit of 128 segments. Malformed quotes in master `#EXT-X-MEDIA` attributes
fail discovery. Replay checks the saved proof format, agreement and plan
provenance without fetching the remote bytes again.
Each selected private entry must be an object before any subtitle fetch.
The private source identity binds the exact transfer protocol from discovery
through playlist freezing and replay. A missing protocol remains valid for
direct subtitles. The handed-off protocol must agree with the frozen source,
including when a checkpoint has a consistent plan digest. Older private
catalogues and plans require a fresh analysis and selection.
Entries whose language remains unknown or contradictory are retained
in private quarantine with a bounded diagnostic, outside every selectable
inventory. They are never automatic fallbacks or payload requests. Distinct
resources with reliable language metadata remain selectable; any subsequent
content comparison is deferred until a nonempty selection is confirmed.
Excluded subtitle content is never fetched to establish alias identity.
Track source requests and redirects reject URL user information, including
an empty user field, and malformed or out-of-range ports before opening
the target. This also applies when all request headers are public.

The catalogue binds inherited HTTP headers to the originating resource and preserves an explicit empty header table. A native subtitle request can follow redirects through several backends. Initial selection and resumed plans require an explicit subtitle header table containing only the replayable header names allowed for cross-origin catalogue requests. These names are User-Agent, Accept, Accept-Language and Sec-Fetch-Mode. This policy assumes their values are ordinary request metadata. The catalogue rejects conflicting master scopes and cannot infer a private header’s origin when its parent has no identified URL. Cached selections made before origin binding require fresh analysis.

Before requesting subtitle bodies, recompute the discovery identity from
the ordered public choices and the private source identities keyed by track ID.
Each private row must project to its matching public choice. During replay,
compare each retained row's ID and source identity with the corresponding
expectation and the delivered source. Check the video source and the expected
video and audio format IDs against the selected formats. This checks consistency across files,
without authenticating a coordinated rewrite of all inputs.

The private catalogue retains source/provenance data. A separate public-field
catalogue contains only bounded nonempty labels, track IDs and roles, published
atomically into the GUI's private session. The 30-minute confirmation period
starts once the public catalogue is ready. Track analysis has its own
180-second timeout. The engine remains cancellable during both steps.
Before rendering rows or accepting a checklist answer, the GUI reads the
catalogue and the current selection from single-link private files, each
limited to 65,536 bytes of UTF-8. Both paths use the engine's JSON decoder
and selection validator on the same snapshots they consume. Duplicate keys,
nonfinite numbers and inconsistent selection state stop the exchange with
status 65 before any rows or choices are returned.
Each internal reply carries NUL-terminated UTF-8 fields followed by one
`0xff` byte, which is impossible inside UTF-8. Bash checks the marker and
field count before using any ID. A short read ending on a valid ID cannot
silently replace a multiple selection with a single choice.
The GUI offers exactly two checklists, each with Cancel and Continue: audio,
then subtitles with No subtitles as the first row. There is no mode selector
or confirmation summary between these choices and the existing transfer.
At least one audio must be checked. After audio Continue, the helper computes
the actual default audio and the corresponding initial subtitle checks.
An empty subtitle checklist means none. Checking No subtitles together with
tracks refuses confirmation and redisplays the same checklist with an inline
error and the checked values preserved. The GUI never arbitrates that conflict.
Only a valid second Continue publishes the selection to the waiting engine.
The selector's refusal (65) is distinct from failure to open its private
log or to move the draft into place (73). An open failure prevents the
selector from running. The shell opens the log in a child so a broken
diagnostic pipe cannot terminate the GUI during that open. The same
isolation applies to both checklist writes and all four reply opens.
Only the reply open suppresses shell diagnostics. After a successful
open the validator retains its own stderr for a fixed refusal message.
Storage failure at those boundaries returns 73. A refused or incomplete
reply remains a validation error (65). A failed move never releases a
previous choice.
The version 2 JSON selection records automatic versus explicit intent,
catalogue identity, selected IDs and defaults. Before display, summary or
application, the complete inventory must reproduce the requested modes,
track IDs, defaults and notices. Explicit choices retain their order.
Replay validates the bound request and the effective selection against
the retained tracks and merged aliases. This partial inventory cannot
reconstruct the initial proposals. Final GUI subtitle choices are
always explicit custom or none. A new URL starts a new selection. Reliable track-local
original-language evidence takes precedence over French dubbing. When it is
absent or ambiguous, the fallback prefers ordinary French, then an explicit
source default. Remaining ties are resolved by normalized language and
track ID, independently of display order. A notice explains the missing
or ambiguous original. Multiple
audio selections prefer an included original as their default, then retain an
explicit default when still selected, otherwise use deterministic ordering.
Automatic subtitles follow that selected default audio: French requires none; a known foreign
language proposes a unique complete French translation. Missing or ambiguous
complete French subtitles leave the selection empty with an explanation;
forced subtitles never replace them. Unknown audio language also leaves the
automatic subtitle selection empty, including generic multilingual identifiers
such as `mul`. The displayed default label follows the actual checked proposal;
row highlighting is never treated as a check. Manual subtitle choices are not
recomputed after confirmation. Unavailable/excluded/quarantined IDs, obsolete
selections or stale catalogues fail closed. The reliable-language admission
policy is bound to the plan so old ambiguous checkpoints cannot bypass it.
CLI presets use the same helper
and policy; old `--arte-*` names remain compatibility aliases.

`apply` writes the expectation and options before publishing the private
selected plan. The engine registers its identity before reading the summary.
Switching the active input leaves the original plan registered. EXIT checks
both names separately and removes each authenticated plan even when a
replacement prevents recursive cleanup. An unregistered selection left by
a refusal or interruption cannot authorize deletion.

`apply` freezes a separate plan containing the video chosen by the existing
quality policy, one representative per selected audio track, and only selected
normalized subtitles. Selected possible aliases are compared under process
supervision before freezing child playlists and the execution plan. Proven
duplicates collapse; differing resources remain distinct. The verified track
summary precedes media transfer. It preserves literal Unicode format IDs. Native yt-dlp
replay uses that restricted format list and exact literal selectors with audio
multistreams. The track helper sends the engine one ASCII record of comma-separated
subtitle IDs followed by LF. An empty selection sends LF alone. An incomplete
write fails before acquisition. The engine checks framing and key syntax
before progress or workspace creation. Missing output is invalid even on
success. A producer failure keeps its status. An earlier subtitle-only native pass uses this
explicit list and preserves the original WebVTT and raw fragments in private
storage. Frozen child playlists bind HLS fragment/mapping evidence; excluded
renditions are filtered before these requests. Neither pass extracts the
webpage again, selects all formats, or requests unfiltered subtitle languages.
An empty subtitle selection bypasses child subtitle playlists, alias payload
requests, the subtitle workspace, native subtitle pass, cue-reference builder
and conversion. Media remuxing/validation requires no subtitle reference and
rejects any subtitle stream; an old nonempty resume plan cannot be reused.
Native and remux argument arrays use UTF-8 bytes and a NUL after every
element. The helpers check the complete write. A missing, short or failed
output returns 65 before the engine reads the file into a Bash array.
The private remux stream starts with a NUL-terminated ASCII `argc=N`
header counting only FFmpeg arguments. Reject a missing or mismatched
count, including a complete prefix ending at an argument boundary. Install
the engine and helper together. Before FFmpeg the engine measures and
reads the remux file through the same open descriptor. It admits up to 512 nonempty arguments within 1 MiB and
requires the header and all argument bytes, including delimiters, to account
for the entire file. This handles incomplete reads and a missing final
NUL. The successful helper remains responsible for the content and order
of the vector. The maximum selection of 15 audio and 32 subtitle tracks
uses 425 arguments, including 32 local subtitle paths.
The media pass obtains its six arguments from the same process that verifies
the selection summary. It checks the selector against the ordered components,
validates the display fields and reserves stdout for the arguments. A write
failure on stderr can lose the summary but cannot reject a valid argument
vector or admit an invalid one. Without an options file the summary itself
is the requested output on stdout. Earlier
vectors asking yt-dlp to embed or convert subtitles are incompatible.
The expected-result file
binds the actual plan digest and source identities. `arte_selection` also
enters the filename-family resume binding with the exclusion policy, default
dispositions and postprocessing contract. Earlier checkpoints, different
selections and changed sources cannot admit incompatible partial files.
Signed URL changes may conservatively require a fresh selection/transfer.
The actual resource-helper replay is checked against the selected plan before
both native passes. Native preflight rechecks the reserved family against its
admitted ownership snapshot, including late subtitle/conversion collisions;
a refused foreign resource invalidates resume authority before cleanup.

`src/private-art-subtitle.py` builds cue references independently of FFmpeg.
Its bounded UTF-8 parser handles BOM/line endings, cue IDs, text entities,
basic text markup, NOTE, unused STYLE/REGION and overlapping cues. WebVTT and
SRT readers consume runs of blank separator lines together after normalizing
line endings. A separator starts with an empty line. A space-only line
inside a cue belongs to its text. A timing line following a cue ID takes
precedence over a metadata keyword in that ID. A missing cue ID stays absent
across HLS fragments. Original settings remain in the private reference.
Standard UTF-8 SRT deliberately drops positioning. Active CSS, regions,
ruby/karaoke or an unsupported clock change cause a controlled refusal.
Check STYLE definitions and class use across all raw fragments of the same
track, even when the merged VTT has lost a later definition.
Only proven repetitions across neighbouring raw HLS fragments are
deduplicated. Compare both endpoints on the common 90 kHz
clock before rounding to SubRip milliseconds. Timestamps are mapped once.
The native merged VTT is compared with this independent reference rather
than trusted as a cue-count oracle. When a nonfinal fragment with cues lacks
a trailing LF, the merged VTT can join two timings in one block. Only this
merge error may use the controlled writer after the full raw inventory,
individual fragments and clock have passed. Reparse the complete merge with
only the missing separators inserted. If intervening fragments contain no
cues, the separator belongs before the next fragment that has a cue.
Require matching raw cues and the first timestamp map. No rounded EXTINF accumulation or
first-cue rebasing occurs. SubRip millisecond quantization rounds mapped ticks
to the nearest millisecond. Empty segments without a timestamp map interrupt
cue deduplication but supply no clock sample. Carry any discontinuity forward
to the next sample. Accept a 33-bit rollover only between explicit maps.
A backward step or a forward step of at least half a cycle is ambiguous and
stops conversion.

One small conversion fixture probes the installed FFmpeg before any track
conversion. It checks STYLE and REGION blocks, a cue ID starting with NOTE,
overlap, multiline text and character references including nonbreaking spaces.
A decoder that cannot preserve the fixture uses the bounded controlled SRT
writer for all selected tracks. A capable decoder's real conversion is checked
against the source reference. When several cues share both text and millisecond
endpoints, use the controlled writer even after a successful probe. Check
the prepared SRT with a local FFmpeg stream copy before any audio or video
transfer. Its demuxer can silently drop a repeated packet even with a
successful exit. The independent final MKV check still compares every cue.
The probe and the reference reader require distinct subtitle IDs in the
catalogue key format before using them as file names or cue-map keys.
Before opening any prepared SRT, the reference reader checks the selection,
plan and all subtitle source digests against the corresponding expected
values. Each must be present as 64 lowercase hexadecimal digits. Remux and
final validation additionally check the executed plan itself.
Truly empty selected sources have a distinct error.
The helper preserves specific subtitle and track diagnostics. For an
unclassified error, including a missing converter or failure to write the
reference, it reports incomplete verification and returns 65. Such a failure
does not establish that the track selection is invalid.
The private reference is published before its summary. If stdout is absent,
skip the summary. A failed write to an available stdout returns 65 with a
separate diagnostic. Write the summary directly to avoid a late flush
changing the process status to 120. The engine reports incomplete subtitle
preparation for a failed build, since verification may already have succeeded.
Original VTT, fragments, generated SRT and cue
references remain in the private metadata session until the normal cleanup.
This data policy follows the [WebVTT specification](https://www.w3.org/TR/webvtt1/)
and the timestamp-map boundary in [HLS section 3.5](https://www.rfc-editor.org/rfc/rfc8216#section-3.5).

`src/private-art-media.py` probes the assembled intermediate before a local copy
remux. It checks exactly one content video and the planned audio/subtitle
counts and packet evidence; unexpected tracks cannot be hidden by mapping.
The multitrack yt-dlp merger uses copyts with negative-timestamp adjustment
disabled; fixups and metadata passes that could rebase streams are disabled. Retained
native A/V components supply independent packet-clock evidence for each
merged stream. FFmpeg copies the A/V streams and adds only the selected,
verified SRT inputs, then explicitly sets language, title and
default and forced dispositions while stripping extraction metadata and chapters.
The source component, merged streams and final MKV are checked for excluded
roles before publication, including stream dispositions and surviving titles.
Reject repeated JSON keys in probes and private media inputs before one
object can hide another. Read the stream language key case-insensitively
and reject multiple spellings within one track.
Source audio may omit the tag or report the complete code `und` in any
letter case. This exception does not cover subtags such as `und-Latn`.
Other tags must agree with the selection, including in retained component records
and the pre-remux baseline. JSON null is not an omitted field.
FFprobe can omit the Matroska stream language for lowercase `und` and
retain other spellings such as `UND`.
Final validation accepts its absence only for audio bound to that exact language
by the authenticated selection. The engine reuses its authenticated temporary inode,
remux supervision and no-overwrite publication machinery. The distinct final
name is `basename.tracks.mkv`; the whole `basename.*` family remains reserved,
including subtitle downloads and conversions. A failed check retains the
unconfirmed source under the existing ownership rules.
After a completed multitrack A/V transfer, a pending-validation flag protects the
local media workspace before even the component probes start. On validation
or publication refusal/cancellation, raw components and the intermediate remain
available for inspection without acquiring automatic resume/publication trust;
authentication metadata still follows its separate cleanup contract. Successful
publication clears that flag without overriding any independent cleanup refusal.
An incomplete transfer never arms it. The intermediate's identity is recorded
before source validation can fail.
A separate active-transfer marker and its freshly reset worker exit status
cover a signal after successful worker reap but before that flag is armed;
an older planning status cannot authorize media retention.

Before publication, validation checks the frozen plan's provenance and the
remuxed file's exact tracks, metadata and dispositions. Each copied audio
or video stream must match a non-placeholder source codec name. Two missing or
placeholder values cannot establish identity. Default flags and
audio/subtitle forced flags must match the expected integer bits. In the
multitrack inventory, an optional attached-picture flag must be integer
zero when present. The single-packet subtitle probe records presence as an
integer bit. Boolean and floating-point JSON values cannot stand in for
these integers. Every probe used for validation, including a retained
component inventory and a pre-remux baseline, must map each stream index
to exactly one packet evidence object. Reject missing or additional entries.
An absent or `N/A` stream start means zero. A supplied start must be a
valid finite offset, including legitimate negative values. Every video/audio
stream must have a coherent own duration and actual packets reaching its
expected tail and agrees with its source component's clock; a long
subtitle/container duration cannot compensate for a truncated audio or video.
Every final subtitle is extracted as SRT and its complete normalized text,
cue count and start/end milliseconds are compared with the independent
reference after all postprocessing. Both sets of cue times must contain
integer milliseconds. Optional metadata and cue maps may be absent, but
explicit values must be objects. Final stream and container tags must have
text values and unique names irrespective of case. This also applies to
permitted metadata such as the encoder and the duration.
The bounded final metadata probe also requests chapter IDs. The remux
drops chapters, video titles and video language tags. Only the selected
default and forced dispositions may be active. Input tracks may carry
metadata that the remux removes. Compare and write the validated primary
language using ISO 639-2 terminology codes when an ISO 639-1 or
bibliographic equivalent exists. Other primary codes stay literal.
Parser loading errors and failure to set
the extraction child's file size limit stop validation before publication.
One FFmpeg pass extracts every selected
subtitle, with per-file and aggregate output limits and a size-dependent
60–1800-second deadline. Finding even the first packet of a sparse subtitle
track can require reading the entire container. Each such FFprobe call has
the same size-dependent deadline as extraction. A filtered audio tail
probe can also read the entire multiplexed container when audio lacks a
seek index. It uses this deadline on both the pre-remux baseline and the
final MKV. Stream metadata, initial packets, video tails and isolated
source components retain their 15-second limits. FFprobe output remains
bounded. The engine supervises the complete probe phase with a
2400-second deadline and a two-second shutdown grace period. Once probing ends,
the helper closes its selector and output pipe and attempts to collect its
direct child. If the first bounded wait fails, it can signal the still-owned
child again and wait once more. Together these waits may request up to six
seconds, so a persistent collection failure leaves time for the supervising
engine to act. Such a failure remains explicit, with any earlier probe error
preserved. The subtitle extraction workspace has no automatic deletion
on finalization. For an interrupted launch or an uncollected FFmpeg
status, keep its outputs in
the engine's private metadata directory until normal supervised retirement
is safe. A refused pre-exec resource limit and collected exits allow immediate
workspace cleanup. A/V comparisons use
the source/output time bases (at most one millisecond) and match B-frame DTS
by corresponding PTS. For tied PTS, keep the decode clocks in their original
order. A shifted packet can precede an exact match at the same timestamp.
Absent initial MKV DTS supplies no comparison. If a read ends more than
one tick earlier than its peer, the first packet beyond its last PTS and
the tick allowance must reach the five-second read boundary within two
ticks for start and end rounding. Check this in read order to allow
reordered frames after that boundary. These samples do not establish
continuity in the unobserved middle of a file.
For a video end beyond the usual tick, verify that the same unique last
packet has the same size and SHA-256, with known and matching decode clocks.
A millisecond output grid can round its PTS down by at most half a tick and
truncate its duration by less than one tick. Their sum must give the measured
end on each side. Both declared ends must still agree within one tick and
each must agree with its own measured end within one tick.
An omitted DTS or FFprobe's `N/A` represents an unavailable decode clock.
Reject any other malformed DTS. Each retained single-stream input must
report index zero before packet selection. Cleanup requires matching
directory and file identities encoded as integer arrays.
Each requested video or audio duration in seconds comes from the component
first, then from the selected download. An absent download field inherits
the plan value. An explicit null overrides it. Selection and replay reject
component or fallback durations outside the media clock range (absolute
value at most 9,000,000,000 seconds). An out-of-range request must never
become an unrequested duration. Recheck that duration against
both the retained source and the executed component before relying on the
separate expectations. The native replay must also preserve the root and
effective durations. Reanalyse old selections whose durations disagree.
For audio without a requested duration, both the packet probe and the
validator use the video duration as the requested length. They apply the
existing tolerance to the longer of the measured and requested durations.
Tail probes read to EOF from a position near the expected end. Their endpoint
must be an actual media endpoint, not the end of a relative-duration probe
window: seeking can land on an earlier keyframe differently in MP4/TS and MKV.
AAC can report a shortened terminal packet duration in MP4 and the nominal
frame duration in MKV, including a regenerated duration tag on a second remux.
Remuxers that preserve the partial duration satisfy the ordinary clock checks;
neither a changed endpoint nor a regenerated duration tag is required.
The partial-frame exception requires a unique maximum presentation timestamp
on both sides. Two nonempty packets at that maximum cannot identify one
terminal frame, even when their bytes match. A tie at an earlier timestamp
does not affect a later unique maximum. Ordinary clock checks still apply.
The nominal-duration representation is accepted only with matching sample rates, terminal packet bytes and
PTS/DTS, a proven original partial frame, and endpoint metadata consistent with
the original endpoint or the same frame's nominal endpoint. On the MKV
millisecond grid a partial frame lasting at most half a tick can also
produce a declared end that includes one frame of codec delay. Require
matching positive `initial_padding` sample counts from both probes and
a delay within one tick of the measured nominal duration. Never infer
the delay from the first PTS. The AAC timestamp tolerance is unchanged.
Altered timestamps, a missing terminal packet or inconsistent endpoint
metadata still fail. This does not assert that
every player trims MP4 padding identically when playing MKV.
This is packet-tail
qualification, not complete media decoding. No remote URL or extraction
authentication data is placed in FFmpeg arguments or final metadata.

## Progress protocol

`YTDLP_STORAGE|local-disk` is a constant, path-free diagnostic emitted when the
engine selects local media staging. It remains in the log; the monitor consumes
it without changing the visible message, phase or percentage. Storage details
are not appended to progress messages, which retain speed and ETA. The later
`MediaPublication` postprocessor event announces the final destination copy.

The GUI captures the engine's human diagnostics and machine records in one
private live log. `src/progress-monitor.sh` tails that log and maintains a monotonic
display model for yt-dlp native downloads, aria2 direct transfers, yt-dlp
post-processing, and FFmpeg remux progress.

The monitor treats Bash read status 1 on the regular log as the current
end of file. A distinct read error invalidates both the chunk and any
pending prefix. While polling, parsing resumes after the next delimiter.
During the final drain, the error ends parsing without accepting the
prefix as an unterminated event. A complete repeated event can restore
the display after resynchronization. Result verification remains independent.

The engine, GUI and monitor inspect the final receipt read status before
using an unterminated path or any previous line. Only status 1 ends a
regular-file read normally. A distinct failure vetoes remux, success and
100% progress even if every byte was returned. Bash cannot distinguish a
read failure reported as 1 from EOF. The separate byte count still detects
short reads and discarded NUL bytes.

In quiet mode, yt-dlp's postprocessor progress templates use stderr and are
intentionally replaced by the closed diagnostic filter. Machine-progress
invocations that already use `before_dl` printing also use yt-dlp's actual
`post_process` print boundary to emit the
constant `YTDLP_POSTPROCESS|started|MediaPostprocessing` on stdout before its
postprocessors run. This contains no media-derived fields, does not reopen
stderr, and lets the monitor enter its existing bounded postprocessing phase
while a real native remux is active. Without FFmpeg duration records, those
percentages are phase estimates, not measurements of encoded media duration;
only the authenticated result record can confirm completion.

Machine records include plan membership, stable format identifiers, byte or
fragment counters, post-processing state, FFmpeg duration/progress, and the
final result record. The monitor sanitizes untrusted fields, bounds arithmetic,
and confirms output through the private result file rather than treating a
progress percentage as proof of success. Once every component has a known size,
the monitor weights progress by bytes. While any size is missing, the video
profile uses 80/20 weights only for an `ARIA2_PLAN` count of two or a
two-stream `YTDLP_PLAN` whose combined ID joins the video and audio IDs
with a literal `+`. The weights follow slot order. `YTDLP_PLAN_V2` names
components without assigning roles, so it averages their percentages equally
until all sizes are known, even for one video and one audio track.
For an aria2 video transfer without a plan, the implicit
second item counts toward the average before its first identifier arrives.
The stable display prevents a later plan from moving the Zenity bar backward.
Each component contributes at most its own current total
to the byte sum, even when an estimate shrinks or a counter exceeds its size.
A native `finished` event without a total or estimate completes the component
against its last known size. A percentage alone cannot make up missing bytes.
Single streams and other plan shapes retain their generic progress model.

### Record schema and compatibility

Records are LF-terminated text in the private mixed diagnostic/progress log,
with literal `|` separators and no escaping. Counts below include the record
name. The engine/yt-dlp emit them only when machine progress is enabled;
FFmpeg also emits its native `out_time_us=...` records. Except for the explicit
`V2` name, these record names have no numeric version; their current schema is
the compatibility contract, not an implied version negotiation.

The engine emits a postprocessing error record only after detecting a
failure. That notification is best effort. A failed write must not replace
the primary status or interrupt recovery of a verified remux. Started and
finished records retain their normal write failure handling.

| Record | Fields in order after the name | Count / meaning |
| --- | --- | --- |
| `YTDLP_PLAN` | media ID, combined format ID, first format ID, second format ID | 5; media ID is currently ignored. The explicit two-stream video order is video then audio |
| `YTDLP_PLAN_V2` | component count, then every literal format ID | 1–16 components, exactly count + 2 fields; emitted from the frozen multitrack plan before transfer; unknown subtitle progress IDs do not consume media slots |
| `YTDLP_PROGRESS_V2` | media ID, format ID, status, downloaded bytes, total bytes, estimated total bytes, fragment index, fragment count, percent text, speed text, ETA text | 12; media ID ignored; `finished` completes the item. Prefer known total, then estimated total, then fragments/percent; fragment 0/N bootstrap is neutralized when N > 1 and status is not `finished` |
| `YTDLP_PROGRESS` | status, percent text, speed text, ETA text | 5; legacy single-item model, status ignored; current engine no longer emits it |
| `YTDLP_POSTPROCESS` | status, processor name | 3; status is diagnostic, not proof of success. `MetadataParser` is ignored because it can run before download; other processors select the postprocessing display |
| `YTDLP_STORAGE` | `local-disk` | 2; diagnostic only. The monitor ignores it without changing the display or separating repeated events |
| `YTDLP_PREPARE` | `subtitles` | 2; fixed preparation text before A/V transfer, without a percentage or phase jump |
| `FFMPEG_PROGRESS_DURATION` | expected source duration in microseconds | 2; starts remux display; invalid/zero duration leaves no quantitative denominator |
| `ARIA2_PLAN` | transfer count, integer 1–16 without leading zero | 2; reserves positions in transfer order, including already observed transfers; two video items mean video then audio |

Byte and fragment counters and microseconds are unsigned decimal strings with
1–16 digits, at most `9000000000000000`; invalid/missing/out-of-range values
become zero. Only the V2 estimated byte total also accepts a decimal point and
1–17 fractional digits. Drop sub-byte precision after checking the full value
against the same upper bound. Within a native progress record, a positive
exact total takes precedence over an estimate. For each component the
monitor keeps the latest positive size it accepts, whether exact or
estimated. A record without a usable size leaves that value unchanged.
Zero totals mean unknown size, not completed transfer. Percent text
permits surrounding whitespace, a trailing `%`, one to three integer digits,
and up to six fractional digits; the integer part is displayed, capped at 100,
invalid input becomes unknown (`-1`). Format identifiers use at most 128
characters, including Unicode letters/numbers and the safe punctuation
`_.:+-`; separators, whitespace and controls remain invalid. Native
progress uses exact membership for V2. The monitor disables inherited
`nocasematch` in its own process. Format IDs, record names and display
units are case-sensitive regardless of the launching shell's options.
Legacy plans may fall back to an incomplete slot. Without a plan,
distinct native identifiers acquire their own
positions. A late plan first binds previously observed literal IDs, then assigns
anonymous transfers to the remaining slots in arrival order. Matching counters
and GIDs stay with their slots. Unselected observations cannot add positions.
A named plan can refine a count of the same size. Once named, its order is
fixed, and a matching V2 declaration can require exact membership.
yt-dlp defaults absent IDs/status to `unknown`,
counters to `0`, optional plan IDs and display strings to empty.

Only recognized speed and ETA fields enter Zenity. The native speed grammar
accepts up to four digits, an optional one- or two-digit fraction and B/s or
KiB/s through YiB/s. Native ETA is MM:SS or HH:MM:SS, with minutes and
seconds below 60. ASCII presentation spaces are preserved (up to ten leading
for speed, eight for ETA, two trailing). The aria2 DL/SPD token accepts up
to ten digits, an optional one- or two-digit fraction and B, Ki, Mi, Gi or
their byte suffixes. Its ETA accepts ordered hours (up to six digits), minutes
and seconds (0–59), with at least one component. Zero is valid. Speed and ETA
are limited to 32 and 24 bytes respectively. Unknown, absent or malformed
fields are omitted independently. Raw progress lines remain in the private log.

The reader pads missing PLAN/V2/legacy/postprocess fields with empty strings;
surplus parsed fields make it ignore that record. ARIA2_PLAN and duration
require two parsed fields. Splitting uses Bash `read -a`, including its handling
of a trailing empty field; this is not a general escaped-delimiter format.
Unknown lines and malformed plan counts leave the last progress event intact.
A repeated completion across either kind of record cannot claim another slot.
Consecutive duplicates are ignored.
CR becomes a line boundary. Records exceeding 1 MiB are discarded with a
generic progress warning. During postprocessing, `out_time_us=N` advances
the measured progress only after a positive FFmpeg duration. The duration
remains in effect until the next duration record, even when a later processor
changes the message. Other FFmpeg keys are ignored. No progress record
authorizes publication, deletion or a success result.

Adding fields to an existing name can therefore break older readers. Use a new
record name for incompatible changes, preserve legacy consumption until an
explicit compatibility decision, and test producer/consumer fixtures together.

## Managed runtimes and persistent state

`src/runtime-manager.sh` manages yt-dlp and Deno under:

```text
${XDG_DATA_HOME:-$HOME/.local/share}/yt-dlp-aria2-downloader/runtime/
```

Each component has version directories and a `current` activation link.
Activation preserves installed binaries, including when a failed probe leads
to downloading an identical verified candidate: identical bytes retain their
existing inode. Repair may atomically replace a damaged copy whose bytes differ
from the verified candidate. At the final executable name, a verified install
may also replace a link or FIFO by rename or fill a confirmed absence. Inspect
that name without following links. Other non-regular entries and lookup errors
block repair. If local reuse fails and comparison would require reading
an unreadable regular file, stop before fetching assets. A valid execute-only
binary can still be reused. For a readable copy, compare the verified bytes
before restoring its executable mode.
An engine can retain an attested path across several activations
in one boot. Activation never removes an older version.

Under the update lock, `ensure` and `update` mark validated active versions
with a user extended attribute. The receipt binds the machine, boot, root,
component, version, current link and file identities. Live device and mount
checks are separate from persistent identity. Only a pair of unchanged links
and matching receipts from the same earlier boot permits collection. Each
descriptor must yield one decimal mount ID in a complete LF-terminated
fdinfo stream. An incomplete read or a duplicate ID cannot prove a match. Repair
or reactivation starts a new observation period. Refresh both receipts before
removal. Never probe an orphan or collect from a pending recovery.

This assumes cooperative writers on a single local host. Only ext2/3/4,
XFS, Btrfs and tmpfs are eligible. Without the required identities or extended
attributes, retain the versions. Preserve both activation targets and every
unmarked, changed or ambiguous entry. Recheck the lock owner, links, private
directories and single regular executable before unlinking by directory
descriptor. Remove only the resulting empty version directory. A permission
refusal during either removal leaves that entry in place. Continue checking
other candidates and report incomplete collection once. A failed check of
the shared lock or activation links still stops collection immediately.
Neither `require`, path queries nor rollback initiate collection.

Updates are serialized with a lock, candidates are downloaded into
private work areas, authenticated or checksum-verified according to the
component contract, and validated for exact version and required capabilities
before activation. Each checksum lookup requires a successful read and
exactly one matching SHA-256 entry for the literal asset name. Two entries
are ambiguous even when their digests agree. The selected line still goes
through `sha256sum --check` before installation or archive extraction.
Both checks discard the verifier's standard output. Its exit status decides
admission even if the diagnostic stream is closed or cannot accept a report.
When fresh recovery activates a verified runtime and temporary cleanup
then fails, the manager preserves the active link, reports the cleanup
failure and returns 1 without a preparation receipt. If a registered
temporary appears missing, only an explicit missing-entry result from
`lstat` confirms absence. A lookup error leaves the object untouched and
reports cleanup failure. Both paths release the descriptor and registration.
The recovery status
alone cannot establish whether the current runtime is invalid.
Personal curl and yt-dlp configuration and yt-dlp plugins
cannot alter these probes or downloads. A managed pair serves every profile.
The manager indexes option headings once and requires the complete set,
including fragment failure handling, multiple audio streams and the separate
subtitle stage. Both the manager and the standalone engine recognize only
the leftmost option column of the C-locale help. Optional short aliases
are accepted. Longer names and indented examples do not declare options.
Both readers count the bytes consumed, including the final LF supplied by
Bash, before accepting the option column. A short scan invalidates the list.
As with the runtime attestation, transfer options and transport reply,
a terminal Bash read status other than 1 invalidates even a complete
record count. Status 1 itself cannot distinguish all I/O failures from EOF.
The standalone engine still checks optional profiles only when enabled.
Probe output failures propagate unless the probe already failed. Version and
attestation writers stop at the first failed field. Readers must still check
the producer status and the complete record before using any field.
The final validation captures both
immutable paths and versions; engine attestations reuse that exact result
instead of probing the executables again or resolving the mutable activation
links a second time. Activation uses a journal so interrupted link changes can
be recovered; a validated previous version remains available for rollback.
Active and rollback candidates share installed-version admission. Before any
probe, require a direct regular executable under a real version directory
named for a stable or nightly yt-dlp release or a stable Deno triple. Then
require the reported version to equal that name. A structurally absent active link,
directory or executable still permits local recovery from a valid previous
runtime before bootstrap. The three-field activation journal remains compatible:
when the old target directory is gone, activation/recovery retain a real earlier
previous target or remove only its unusable pointer, never publish a dangling link.
A failed directory probe alone cannot discard a rollback target. Require a
confirmed missing or non-directory entry without following the last link.
An inspection error preserves the pointers and the journal for recovery.
If recovery retains the same target for both links, a verified rollback is
idempotent. Its message describes the active version even when no switch occurs.
Recovery splits the verified journal buffer in memory at each LF and each
record at its first `=` to preserve the complete target name.
Replay requires three case-sensitive LF-terminated records and nonempty
values. A NUL or a short read leaves both links and the journal untouched.
The historical `old=-` and `previous=-` still mean an absent link. Only a
literal dash in an existing link uses `old-literal=-` or `previous-literal=-`.
Each spelling occupies the same field and duplicates are invalid. An older
journal cannot distinguish a pre-existing literal dash from absence.
When no earlier target is usable, recovery removes only a symbolic link.
An ordinary file at `previous` blocks replay and leaves the journal intact.
Explicit rollback also refuses an ordinary file. It reports the type of the
entry before identifying the unusable link and returns 1.
When shell tests cannot find an activation link or the journal, recovery
requires an explicit `ENOENT` result from a successful `lstat` probe before
treating the name as absent. A lookup error stops recovery before cleanup.
Automatic rollback uses the same lookup for `previous` before deciding
whether a fresh installation is necessary. An inconclusive lookup stops
that recovery attempt before it requests a new version.
After restoring the links, recovery must remove the journal before it can
report success. Once the journal is absent, cleanup of leftover staging
entries is best effort. A directory matching a temporary name survives
cleanup and cannot block recovery of the other component.

The selected XDG data root is resolved once to a canonical physical path before
use. Preserve a final newline in a symlink target until the line-safe path
check rejects it. The optional registry uses the same resolution rule.
During chain validation, failure of either realpath check or the component
split stops required storage admission with status 73. A failed realpath check
on the optional registry leaves the managed runtime usable and emits the
registry warning once.
Every existing component of that resolved path must be searchable by the caller,
owned by root or the current user, and protected against replacement by other
users. Link reads and recovery require a searchable component directory before
interpreting an absent link or journal. Later operations
never follow the original XDG spelling again. Lock acquisition
revalidates that the opened descriptor and the named mode-`0600` lock are the
same inode before and after `flock`, and distinguishes ordinary contention from
an operational locking failure. If the check after acquisition fails, the
manager releases the lock and returns 73. The diagnostic reports a failed
check because a failed metadata read alone cannot establish replacement.
The manager disables inherited `noclobber`
and `allexport` so it can write its private temporary files and avoid
exporting large shell values. Probe buffers also drop inherited export
attributes on local declaration. Runtime probe output is bounded before
it is captured in the shell. The reader rejects NUL and incomplete data before
interpreting versions or options. An empty GnuPG reply is valid only if
the capture opened successfully and the read reached EOF. Invalid-version
diagnostics use the same truncation
limit as other probe failures. Environment timeout values are validated as whole
decimal strings against fixed bounds after local path resolution and before
platform probes, lock acquisition or transfer.
Mutating `ensure` and `update` operations repair an
invalid active runtime through a verified bootstrap when no valid rollback is
available, while `require` remains strictly offline. Automatic updates refuse
a same-channel version downgrade. If the pre-update validation requires
recovery, it revokes that component's update decision before rollback or
bootstrap. The other component keeps its independent decision.
An indeterminate comparison fails that component's update check and
preserves the verified active runtime. Explicit rollback and yt-dlp channel changes remain available. The versions command
reports the channel of the validated active version. A different configured
update channel takes effect when the corresponding build is activated.

Before automatic rollback, a failed readlink on the active or previous
link gets one fresh read if the name is still a link. Discard partial
output from the first attempt. If no read succeeds, internal status 3
stops that recovery with status 1 before another activation or bootstrap.
A missing active name or a failed executable probe can still trigger
ordinary recovery. Explicit rollback keeps its single read.

Before requesting assets, inspect the current link and reject a version
directory or an installed entry that already prevents installation.
Inspect previous before a switch. Repairing the active version in place
leaves both links untouched and can proceed with an unusable previous
entry. Activation must still replay any journal before comparing targets.
An inconclusive absence probe stops automatic recovery with a diagnostic.
Use the same file type inspection as the replacement decision. This check
cannot reserve a name. Keep the validation at installation and activation.

Both installed-version reuse helpers return 0 after successful activation,
1 when no local candidate passes admission and 2 when activation fails
after admission. Only 1 can permit a download. For each component the
manager remembers the exact version whose activation failed during
bootstrap, including activation after a fresh install. A later recovery
in that invocation can still select a valid previous version, check the
latest release and retry local activation. If that same version now fails
admission, bootstrap stops before requesting files. An offer of a different
version or a new invocation can still repair a missing or invalid runtime.
Automatic rollback propagates the distinction so a failed activation stops
recovery before a release lookup. An explicit rollback reports either failure
as status 1. An optional update can still succeed after revalidating the
active pair. A subsequent locked invocation replays any remaining journal.

The manager caches one validation per component. It records the device,
inode, mode, owner, link count, size and timestamps before the first probe.
It reuses the result only for the same path and identity. Probing another
candidate clears that entry, so returning to the original path can require
a new probe even if the file is unchanged. A changed file loses its update
permission and undergoes every probe again, with local recovery if they fail.

After activating a different previous version, an explicit `rollback` records
the version it left in `rejected` if its directory is still available.
On that channel, `update` skips offers numerically equal to or older than
the recorded version. A newer offer can proceed without clearing the link.
A different yt-dlp channel or a readable non-version name supplies no threshold.
An unreadable link or indeterminate comparison fails that component's update
check. Automatic recovery never writes the record. If the previous version
fails admission, recovery warns that it will try a fresh installation.
Advice to check the active versions before retrying applies to a failed
explicit rollback or a failed activation during recovery.

The activation journal covers `previous` and `current`. A failure can occur
after either link has changed. Publication of `rejected` follows activation,
outside the journal. If publication reports failure, rollback returns 1 with
the previous version active. The status alone cannot establish the contents
of `rejected`. A later rollback follows `previous`, which can change on update.

Runtime downloads stop after 30 seconds below 1 KiB/s. A slow transfer that
keeps progressing has up to `YTDLP_ARIA2_RUNTIME_MAX_TIME_SECONDS` per attempt
(10 to 1800, default 1800). curl restarts a retried transfer from the first byte.

The manager records an ownership sentinel for custom XDG data roots.
The home field omits one trailing slash to match the package cleanup
worker. The worker still requires an exact match for all four fields. The
secondary registry under HOME is resolved and checked independently, including
after directory creation, before writing a location marker. Package cleanup
uses that evidence to avoid deleting unrelated user data. Before admitting a
custom root, cleanup checks the byte count of the complete marker and sentinel
records, including line endings. A short read or a NUL hidden by Bash must
not turn a partial record into permission to erase a runtime.

Bootstrap work directories, temporary GnuPG homes, and staged executables are
registered with an open descriptor and inode identity. Under the runtime lock,
an occupied staging name, including a dangling link, is refused before
installation. The manager cannot claim pre-existing residue as a partial
install. This check assumes cooperating writers under the lock.
HUP, INT, and TERM are
deferred while each temporary is created and registered and until each
bounded probe has finished removing its capture. The manager invokes the
probe directly and receives text by variable name. Each pipeline stage
closes its inherited lock descriptor and replaces itself with the timed
supervisor or the byte limiter. The manager disables job control so its
supervisors stay in its process group. It also disables Bash `lastpipe` so
both stages have separate processes. A writer that leaves the supervised
session can still hold the pipe open after the producer exits. The reader
resets and unblocks SIGALRM, arms its own real-time timer and replaces
itself with `head`. Linux preserves this timer across exec. The reader gets
the probe timeout plus six seconds for the producer's five-second shutdown
grace and final output. The manager sends no signal to the detached writer.
Reader expiry determines the result only if the capture fits the byte limit,
contains no NUL and was read back in full and removed successfully. In that
case the manager rejects the incomplete output and preserves a nonzero
producer status, or returns 124 if the producer succeeded.
If the reader status matches the manager's
pending shutdown status, the manager omits the generic capture error before
returning the requested status. A different reader failure still produces
its diagnostic. GnuPG key import and signature verification
use this same bounded capture. Each must succeed with a complete text
capture before installation can proceed. A rejected capture can leave its
destination unchanged, so the manager clears the previous diagnostic before
verification. Ordinary timed commands use `run_timed` or
`run_timed_in_dir` to create the process that executes the helper.
The original manager retains the lock. For each probe file, bootstrap
directory, temporary GnuPG home and package marker, the allocator ignores
HUP, INT and TERM so a group cancellation cannot discard the new name
between creation and handoff. The manager still records shutdown requests.
The child arms a five-second alarm before replacing itself with mktemp.
Temporary registration and retirement use the same signal handling and
per-command timer for the identity checks with stat.
Neither interpreter startup nor uninterruptible I/O is bounded by the alarm.
Removal with rm ignores group cancellation without an alarm. The manager
waits for the foreground removal and can wait indefinitely if it stalls.
A failed removal can be partial. It is reported and never retried.
For private probe captures, the manager reports allocation and removal
failures by probe name and suppresses raw tool diagnostics containing
the temporary path.
An allocation failure can occur after creation. If no authenticated name
is available, the manager neither retries nor scans for a possible residue.
The optional package records are written before locking. The manager
defers shutdown separately for each file through publication or disposal.
It preserves a published ownership sentinel if the registry update fails
or is interrupted. These two renames are independent.
The registry points to one data root. A later successful publication
replaces that pointer. It does not retain a history of earlier custom
locations or authorize searching for them during package removal.
If cancellation was recorded during
capture allocation, it removes the capture and skips the probe. For an
active probe it defers exit through capture disposal and preserves the
first status recorded by its signal handlers. Bash waits for the foreground command
or capture pipeline to finish before handling a pending signal; the timed
helper does not finish while its private-session consumers are alive. EXIT
cleanup is guarded by the original manager's BASHPID, so a command substitution
or probe subshell cannot remove its bootstrap files or release its lock.
The capture removal command ignores group cancellation, including after
a failed size inspection. It closes the inherited update lock before exec.
The owning manager removes authenticated temporaries before releasing the lock.
When acting on a shutdown request it ignores further HUP, INT and TERM
before entering EXIT, including when replaying a deferred request.
On ordinary exit, the EXIT trap defers requests for the duration of the
cleanup call, including function entry. The first local command saves
the status and keeps the flag out of child environments. A signal can
still precede the trap assignment.
Once retirement starts, it defers HUP, INT and TERM through the removal
decision, descriptor close and deregistration. EXIT processes only remaining
slots, so a signal during a failed agent shutdown cannot trigger a second
attempt that discards the preserved home or hides the warning.
After a staged binary is renamed, the manager must confirm removal of the
staging name and close its descriptor before activating the version. Failure
leaves the verified copy on disk without switching the active link.
The yt-dlp bootstrap attempts both temporary removals. A prior failure keeps
its diagnostic. After installation, a cleanup error fails the bootstrap
without undoing the verified activation. A required recovery then fails
without a receipt. A routine update can still retain a revalidated pair.
Changed identities and a GnuPG home whose agent cannot be stopped are preserved
with a warning. SIGKILL cannot run this cleanup. There is no global residue scan,
and capture files created inside probe command substitutions remain outside this
bootstrap tracking mechanism.

### Runtime attestation and temporary-resource contract

`runtime-manager.sh prepare update` or `prepare require` emits exactly five
LF-terminated lines, in this order, only after complete validation:

```text
runtime-contract=1
yt-dlp-path=<absolute immutable version path>
yt-dlp-version=<validated version>
deno-path=<absolute immutable version path>
deno-version=<validated version>
```

The separator is the first `=`; values are nonempty, line-safe strings without
escaping. Paths identify versioned assets, never `current` or `previous`.
The engine captures stdout privately and first requires successful supervised
completion. The parser reads the regular capture directly, below 64 KiB. It
accounts for every byte of the five LF-terminated records, rejecting NUL,
CR, a missing final LF and extra lines. It matches literal keys in order and
binds both paths to the same absolute runtime root, the declared stable or
nightly yt-dlp version and the declared Deno triplet before publishing any
field. There is no unknown value or optional field.
Version compatibility is checked again without repeating the manager's
capability probes. Future incompatible changes require a new contract and coordinated reader support;
unknown fields are not silently ignored.

This attestation conveys a trusted adjacent component's validation result,
not a cryptographic signature or digest. yt-dlp acquisition authenticates a
signed checksum manifest; Deno checks the release checksum obtained over HTTPS,
not an equivalent signature. `require` performs no network update, but initial
storage/sentinel preparation can still write to disk. `update` can retain an
already validated pair after a bounded lock timeout or update failure.

The four `RUNTIME_TEMP_*` associative arrays are one logical resource table,
indexed by `work` (bootstrap directory), `gpg` (temporary GnuPG home), or
`staged` (executable before installation). Only complete authenticated
registration publishes path/identity/FD/kind together; its signal deferral
ends afterward. Cleanup revalidates, stops the GnuPG agent when applicable,
revalidates again, removes only an authenticated resource, then closes the FD
and removes all four entries. A preserved ambiguous residue is also
deregistered, never implicitly adopted by a later cleanup. After successful
executable publication the absent staging path merely causes descriptor
closure. EXIT belongs to the creating BASHPID and processes staged, gpg, work
before releasing the lock. Probe captures and sentinel temporaries are not
all covered by this table; it is not a registry of every runtime file.

The other persistent paths are:

| Data | Default location | Lifetime |
| --- | --- | --- |
| GUI preferences | `${XDG_CONFIG_HOME:-$HOME/.config}/yt-dlp-aria2-downloader/gui.conf` | Preserved across ordinary package removal; an unsafe XDG chain falls back to the validated HOME path |
| Retained sanitized logs | `${XDG_STATE_HOME:-$HOME/.local/state}/yt-dlp-aria2-downloader/download-*.log` | Self-identify their canonical final path, are pruned by age, and use the same safe-XDG fallback |
| Managed runtimes | `${XDG_DATA_HOME:-$HOME/.local/share}/yt-dlp-aria2-downloader/runtime/` | Preserved across upgrade/removal; eligible for proven-owned final RPM cleanup |
| GUI live session | Shared validated `private-root` / `yt-dlp-gui.*` | Local/private, removed after confirmed child shutdown; unconfirmed groups preserve active files |
| Transfer metadata | Validated local root / `.yt-dlp-aria2.*` | Plans, cookies, input, manifest, browser copies and internal paths; remove after confirmed shutdown, preserve changed identities |
| Direct-transfer media staging | Processing directory child `.yt-dlp-aria2.*` | Media and control files only; active directory descriptor/identity plus contents validated before cleanup |
| Network media workspace | Validated disk cache or `/var/tmp` root / `.media-work.*` | Local downloaded streams, fragments, native sidecars and remux; cleanup after shutdown, retain identified media on validation/publication failure |
| Network publication temporary | Selected destination / `.yt-dlp-publish.*.partial` | Copied media only; exclusive creation, no final name until copy/fsync, preserve ambiguous outcomes. After an uncertain rename or link, check the temporary name relative to the open directory without following links. Warn with the generic pattern unless absence is confirmed. Never retry publication or remove the entry on that basis. |

## Packaging architecture

The Fedora installer refuses a real or effective UID of zero (status 77)
before parsing arguments or opening the RPM. This also applies to development
installs. Only system operations go through sudo. The runtime manager,
yt-dlp, Deno and all version probes run as the invoking user. A different
HOME cannot substitute for a different process identity.

After the account check, the installer expects a package path optionally
preceded by `--allow-unsigned-dev`. The option alone or repeated in
place of the path gives usage status 2 before platform detection. Other
leading dashes in the path are preserved. After platform detection,
check sudo last among the required commands, before resolving the RPM
path. A missing sudo at this stage returns 127. Keep the check at the
point of use in case command availability changes. A path that cannot
be resolved returns 66. Require the resolved target to be a regular file
with a `.rpm` suffix before querying RPM. A directory with that suffix
is a path error (64). A link to a regular RPM file remains valid.

The standalone installer authenticates the staged signed application RPM
against its isolated keyring before configuring RPM Fusion. The persistent
application key import runs immediately before the signed DNF transaction,
after media dependencies. An installation failure reports possible persistent
changes according to the stages attempted. Warnings and cleanup preserve
the status selected by the failing stage. For example, a child returning
130 during staging can lead to status 70 for a failed copy or 65 for a
failed RPM query. This differs from an interrupt received by the installer
itself, which requests exit status 130.
Shared keys, repositories and packages have no exclusive installer ownership.
Only private staging belongs to the cleanup path. If the explicit release
of application staging fails after the package transaction, exit with 70
before the final checks. The exit handler retries the recorded path once,
reports it if the retry fails and preserves 70 even if the retry succeeds.
A signature state change always fails with 65 before the development
warning. An explicitly allowed
unsigned application still requires that warning to succeed. Lost output
stops installation with 74 and retains the normal staging cleanup.
The root staging name
check requires the allocator's eight ASCII letters or digits under any
caller locale. RPM Fusion cleanup reports
each failed removal and preserves the first transaction error. A cleanup
failure alone returns 70.

Before bootstrapping RPM Fusion and before choosing or confirming the media
transaction, query the optional package and the installed `rpm` package
together. Only a successful query with complete records and one `rpm`
record can establish absence. Recheck `ffmpeg-free` after the transaction.
Reject a query failure with 69 and an ambiguous reply with 65. This observes
the local database at each decision, without assuming that it remains unchanged.

The post-install queries for the application, ffmpeg and its vendor
preserve the failing RPM command's status and stderr. The installer names
the failed check. A query failure alone cannot establish that the package
is absent. A successful vendor query with an unexpected vendor still
fails validation with 65. The report names the vendor of the installed
FFmpeg package. The version comes from the command found in the calling
environment, which may be a different copy. Failure to find a required
command does not establish that its package is missing.

The managed runtime update runs after the package checks. On failure,
retain the manager's diagnostic, identify the failed stage and return
the original status without requesting either path.

After updating the managed runtimes, request the yt-dlp path and then
the Deno path before starting either version probe. If a request fails,
name the runtime and return the manager's status even if it printed a
path. Do not issue any remaining requests or run either probe.

Before announcing installation success, require a successful version
probe and a nonempty first line from the application, FFmpeg and aria2.
A failed or empty result from these final checks stops the report with
status 65. Reuse the two managed runtime versions already obtained.
The earlier yt-dlp and Deno probes name the runtime on failure and
preserve the command's status. A successful command with an empty first
line produces the same diagnostic with status 65.

The Fedora 45 RPM Fusion Free URL follows packaging revisions. Both the
installed query and the staged file must identify exactly one
`rpmfusion-free-release:0:45:noarch` (name, numeric epoch, version and
architecture). Any revision, including an older one, can match. The
downloaded file must first pass the pinned signature checks. This policy
does not apply to the application's exact package identity.

Fedora 45 x86_64 is the only officially supported platform. The graphical reference is Fedora 45 Workstation on Wayland. The managed runtime assets are `yt-dlp_linux` and `deno-x86_64-unknown-linux-gnu.zip`. The release contains a x86_64 RPM and portable Fedora source ZIP. Application jobs use the pinned Fedora amd64 image manifest, verify Fedora 45 in `/etc/os-release`, check `uname -m` and the RPM architecture, and record the host kernel. CodeQL and GitHub API verification use hosted infrastructure.

`packaging/install-tree.sh` assembles the shared payload from the physical
parent of its packaging directory. A relative invocation must ignore
`CDPATH` and preserve trailing newlines in the source directory name.
Stage into a fresh tree with both public command names unoccupied. The
final status message can fail after all payload files and links have been
placed. Treat a nonzero result as a failed stage even in that case.
The staging destination still rejects CR and LF. A diagnostic write failure
preserves the original refusal status. The format-specific builders wrap
that tree:

- `packaging/rpm/build-rpm.sh` archives committed sources, builds the x86_64 RPM
  through the spec, and validates the produced payload. The RPM check phase
  requires the staged command to exit successfully before comparing its
  version output with the requested package version.
- the CLI, GUI and runtime manager use `rpm --eval` to check the architecture
  at runtime. The package therefore requires `rpm` even though the version
  check exits before platform initialization.
- the RPM keeps `package-user-cleanup.sh` for two allowlisted lifecycle tasks:
  its install/upgrade scriptlet retires only exact historical project desktop
  entries that used the generic icon and would mask the system entry. The
  recognized schemas cover the three direct-Exec comment layouts and the later
  stable-link layout; a direct target must be a canonical quoted absolute path
  beneath HOME ending in `download-video-gui.sh`. Path and ownership record
  comparisons are case-sensitive even for a direct single-home invocation
  with inherited shell options. The final erase scriptlet
  removes proven package-managed per-user data; migration preserves the
  portable launcher link and any current, modified, symbolic-link, or
  non-regular desktop candidate observed during validation. Each match requires
  successful Exec serialization, complete reference generation and an exact
  byte comparison, including the final newline. Only a clean mismatch permits
  comparison with another historical schema. Automatic launcher
  migration skips accounts whose login shell ends in `/nologin`, `/false`,
  `/sync`, `/shutdown`, or `/halt`, without imposing UID or HOME-location
  restrictions on other accounts. This filter does not apply to final-erase
  enumeration or explicitly requested single-home operations. Discard a
  partial record on detected read failure and stop only that source. For
  status 1 with data, accept only an unterminated local record with exact
  byte coverage of the open regular file. NSS input always ends in LF.
  An empty read at status 1 is indistinguishable from EOF. Require
  all six separators and a successful field split even for an empty shell.
  Keep earlier complete records and the independent source. A failed or
  timed-out `getent` command contributes no records, even if it produced
  output. Warn once about that source when local records are available.
  Otherwise, the empty-list warning covers both sources. In both
  automatic passes the dispatcher uses Python to distinguish an absent
  home from an inspection error. Declare Python for both `%post` and
  `%preun` as well as for normal runtime use. The dispatcher silently
  skips missing homes and directories
  owned by another UID before launching a worker. It warns on owner lookup
  failure or a path inspection error. An empty local and NSS account list
  also raises a warning. A worker stops at a missing HOME. Otherwise it must
  establish ownership under its effective UID before entering either action.
  Explicit single-home requests keep their diagnostics. After successful
  argument and caller checks, a zero status from `--numeric-home` means
  the dispatcher handled the request. A warning can still indicate a
  skipped home or a failed worker. Both cleanup and migration reject
  the placeholder homes `/nonexistent` and `/var/empty` even with a
  trailing slash. After validating HOME, single-home workers drop one final
  slash before building child paths, as in account enumeration. Repeated
  separators remain invalid. Cleanup rejects ASCII controls, UTF-8 C1 controls and the
  UTF-8 line and paragraph separators even alongside other non-UTF-8 bytes.
  The caller's locale does not affect the decision. Usage text, warnings and
  removal notices are best effort. A broken output pipe must preserve the
  helper's status and let independent cleanup continue. If an unverified
  marker names the default data directory through another path, report
  that the default selection already covers it. The identity comparison
  changes only the diagnostic and never selects a directory for removal.

The RPM jobs test install/remove/reinstall and an upgrade from the
previous immutable release. Each workflow selects its own predecessor, then
its read-only job runs `scripts/release/verify-previous-packages.sh` to bind the RPM
and checksum manifest to that release, source commit and signing workflow.
The receiving upgrade job checks the transferred digest and RPM signature.
Package assembly intentionally installs current
user documentation but not contributor-only policy, tests, skills, or this
architecture document. The source ZIP contains the tracked source tree.

## CI and release trust zones

| Workflow | Responsibility |
| --- | --- |
| `codeql.yml` | CodeQL for GitHub Actions, Python and Rust on main pushes, pull requests targeting main and manual dispatch |
| `shell.yml` | Fedora 45 checkout identity, x86_64 root and non-root FULL, pinned actionlint, Ruff and ty |
| `packages.yml` | Git-free source archive, RPM construction, lifecycle, authentication, and previous-release upgrade |
| `real-tools.yml` | Pinned real-tool behavior and shared-destination qualification on both the latest pin and manually requested current-stable yt-dlp |
| `qualification.yml` | Fedora RPM Fusion FFmpeg/FFprobe media compatibility with the pinned wheel |
| `stress.yml` | Twenty signal timing tuples and ten runtime transaction cycles; existing required check aggregates all five PR workflows |
| `promotion.yml` | Main-only authenticated verification of the complete PR source qualification, without suite execution |
| `shfmt-update.yml` | Prepare an untrusted formatter-pin candidate, verify it separately, and publish only allowlisted data |
| `release.yml` | Require the qualified tree and authorized tag, verify final ZIP identity, build/sign/test final native packages, attest and verify immutable public assets |
| `release-docs.yml` | After a successful immutable release, prepare and independently verify a bounded published-version patch, then publish a branch for a maintainer-reviewed documentation PR |

PR validation is attached to the entire Git tree. The five source workflows
record the GitHub event SHA in an isolated source-identity job name and verify
the checkout against it. The read-only `scripts/ci-validation.py` verifier uses
GitHub run/job metadata, exact workflow IDs/paths, latest attempts, complete
successful job inventories and immutable Git commit trees. It binds the tested
virtual merge's parents to the final PR HEAD and squash parent. The equal tree
includes every workflow, pin, parameter and test, so source/profile drift cannot
reuse an old success. No candidate artifact or dependency cache establishes
qualification. Historical content proof has no arbitrary calendar expiry; changed identity,
new failure or missing evidence invalidates reuse. Current external inputs and
explicit requalification/recovery are described in `TESTING.md`.

The Fedora non-root shell job checks every canonical Python source with hash-pinned
Ruff in a disposable environment. A separate step checks the Python modules
listed in `test-static.sh --python-types` with the pinned Fedora ty package.
The source-proof verifier requires both steps. The application and ordinary
offline test suites require neither tool.

The Fedora non-root shell job can collect passive validation diagnostics through
`scripts/ci-validation-diagnostics.py`. Its optional private rendezvous identifies
only the current runner's log directory. The reader retains bounded, allowlisted
progress from GUI-state and packaging logs, including bytes available after the
runner unlinks an already opened log. Aggregate resource samples distinguish
observed scheduling pressure from task occupancy; they do not establish the
cause of an earlier timeout. This source-only diagnostic does not supervise or
signal workers, replace their status, or extend the validation deadline.

Each source workflow first checks its own immutable checkout identity, version
coherence and Bash syntax. The full shell contract and the complementary
qualifications then run independently: none holds a runner merely to poll for
shell completion. This favors the successful PR path; a late functional failure
can occur after complementary work has already started. The existing required
stress check still waits for all four complementary workflows and its own local
shards/runtime. The four Fedora job names include the target release. Moving
them to Fedora 45 requires a coordinated update of the protected branch checks
after the replacement jobs have succeeded on a published revision.
On main pushes, `codeql.yml` analyzes the code and `promotion.yml` verifies source proof. Release
independently repeats this inexpensive identity check before building and after
final package testing. Every release checkout directly uses `${{ github.sha }}`;
tag validation requires its target to equal that immutable event commit before
checkout. The final proof job independently checks this equality, and signer
and publisher reject a changed tag object. Job outputs carry proof data without
controlling checkout identity. A direct unqualified commit, stale merge base,
missing proof or new failure cannot obtain
release authority from a green status name. Source diagnostic dispatches and
scheduled tool checks do not substitute for PR qualification.

Separate permanent checks qualify native media compatibility and shared-destination
GUI/CLI behavior with one upstream wheel. Both record its pinned SHA-256.
The shared check also requires the hash-verified impersonation prerequisites.

Post-release verification reads successful manual or historical scheduled
runs of real-tools and the shfmt updater on main. Each must satisfy the
same creation-date window. The verifier binds the real-tools event,
repository, workflow, branch, source and run attempt, then rereads the
run after checking its jobs. Manual runs require both the pinned and
current-stable jobs to complete all prerequisites, media tests, shared
checks and evidence uploads. Historical scheduled runs must have skipped
the pinned job. Neither workflow has a timer.

The final source ZIP is read as data and checked against exact Git blob contents,
paths and extraction modes. Native release builds remain separate because their
final containers/signatures and current installation/upgrade inputs differ from
PR candidates. Cross-run package artifacts are not promoted; their short build
time does not justify another provenance/retention trust boundary. The release
workflow no longer reruns full source suites. A parallel `release-runtime` job
retains routing, aria2 behavior, FFmpeg progress and HLS duration on one pinned
wheel and freshly resolved Fedora dependencies. It gates final verification
and publication independently of package builds.

The media jobs use DNF in the admitted Fedora image. The shared CI helper
uses the same RPM Fusion identity fields and isolated signature check as the
installer before enabling the repository. Media provisioning is bounded
independently of each functional scenario.

Within a release run, builds, signing, package tests, publication and public
download verification pass immutable Actions artifact IDs through job outputs.
Each download requests one exact ID and rejects a digest mismatch; a replacement
artifact with the same name cannot substitute for the object already tested.

Third-party Actions are pinned by full commit SHA and checkout credentials stay
disabled. Jobs receive only the permissions they need. The Fedora non-root validation
job verifies the pinned actionlint archive before running the shared explicit
workflow check; ordinary local fast/full validation does not provision this
additional tool. Fedora supplies the Python and Bash interpreters to both root and non-root validation jobs.
The pinned shared-destination check requires the verified Deno executable and
four hash-pinned `pin-curl-cffi` dependencies before exercising the shared
destination. The CI wheel and the application's authenticated standalone binary
have distinct identities and qualification evidence.

The manual current-stable job first reads the current stable version from a bounded HTTPS PyPI
metadata response, refusing redirects, prereleases and withdrawn releases. It
then installs that exact version's `pin-curl-cffi` extra through isolated pip
against HTTPS PyPI. Unavailable dependencies or an incompatible interpreter
must fail rather than let pip backtrack to an older yt-dlp. The selected source,
observation time and package version accompany the resolved dependency versions. It
uses a separately pinned, digest/version-verified Deno baseline and evaluates
that runtime against the selected wheel's `deno` compatibility requirement.
Missing, unsupported or incompatible metadata fails qualification rather than
reusing an older wheel's requirements. The selected executable version is bound
to the shared run, and its tool/dependency versions accompany the same selective
pre-rescue evidence. This on-demand resolution does not replace the approved PR
wheel hashes or claim their reproducibility.

Runtime hardening is split into independent validation, rollback-admission,
recovery, cache-identity and transaction fixtures. Full qualification schedules
all five through the existing worker pool; stress executes each once under its
bounded wrapper. The transaction fixture keeps updates, double rollbacks,
journal recovery and lock contention in their original stateful order, including
the ten stress cycles. The default standalone entry still runs the complete
original sequence, and coverage checks require every phase exactly once.

Fedora 45 download and RPM lifecycle/upgrade jobs use anonymous Docker volumes
for `/tmp` and `/var/tmp`, with `TMPDIR=/var/tmp`. Installed-payload checks also
read private plans and enter the engine workspace paths, so their temporary
fixtures must use the volume's actual local filesystem instead of an unqualified
container overlay. This covers both RPM matrix scenarios in package and release
CI; build-only and isolated signing jobs retain their existing storage setup. The
isolated shfmt verifier likewise gets an anonymous `/var/tmp` disk volume while
retaining its `/tmp` tmpfs, read-only checkout, disabled network and dropped
capabilities. Its cleanup removes the disposable volume with the container.
No test storage volume grants access to a host home or changes publication
permissions.

The release workflow separates untrusted validation/build work from privileged
publication. The RPM signing job receives signing secrets but does not execute
candidate repository code. The publisher consumes reviewed artifacts and
revalidates their inventory and digests before attestation and publication.
Fresh-download verification independently compares public immutable assets with
the tested artifacts. Before any package or source archive is built, release
validation requires coherent source and published-release documentation
contracts. The candidate source version and development paragraphs must match
the tag, while published-asset references continue to identify the latest
immutable release until post-publication alignment. This prevents the README
files embedded in the immutable source ZIP and RPM from advertising assets that
do not yet exist.

The post-release documentation workflow is a separate `workflow_run` trust
zone. Its read-only preparation and verification jobs bind the triggering
successful `release.yml` run, semantic tag, exact source commit, and immutable
public release before producing a data-only patch when one is still needed.
The updater advances published references only after that immutable release is
available; it is idempotent when they already match. Only the final job receives
`contents: write`; it does not execute repository code or check out any
repository ref. It resolves the protected `main` identity through the GitHub
API, requires the release SHA to be its ancestor and uses main or a target
branch descending from it as the immutable source base. If the published
references need updating, the read-only jobs independently reproduce the
three-file README/static transformation while retaining the source version.
The publisher validates these exact bytes, base modes, manifests and reference
catalogue using fixed isolated code, then uses Git database objects to create
or fast-forward a versioned automation branch. No-op updates do not publish;
divergent branches and detected reference races are refused. A maintainer then
opens the reviewed pull request; the workflow never writes directly to `main`
or receives pull-request permission.

Creating a tag, signing an RPM, publishing a release, or changing repository
secrets/environments is outside ordinary code-change authority.

## Validation architecture

`tests/lib/project-files.sh` is the canonical source inventory. `test-static.sh`
checks headers, Python 3.15 grammar/module identity, repository-skill file metadata,
version coherence, workflow pins and permissions, packaging contracts, and
exact agreement between tracked/non-ignored source paths and the file table in
`REPOSITORY_FILES.md`.

`tests/run-all.sh` schedules static validation and isolated integration suites.
Independent Python proof/automation replays are explicit timed tasks in the
same bounded static scheduler as formatting, source assertions and ShellCheck;
they are not nested serial work inside one long static task. Standalone
`test-static.sh` still runs the complete static contract, while its explicit
`--source-only` mode is a partial building block used by the scheduler. Every
Python family runs exactly once in either canonical profile before integration
starts; no persistent success cache substitutes for a test result.
The static entrypoint owns options, versions, traps and family order. A single
fixed sourced library, `tests/static/application-contracts.sh`, holds its
engine/GUI/progress source assertions and consumes the existing caller-provided
root and assertion helpers. Loading the library has no test or shell-state
side effects; only the entrypoint invokes it. Both canonical shell inventories
and the Git-free source archive include it, while native application payloads
exclude it. Other families and the harness's independent introspection remain
in the entrypoint; there is no module discovery or second test framework.
The `fast` profile is a development loop; the default `full` profile is the
complete hermetic local contract. Its separate `doctor` mode diagnoses command,
filesystem, loopback, formatter-bootstrap, network, and repository capabilities
without running tests or provisioning tools. Real tools, privileged package
lifecycle, real Zenity, release evidence, native media compatibility, and
stress runs are separate qualifications documented in `TESTING.md`.

Real Zenity qualification has two complete routes: the existing operator-led
protocol and `tests/zenity-autonomous-qualification.py`. The autonomous route
uses real tools and loopback media, private HOME/XDG roots, and the dedicated
Xwayland/service-free D-Bus adapter in `tests/zenity-x11-events.py`. It binds
mapped dialogs, delivered progress and button events to output contents,
statuses, argument privacy and process/window quiescence before fixture
rescue. The deliberately opened real folder viewer remains independent of GUI
cleanup and is owned by the isolated fixture; this route currently supports
Nautilus on Fedora 45 Workstation Wayland sessions. Captures of owned
windows retain dimensions and SHA-256 identity under the isolated Cairo
renderer. Nautilus's D-Bus location property binds its mapped window to the
selected directory. Dialog arguments, real
responses and outputs establish the semantic assertions; the harness does not
use OCR or assess layout. Initial request selection may be scripted; human
gestures and visual aesthetics are outside this route's claims. Missing
capabilities or evidence and deadline failures refuse
qualification. All nine scenarios, including ten completion/cancel races,
must pass on the same candidate tree. Five real Cancel actions precede final
result confirmation during late remux; five follow verified confirmation while a
bounded adapter input barrier holds the monitor's 100% line before Zenity
auto-closes. The attributed engine's actual atomic result record establishes
confirmation; a retained native partial with a media filename remains
unconfirmed and is preserved under the existing cancellation contract.
The optional multi-instance event
subset cannot replace this complete proof. The headless validator regressions
in `tests/zenity-autonomous-integration.py` run in the ordinary local contract
without launching graphical qualification or changing publication authority.

The real-tool and autonomous qualification consumers retain failures through
their final observations, rescue and evidence export. A later clean sample or
successful fixture rescue cannot repair a prior failure. Their final PASS and
process status depend on complete terminal records, including live identities
and argument-privacy findings. Autonomous summaries remain provisional and
non-passing until export succeeds. Headless terminal regressions run the actual
Python entry points with inert dependency models; they qualify this verdict
composition, not real media, desktop behavior or continuous procfs coverage.

### Native qualification observer

Each fixture opens a private pipe session to the Rust executable built from
`tests/process-observer-rs`. The harness sends its marker over stdin. The
Python client serializes requests and returns the existing topology and
privacy records. The executable owns the sampling state and kernel
descriptors. Production process supervision and fixture rescue remain
separate owners of their respective signal and wait operations. See the
[Rust policy](RUST_STYLE.md) for descriptor ownership and ABI review.

The fixture enrolls its own unreaped child at launch. A detached worker can
announce its PID at a private barrier. The native helper authenticates its
marker and generation there. It pins accepted groups across reparenting and
can follow current kernel child links. CI terminal inventories cover these
authenticated consumers. An unobserved historical fork is outside that scope.
Outside a cgroup, a missing child inventory can be skipped only after a new
readiness check confirms exit on the bound parent's pidfd. If that check
fails, the sample retains the inventory errno and the parent's identity. The
private Python exception also records the repoll errno when available.
The HLS retry barrier, owner wait statuses, lock contention, private command
plans, decoded output and cancellation tests supply independent functional evidence.

For desktop qualification the launcher creates a separate delegated leaf for
each trial. Only the harness receives admission descriptors. The GUI joins its
trial before exec and closes its descriptor. Descendants inherit membership
through exec, reparenting and setsid. All exposed cgroup mounts are read-only.
Xwayland, the bus and the harness stay outside. Nautilus must survive GUI exit
and then be closed and reaped by its fixture. Each observer finalizes its own
result and terminal evidence before rescue or the next launch. Global validation
reads those records. A nonempty leaf or incomplete required observation fails.

The group pidfd measures group exit. Before opening a live leader's marker
or arguments after stat, the observer checks that same handle again. A
confirmed exit grants no marker attribution. A failed marker read or open
remains an error even if the group subsequently exits.
A live sibling behind a zombie leader
can still hold files. Owner waits provide the collected status. The Rust
observer reads argument vectors at checkpoints and exports only URL findings.
Command-construction tests exercise private arguments and inputs directly.
Sampling gives no continuous privacy guarantee. Native refusals retain their
first operation and errno; later emptiness cannot repair a missing verdict.

Contributor control is layered around that runner. Repository skills route a
task to the relevant policy; issue and pull-request templates make scope,
invariants, validation evidence, and external authority explicit; conservative
Codex execution rules route unattended repository inspection through the
tracked fixed-action Git helper, which runs under the ordinary sandbox or
baseline policy without an explicit `allow` rule. They keep every direct Git
command, global-option form, GitHub CLI command, and common environment wrapper
interactive outside the sandbox, and forbid common force-push-to-`main` forms.
These controls improve task
execution but do not grant release, merge, or repository-administration
authority. These project controls depend on starting Codex in the trusted
repository; a file's existence or passing structure test does not prove it was
loaded into the active session. `TESTING.md` owns setup and task routing.

The version policy in `AGENTS.md` groups changes until explicit release
preparation. Ordinary commits, pushes, PR updates and automation retain the
coherent source number, including a previously published one. The helper
`scripts/check-push-version.py` checks linked source/published metadata offline;
its authorized-push mode additionally validates the remote snapshot. The tracked
`.githooks/pre-push`, enabled per checkout, checks the actual pushed regular Git
blobs as inert data, rejecting incoherence and reference races without demanding
an increment. Replacement refs cannot substitute different checked objects.

The read-only `source-context` API binds automation to main, target and tag
identities without preparing a bump. `next-version` is an explicit release
planning recommendation from numeric tags and an already prepared main version,
not a mandatory version derived from working branches. The offline
`scripts/release/prepare-source-version.py` retains an unpublished target or prepares an
explicitly selected new one across seven carriers, preserving modes and
rolling back controlled errors. Repeating the same target is a no-op.

Development RPM artifact names carry the source SHA and run ID;
Actions records bind their producing attempt and digest. Their numeric package
version and CLI output remain compatible and need no installed Git metadata. Only the
separate release chain can publish official signed/attested immutable objects.
A shared development version never authorizes changing a published tag or its
assets. `tests/push-version-integration.py` exercises same-version pushes,
incoherence, ref races and preparation in real temporary Git repositories;
CI integration also replays tag mismatch and changed-publication rejection.

The mock entry point separates command-fixture creation and common harness
helpers from four scenario domains (`engine`, `gui`, `signals`, `runtime`) in
six sourced libraries. Declarations retain existing caller-global values and
attributes. Only explicit calls initialize fixtures or run scenarios;
loading a library does not change caller options, traps or process topology.
The original entry point retains its subreaper bootstrap, private root ownership
and ordered group dispatch. Independent runner controls preserve each scenario
boundary, aggregate ordering and failure propagation, including Git-free use.

The mock root retains a directory descriptor and device/inode until cleanup.
Recursive removal stays anchored to that descriptor, after owner/mode and
visible-root revalidation and a successful process-quiescence observation.
Failure preserves remaining data. Relative-XDG probes live inside this private
root, never at fixed names in the checkout. Final removal of an empty root is
not an atomic defense against a hostile same-UID replacement.
Mock leak checks combine an exact inherited token with observed ancestry and
retained PID/start identities. Unreadable attributed processes veto a clean
verdict; rescue uses revalidated pidfds and does not change that verdict. The
shared observer is a test-only component, independent of production supervision.

Tests use private temporary homes, mock binaries, fixtures, and bounded process
supervision. The parallel runner binds cancellation to a child-published Linux
process start time and a private inherited token. If a fatal signal arrives
before publication, one `/proc` snapshot must instead bind the still-direct
launcher to the runner through its state, parent PID, and start time. The Python
session supervisor retains that identity until signal-resistant same-group
descendants have exited or the runner reaches authenticated KILL escalation;
ordinary command return also requires descendant cleanup before releasing its
slot. The supervisor becomes a Linux child subreaper before forking, sends TERM
to its anchored group and escalates only to still-owned unreaped child PIDs.
It preserves the command's failure status and rejects a nominal success when
quiescence cannot be proved. Uncertain slots and logs remain tracked; after an
authenticated collective KILL, a zombie-only group is quiescent. Without that
proof, the test runner requires ESRCH before forgetting an unauthenticated
group's identity. This runner-specific rule is distinct from the production
engine/GUI's two-inventory zombie-only proof described above.
The static, integration and repetition schedulers consume a receipt and free
a slot only after its PID registration disappears. A retained slot stops the
schedule. Known child failures retain manifest priority, followed by the
wait failure or status 70 on nominal success. EXIT retries
shutdown and preserves the logs if the group remains unconfirmed.
The canonical and repetition executables enable Bash monitor mode so trapped
INT does not depend on Bash's foreground-child reaping handler. The sourced
library does not alter its caller's options. A monitor-mode child initially
leads a provisional process group: with managed signals blocked, the Python
supervisor joins its parent's group, then creates its own session without
changing PID. Group signaling additionally requires the authenticated process
to belong to that dedicated session (SID equals PGID), not merely to the
provisional group. A failed session transition exits 70 before starting the
command; pending managed signals retain their original cancellation semantics.
Cancellation uses the registered child's direct identity during this handoff;
it does not wait for session readiness before delivering the first signal.
Discovery of token-bearing orphaned group members is a fallback after direct
authority is lost, so unrelated procfs traversal cannot delay the known child.
Terminal Ctrl-C can instead interrupt a foreground utility. The scheduler
handles the poll’s status 130 explicitly when the shell leaves its INT trap
undispatched. Callers collecting child statuses suppress implicit errexit.
The EXIT path also preserves INT when Bash exits directly with status 130.
Both runners guard cleanup against repeated fatal signals. Other failed polls
propagate their status without inventing a completed child slot. A provisional direct-child
identity is registered before foreground handoff polling or file removal, so
EXIT can also stop a worker whose normal identity handshake is incomplete.
The real-tool assembled-output fixture similarly lets the standalone engine
stop its own worker sessions on timeout or interruption; it preserves fixture
state when bounded cooperative shutdown remains unconfirmed. Its isolated
Python driver keeps qualification assertions active despite PYTHONOPTIMIZE.
The HLS cancellation oracle synchronizes with a pending retry response rather
than an HTTP request history. Its test-only subreaper retains attributed
PID/start identities and pidfds, including adopted detached children, until
post-cancellation quiescence is established. Fixture recovery remains distinct
from the verdict and from application wait-status collection. A separate
HUP diagnostic helper instruments a private test runner for each of the Bash
and Python cases. It checks group delivery and a wait for the session leader
that parents the marked command. Events and relative process snapshots are
bounded. The runner retains its original deadlines and supervision decisions.
Tests are part of the architecture: changing a trust, cleanup, progress,
process, packaging, or compatibility boundary requires updating or adding the
matching regression proof.

## Compatibility and independent validation

Persistent data can outlive the producer that created it. Absence from the
current happy path is not proof that a compatibility consumer is dead.

| Compatibility | Original purpose / current production | Current consumer and retention decision |
| --- | --- | --- |
| Legacy audio profile values | Older selectable MP3/M4A/Opus profiles; current settings writer emits `audio` instead | GUI maps `audio-mp3`, `audio-m4a`, `audio-opus` to `audio`; retain migration of existing settings |
| Older `download-*.log` names | Retained diagnostics predating the current naming/footer contract; old files persist | GUI pruning requires complete metadata reads for both directory and file before checking ownership, mode and identity. Cleanup eligibility does not make an old log eligible for the current safe-view interface |
| Historical desktop schemas | Direct FR/EN/bilingual launchers and an older stable-link desktop using the generic icon; not emitted by current installer | RPM install/upgrade migration recognizes exact old schemas; retain so user entries do not mask the system launcher. Modified/custom entries remain preserved |
| Historical launcher temporaries | Eight-alphanumeric tokens and 24-hex stages or legacy backups | Cleanup recognizes both narrow namespaces and excludes backups marked `recovery.` |
| Partial launcher installations | Failed/interrupted transactions, including current ones | Optional branches remain `None`; rollback must never reinterpret them as the current directory. Preserve backups when restoration fails |
| Older runtime versions | Engines can retain attested paths after several activations | Keep older versions during the same boot. Collection requires the cross-boot evidence described under managed runtimes |
| `YTDLP_PROGRESS` | Old single-item progress records; current engine emits V2, fixtures still exercise legacy records | Monitor retains the legacy consumer. Removal requires an explicit interface-compatibility decision, not merely a producer grep |
| Forked `setsid` topology | Worker wrapper with a distinct direct-child session leader; normal current GUI launch is no-fork | GUI retains the authenticated direct-child leader fallback. It does not accept an arbitrary old numeric PGID |
| Unmarked aria2 staging | Older layouts or incomplete acquisition; no completed current session intentionally omits its marker | Old residue is reported/preserved, never adopted as deletion authority. There is no supported unmarked-cleanup mode |
| Packaging cleanup CLI | RPM migration/erase and re-execution as the target user | `--user-home*` has indirect callers; `--numeric-home` remains an exposed interface even without an in-tree caller. Retain unless explicitly deprecated |

The removed launcher validator parameter for an already-removed directory is
not an installation format: no transaction activated that mode. The separate
`launcher_removed` local in uninstall remains active and reports whether known
launcher leaves were actually removed; it does not mean the anchored parent
directory disappeared.

The following repeated checks intentionally retain independent implementations:

| Boundary | Shared contract / intentional difference |
| --- | --- |
| Engine / GUI YouTube classification | Remove the port, normalize host case and one terminal dot; recognize `youtube.com`, `youtu.be`, `youtube-nocookie.com` and their subdomains, not suffix lookalikes. GUI selects the experience; engine remains authoritative and revalidates profile eligibility |
| Engine / GUI private directory chains | Require one complete owner and mode record per component. Root/current-user ownership; group/other writable ancestors require sticky protection; canonical physical paths. Shared policy does not require a sourced shell library |
| Engine / GUI / runtime process handling | Numeric PID/PGID/SID, process name or UID alone is not signaling authority. GUI delegates force to its authenticated engine; pidfd STOP plus stable all-thread inventories keep parents frozen while their authenticated same-session children stop. Different-session pinned children veto parent retirement, and session leaders require complete quiescence before KILL; missing support or uncertain observations fail closed. The GUI can freeze authenticated targets if it cannot identify the engine or if it supervises a generic worker. Timed helpers pin a private SID, repeat deadline KILL and require two unchanged complete quiescent inventories before reaping. Admission probes required APIs, pidfd operations, WNOWAIT and procfs on a private child and refuses with 69 before media work when unavailable. Zombie leaders with live threads remain consumers. The original runtime manager owns lock release and temporary cleanup |
| GUI / monitor result checks | Both require a contained canonical regular file from the last nonempty result line; monitor gates display, GUI gates the user-visible outcome/cancellation race, engine owns media validation |
| yt-dlp / Deno installation | Shared staging/activation primitives already exist; keep component-specific authentication, version and capability policies independent |
| Launcher install / uninstall | Publication order is link, icon, desktop; removal order is desktop, link, icon. Attempt flags precede mutations and reverse rollback preserves unrestored backups; a generic transaction loop must not hide these asymmetries |
| RPM / release / privileged publishers | Each trust boundary independently validates identities, signatures, digests and immutable source. A privileged publisher must not execute candidate code to validate that candidate |

Share documented contracts and boundary cases before considering code sharing.
Do not trade these independent refusals for a generic DRY abstraction.

## Change boundaries

When introducing a component or changing a connection between components:

1. update this document if the stable flow or boundary changes;
2. update `REPOSITORY_FILES.md` for every tracked path or changed consumer;
3. update source inventories and native packaging payloads when applicable;
4. update both READMEs only for user-visible behavior;
5. add or revise a regression test for the changed contract;
6. run the local and specialized validation required by `TESTING.md`.

Avoid duplicating a responsibility across GUI and engine, RPM building and installation,
or policy documents. Keep one authoritative implementation and make consumers
route through it.
