# yt-dlp aria2 downloader

[![Shell validation](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/actions/workflows/shell.yml/badge.svg)](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/actions/workflows/shell.yml)

[Version française](README.fr.md)

Download a video or its audio track on **Fedora 45 Workstation x86_64**, through a small Zenity
interface or the terminal. Paste a URL, choose your tracks and destination,
then follow the download and processing progress.

- **Video:** best available video and audio, combined into MKV.
- **Audio:** best available audio track, preserving its source format when possible.
- **Languages:** independent audio and subtitle choices on compatible sites.
- **Everyday use:** remembered preferences, cancellation and concurrent independent downloads.

The current development version is **2.4.8**.
The latest published package release is **2.4.8**.

## Contents

[Screenshots](#screenshots) · [Installation](#recommended-installation) ·
[Quick start](#quick-start) · [Audio and subtitles](#audio-and-subtitles) ·
[Terminal](#command-line-usage) · [Troubleshooting](#essential-troubleshooting) ·
[More documentation](#more-documentation)

## Screenshots

Real Zenity dialogs with demonstration data. The interface labels are in
English; window appearance varies with the desktop theme. The progress shown
is a demonstration, not a download benchmark.

| Paste a URL | Follow progress |
| --- | --- |
| ![URL entry dialog ready for a video address](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-url.png) | ![Download progress dialog with a Cancel button](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-progress.png) |

| Select audio tracks | Select subtitles |
| --- | --- |
| ![Audio tracks checklist with selectable languages and a Continue button](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-audio.png) | ![Subtitles checklist including No subtitles](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-subtitles.png) |

| Choose a destination folder | Inspect an error log |
| --- | --- |
| ![Destination folder chooser showing demonstration folders](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-folder.png) | ![Log viewer opened through View log, showing a simulated disk-space error](https://raw.githubusercontent.com/OscarFrog/yt-dlp-aria2-downloader-gui/main/docs/images/readme-error-log.png) |

The error log illustrates a simulated out-of-space diagnostic.

## Recommended installation

Use the [latest GitHub release](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/releases/latest).
The filenames below match the currently published v2.4.8 release.
Fedora 45 x86_64 is the only officially supported platform. Only an RPM marked `.fc45.x86_64` is suitable for this system. When the published RPM below targets an earlier Fedora, use this checkout on Fedora 45 until the Fedora 45 RPM is published.

| Platform | Application download |
| --- | --- |
| Fedora 45 | [RPM](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/releases/download/v2.4.8/yt-dlp-aria2-downloader-gui-2.4.8-1.fc45.x86_64.rpm) |
| Portable sources | [ZIP](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/releases/download/v2.4.8/yt-dlp-aria2-downloader-gui-2.4.8.zip) |

### Fedora 45

For a published Fedora 45 RPM, download the RPM, `install-fedora.sh`, `SHA256SUMS` and `RPM-GPG-KEY-OscarFrog` from the same immutable release into a fresh directory.

```bash
sha256sum --ignore-missing --check SHA256SUMS
packages=(./*-1.fc45.x86_64.rpm)
(( ${#packages[@]} == 1 )) && [[ -f ${packages[0]} ]] && bash ./install-fedora.sh "${packages[0]}"
```

If the last command does nothing, check that exactly one file matches
`*-1.fc45.x86_64.rpm` in the current directory. The installer accepts a
link to a regular file ending in `.rpm`. It rejects a directory with
that suffix before inspecting the package (exit 64).

Run the installer from your own account, without prefixing it with `sudo`.
It calls `sudo` for system operations. It refuses to start as root (exit 77),
including for development RPMs. This keeps runtime installation and version
checks under the account that will use the application.

The installer needs `awk`, provided by Fedora’s `gawk` package. After
checking the platform, it checks for the required commands, including
`awk` and `sudo`, before opening your RPM. If a command in this list is
missing, it names the first one it cannot find and exits with status 127.
If `grep`, `uname` or `rpm` is missing during the earlier platform check,
the installer cannot confirm the platform and exits with status 69.

Use the bootstrap rather than installing the RPM directly on a fresh Fedora
system. It verifies the signatures, enables RPM Fusion Free when needed,
replaces `ffmpeg-free` with the full `ffmpeg`, installs dependencies and prepares
the verified per-user yt-dlp and Deno runtimes.

The installer verifies the application RPM in isolation before enabling RPM
Fusion. If `ffmpeg-free` is installed, DNF first swaps it for `ffmpeg`.
Otherwise DNF requests `ffmpeg` and six other dependencies together.
The installer imports the application signing key only after that transaction
succeeds. Installing the application RPM then resolves any remaining
dependencies.

If installation stops, review the warnings and DNF history. Shared keys,
repositories and package changes are not automatically undone.
Keep the output stream open until the installer
exits. If a reader closes the pipe early, the installer can stop before
printing its final warnings.
If cleanup fails, a staging directory may remain in `/tmp`. Status 70 can
also occur after package installation. Check the diagnostic and DNF
history before retrying.

The RPM Fusion Free release package may change revision within Fedora 45.
The installer checks its name, epoch, Fedora version and architecture. A
downloaded package must also verify against the pinned signing certificate.
If the local RPM database cannot establish whether RPM Fusion Free or
`ffmpeg-free` is installed, the installer stops and reports the failed check.

If RPM cannot confirm that the application and `ffmpeg` are installed or
cannot query the `ffmpeg` vendor, the installer identifies the failed
check and keeps RPM's exit status. The report shows the vendor of the
installed FFmpeg package and the version of the `ffmpeg` command it ran.
If you have more than one copy, check which one your `PATH` selects.

If the installer cannot find a required command, check your `PATH`. If
it cannot run the runtime manager, check that the reported file exists
and is executable.

The installer prepares yt-dlp and Deno after checking the installed
packages. If that update fails, it reports the stage, keeps the runtime
manager's exit status and stops before looking up either program.

If a path lookup or version check fails for yt-dlp or Deno, the installer
names the affected runtime and keeps the failed command's exit status.
If a version command succeeds but its first line is empty, the installer
exits with status 65.

Before reporting success, the installer checks that the application,
FFmpeg and aria2 each return a version. If a check fails or the first
line is empty, the installer names the affected program and exits with 65.

With the RPM, the launcher and icon are installed automatically in the desktop application menu.
**Do not run `install-gui.sh` after installing a package.**
When replacing a ZIP/Git installation, first remove its old launcher from that
source directory with `./install-gui.sh uninstall`.

### Portable ZIP or Git checkout

<details>
<summary>Install from the release ZIP</summary>

Install the [system requirements](#requirements) first. Download:

```text
yt-dlp-aria2-downloader-gui-2.4.8.zip
SHA256SUMS
```

```bash
sha256sum --ignore-missing --check SHA256SUMS
unzip yt-dlp-aria2-downloader-gui-2.4.8.zip
cd yt-dlp-aria2-downloader-gui-2.4.8
chmod +x download-video.sh download-video-gui.sh runtime-manager.sh install-gui.sh
chmod +x test-static.sh tests/*.sh
./install-gui.sh install
```

</details>

<details>
<summary>Install from Git</summary>

Install the [system requirements](#requirements) first, then run:

```bash
git clone https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui.git
cd yt-dlp-aria2-downloader-gui
chmod +x download-video.sh download-video-gui.sh runtime-manager.sh install-gui.sh
chmod +x test-static.sh tests/*.sh
./install-gui.sh install
```

</details>

For ZIP/Git, keep the source directory: the launcher points to it. Run
`./install-gui.sh install` again after moving it.

If `install-gui.sh` reports helper status 129, 130, 137 or 143 during
installation or removal, check the launcher files before retrying. The
command returns 1 even if the files have already changed.

### Requirements

Fedora 45 x86_64 for the managed runtimes, with:

- Bash **5.3 or newer**, Python **3.15 or newer**, aria2 **1.37.0 or newer**;
- FFmpeg and `ffprobe`, Zenity, CA certificates, curl, GnuPG and unzip;
- The `rpm` command for the architecture check, GNU coreutils/grep,
  diffutils (`cmp`), findutils and util-linux (`setsid`, `flock`);
- usable Linux pidfds, WNOWAIT and readable procfs process/thread information.

The GUI needs the `locale` utility and an installed UTF-8 locale to display
Unicode text and filenames. If the session uses another encoding, the GUI
adjusts only Zenity’s character encoding and keeps the session’s message
language. If no UTF-8 locale is available, it reports an error before opening
a dialog.

Private files stay on local storage. `/tmp` and `/var/tmp` must both be on ext4,
XFS, Btrfs, ZFS or tmpfs. The media workspace used for other destinations, such
as network shares, needs ext4, XFS, Btrfs or ZFS. Other local filesystems,
including F2FS, are refused for these private files.

Firefox with a logged-in YouTube session is needed only for the explicit
YouTube HLS/Firefox profile. The package installers handle system dependencies;
ZIP/Git users install them through their distribution.

<details>
<summary>Additional release verification with GitHub CLI</summary>

Replace `ARTIFACT` with the downloaded file's name:

```bash
gh attestation verify ./ARTIFACT -R OscarFrog/yt-dlp-aria2-downloader-gui
gh release verify v2.4.8 -R OscarFrog/yt-dlp-aria2-downloader-gui
gh release verify-asset v2.4.8 ./ARTIFACT -R OscarFrog/yt-dlp-aria2-downloader-gui
```

Checksums check file integrity; these commands also check provenance and the
immutable release identity. See [release security](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/ARCHITECTURE.md#ci-and-release-trust-zones).

</details>

## Quick start

Open **yt-dlp aria2 downloader** from the application menu, or run the packaged command:

```bash
yt-dlp-aria2-downloader-gui
```

From a ZIP or Git directory instead:

```bash
./download-video-gui.sh
```

1. Paste one video URL. Playlists are disabled.
2. Choose **Complete video (MKV)** or **Audio track (native format)**.
   For YouTube URLs, the video choice is **YouTube video - Firefox cookies (HLS/MKV)**.
3. Choose a destination folder, then audio/subtitle tracks when offered.
4. The progress dialog shows speed and time remaining when the downloader
   reports a recognized value for each. **Cancel** requests a stop. If the file
   has already been saved and the result is confirmed, the GUI can still show
   completion. In that case, any reported publication error takes precedence.
   After success, use
   **Open folder**, **New download** or **Close**. Opening the folder requires
   `xdg-open` from `xdg-utils` and a configured file manager. If the folder
   does not open, the downloaded file stays in the selected directory.

### Authenticated YouTube HLS video

This video-only profile reads your local Firefox session and uses
`youtube:player_client=web_safari` to request HLS, then remuxes to MKV without
re-encoding. It does not store cookies in `gui.conf`. Availability depends on
your session and YouTube; this fallback is not a guarantee of access or a
replacement for PO Token provider plugins. The CLI still accepts ordinary
`--mode video` for YouTube.

HLS identified as live in its metadata is refused in every profile, including
YouTube HLS/Firefox, because yt-dlp can otherwise pass private URLs and headers
to an FFmpeg downloader's
process arguments. Insufficient or contradictory HLS live-state metadata are
also refused. Metadata discovery may already have contacted the site; the
refusal occurs before media transfer and does not publish a successful result.
Use an on-demand recording whose metadata can be validated.
On-demand HLS is transferred while FFmpeg is unavailable to yt-dlp, then merged
or converted from the local files. A stream that only FFmpeg can open is refused
with `YTDLP_FFMPEG_REFUSED`. Clips, partial media and RTMP are refused with
`TRANSPORT_UNSAFE`, because an external program would receive the private URL.
If a required HLS or DASH fragment remains unavailable after retries, the
download fails instead of publishing an incomplete result.

## Audio and subtitles

On compatible sites, **Complete video (MKV)** analyses available tracks.
After an update, analyse the programme again if an older selection is
refused. The downloader checks that all references to the same manifest
agree on the request headers before fetching it.
Two checklists follow: **Audio tracks**, then **Subtitles**.
Each window has only **Cancel** and **Continue**; continuing from subtitles starts the download.

- Audio starts with a reliably identified original version. If the original
  version is unknown, it falls back to French, then the site's default or another
  ordinary track, with an explanation. You can select several tracks.
  Regional language codes keep their region. If a saved choice is refused after equivalent language codes such as `fra-ca` or `nl` and `nld` are recognised, analyse the programme again. An accepted saved plan keeps its confirmed tracks. A new analysis may update the subtitle proposal even when the audio track ID stays the same.
- Subtitles follow the selected default audio: none for French audio; otherwise
  full French subtitles when uniquely available for a reliably identified language.
  You can change this choice.
  Subtitle choices keep their script and region when supplied, even if only
  the extractor key identifies them (for example `zh-Hans`, `pt-BR` or
  `fr-CA-forced`). If an older selection is refused, analyse the programme
  again and reselect the desired tracks.
- **No subtitles**, or leaving all subtitle rows unchecked, produces no subtitle
  tracks. Choose that option or specific tracks. Checking both is a conflict:
  correct the selection before downloading.
- **Full** translates dialogue; **Forced** covers selected passages and does not
  replace a full translation. Tracks remain switchable in your media player.

Lists contain distinct admissible tracks after filtering and deduplication.
If two addresses for the same track differ only by a URL fragment, the
track appears once. Selections saved before this change need a new analysis.
The downloader excludes identified subtitles for deaf or hard-of-hearing
viewers and comfort audio. Audio description is also excluded. The same
rules apply to automatic choices, manual selection, all tracks and audio-only
downloads. Other tracks in the same language remain eligible. If no eligible
audio remains, the download stops. Tracks without identifying information cannot always be
distinguished. Availability depends on the programme, territory and rights.

The MKV contains exactly the chosen tracks, without re-encoding video or audio.
When assembling the selected tracks, the downloader compares packet timestamps with the source.
Conflicting decode times that prevent a reliable match stop publication of the MKV.
Duplicate language tags or a reported language that conflicts with the selection also stop publication.
For audio selected as **Undetermined language**, the MKV may omit the language tag. The track title and default disposition are still verified.
If a selected subtitle needs private HTTP headers, choose another subtitle or **No subtitles**. The native downloader cannot guarantee that a redirect stays within the permitted origin. Resume a selection saved under the previous catalogue policy by analysing the programme again and confirming your tracks.

Subtitles use UTF-8 SRT with text, line breaks and timing preserved.
Extra blank lines between subtitle blocks do not change which cues are kept.
If FFmpeg drops repeated cues with identical timing during the subtitle check, the downloader stops
before transferring audio or video. Choose another subtitle track or **No subtitles**.
Source positioning is not retained; appearance depends on your player.
Unsupported formatting/timing or missing tracks causes an explicit error.

## Command-line usage

The examples below run from a ZIP/Git directory. For an RPM installation,
replace `./download-video.sh` with `yt-dlp-aria2-downloader`.
Replace the example address with your URL and keep it quoted.
Choose a destination without line breaks. The GUI and command line check
both the path you supply and the target of any symbolic link.
When using `--result-file`, the same rule applies to the file name and
its resolved parent directory.

Complete video:

```bash
./download-video.sh \
  --mode video \
  --output-dir "${HOME}/Videos" \
  'https://example.com/video'
```

Native audio:

```bash
./download-video.sh \
  --mode audio \
  --output-dir "${HOME}/Music" \
  'https://example.com/video'
```

For compatible video sources, add `--tracks-auto` for automatic choices,
`--all-tracks` for all admissible tracks, or `--no-subtitles` to omit subtitles.
The last option also works with either of the first two. The exclusions above apply.

YouTube HLS with Firefox cookies:

```bash
./download-video.sh \
  --mode video \
  --youtube-hls-firefox \
  --output-dir "${HOME}/Videos" \
  'https://www.youtube.com/watch?v=VIDEO_ID'
```

Help and version:

```bash
./download-video.sh --help
./download-video.sh --version
```

For packaged help:

```bash
yt-dlp-aria2-downloader --help
```

A positional URL can appear in process arguments. Use the GUI or `--url-file FILE`
with a private, user-owned file when that matters. URLs containing
`user:password@host` are rejected. Use lowercase `http://` or `https://`
and encode spaces as `%20`. The GUI trims surrounding spaces. Raw control
characters are rejected even at the edges. Personal yt-dlp configuration
and plugins are disabled.

## Files, cancellation and privacy

- **Completed media are intended for everyone to read.** After validation,
  the engine requests read access for all users, even under a restrictive
  umask (typically 0600 to 0644). It grants no additional write or execute
  access and leaves existing files, partial transfers, logs and local recovery
  copies alone. Use a private destination directory for personal media.
  Readers need to be able to traverse the parent directories. On Samba,
  the server, mount options and access control lists can still restrict
  access. If the file mode cannot be confirmed, the engine warns and keeps
  the download.

- Independent downloads may share a destination. Overlapping requests are
  refused while reserved; existing results are not silently renamed or adopted.
  Local processing has a late-collision window with unrelated external writers;
  it is not an atomic no-overwrite guarantee. Network/private-workspace publication
  refuses late collisions. [Details](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/ARCHITECTURE.md#shared-destination-reservations).
- Native interrupted downloads can resume only when the site and saved ownership
  checks permit it. Cancelled wrapper-managed aria2 transfers and isolated network
  sessions discard partial state after confirmed shutdown; the next run starts afresh.
- Network shares may need a private **local disk workspace**, with space for streams
  and merged/remuxed media as well as destination space. Unsupported storage is refused.
  If the final transfer succeeds but the engine cannot identify the file, check
  the workspace reported in the log. Its contents are unvalidated and will
  not be published automatically.
  If copying fails or its outcome is uncertain, inspect the reported retained source
  and destination before retrying. Do not remove uncertain temporary files or locks.
  If a share creates the final hard link but fails to remove the temporary link,
  the download reports failure and keeps the local source even if the final name is visible.
- Verified per-user runtimes update by default. A failed update check keeps the last
  verified runtime. [Runtime controls and recovery](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/ARCHITECTURE.md#managed-runtimes-and-persistent-state).

Default locations (XDG overrides are supported):

| Data | Location |
| --- | --- |
| Preferences | `~/.config/yt-dlp-aria2-downloader/gui.conf` |
| yt-dlp / Deno | `~/.local/share/yt-dlp-aria2-downloader/runtime/` |
| Problem-run logs | `~/.local/state/yt-dlp-aria2-downloader/download-*.log` |

Successful-run logs are normally removed. Retained logs are private, URL-redacted,
limited to 8 MiB and removed after 15 days when a new GUI session is prepared.
During metadata discovery and downloads, yt-dlp stderr is replaced by controlled
diagnostics: unsupported URL, selected HTTP errors, unavailable format, or a
generic privacy notice. These categories report what yt-dlp says; they do not
authenticate a server response. Free-form external text is withheld, and excessive
diagnostics are limited. The failure phase, exit status and **View log** remain
available; structured results and progress are unchanged.
Titles and local paths can still be personal: review logs before sharing them.
Never share cookies, headers or private transfer plans. Do not recursively delete
old temporary directories just because their names look familiar.

## Essential troubleshooting

Use **View log** when an error dialog offers it; otherwise follow its message.
Include the application version and diagnostic identifier when reporting a problem.

| Problem | First check |
| --- | --- |
| Missing dependency | System requirements and the reported tool version; on Fedora use the bootstrap with full RPM Fusion FFmpeg. |
| YouTube HLS unavailable | Firefox login, the selected profile and current availability for that session. |
| `HLS_LIVE_UNSAFE` | Live or uncertain HLS is refused before media transfer. Use a validated on-demand recording; changing cookies does not bypass this protection. |
| `TRANSPORT_UNSAFE` / `YTDLP_FFMPEG_REFUSED` | An external program would need the private URL. Choose the complete video, another format or another source. |
| `ENOSPC` / `EDQUOT` | Free space and quota on both the local workspace and destination. |
| Access or mount error | Permissions, mount availability and credentials; keep private workspace permissions private. |
| Existing file or reserved media | Preserve the file; wait for the other download to stop. Never delete locks to bypass a refusal. |
| `probe-timeout` | FFprobe may have timed out or exited early. Check the reported media location and available storage before retrying. |
| Validation or uncertain copy | Read the specific diagnostic. A remux source path is its last known location. Check what remains there before retrying. |

For storage recovery, cancellation limits and diagnostic interpretation, see
[engine details](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/ARCHITECTURE.md#engine-pipeline)
and [network qualification limits](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/TESTING.md#network-destination-regression-and-opt-in-cifs-qualification).

<details>
<summary>Runtime recovery and update controls</summary>

Set `YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE=0` to require already verified runtimes
during downloads, without network access for their installation or update.
Media downloads remain available. The default yt-dlp channel is stable;
`YTDLP_ARIA2_YTDLP_CHANNEL=nightly` explicitly opts into nightly builds.

A slow runtime download can take up to 30 minutes per file, but stops after
30 seconds without real progress. Set `YTDLP_ARIA2_RUNTIME_MAX_TIME_SECONDS`
between 10 and 1800 to allow less time.

From a ZIP/Git directory, explicitly download and prepare missing runtimes with:

```bash
./runtime-manager.sh ensure
```

After a system restart, `ensure` or `update` can reclaim older yt-dlp and
Deno versions on supported local storage. Both active links must be unchanged
since a previous boot. The manager keeps the current and previous versions,
unmarked installations and files whose identity or contents no longer match.
There is no fixed disk usage limit.

If a verified previous version is available, roll back the affected component:

```bash
./runtime-manager.sh rollback yt-dlp
./runtime-manager.sh rollback deno
```

Updates keep the version you chose until a release newer than the one you left
is available. Run the same command again to return to the version you left.

</details>

## Uninstall

Fedora:

```bash
sudo dnf remove yt-dlp-aria2-downloader-gui
```

Final RPM removal attempts cleanup of verified managed runtimes and known legacy
user files. Upgrades preserve them. Automatic cleanup covers only accounts
listed by the system. If the account lookup fails or times out, cleanup
warns and continues with available local records. It quietly skips missing
home directories and homes owned by another account. Cleanup failures still
produce warnings. If a custom data path and the default data path name the
same directory, cleanup of the default directory still applies.
Portable launcher links are preserved by package cleanup.

For a launcher installed from a portable ZIP or Git checkout, run from its source directory:

```bash
./install-gui.sh uninstall
```

The portable installer needs read and search permissions on every parent
directory. If it reports `EACCES`, check access to the named path.
The installer identifies the directory it could not inspect or the link it
could not publish. For the desktop entry and icon, it distinguishes a failure
while preparing the file from a failure while publishing it.
`ENOSPC` indicates that the filesystem ran out of space. If the installer
cannot confirm a path during a second check, inspect the reported cause
before retrying.

If a regular file or directory occupies the launcher's `launch` link location,
installation and removal stop before changing the launcher directory mode
or clearing stale files. Check the conflicting item before retrying.

If a signal stops `desktop-file-validate`, the installer reports the signal
and leaves the previous launcher in place. Retry once the validator can finish.

The installer needs an absolute data path. Check `XDG_DATA_HOME` if set
and nonempty. Otherwise, check `HOME`, which supplies the default path.

Save a copy of any custom `yt-dlp-aria2-downloader.desktop` entry under
`$XDG_DATA_HOME/applications` (by default `~/.local/share/applications`).
The portable installer replaces that entry and removes it on uninstall.
If part of the launcher is already missing, uninstall removes only the
components it could back up. A backup error stops removal.

After an interruption or a rollback warning, check the installed files.
The change or its reversal may already have completed. Look for hidden
`.*.recovery.*.backup` files beside the desktop entry, icon or launcher link.
Later installer runs preserve these copies for manual recovery.
A backup cleanup warning means an extra name may remain even when the
original file is in place. Check the installed file before restoring a copy.

## More documentation

- [Architecture and safety boundaries](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/ARCHITECTURE.md)
- [Tests and qualification](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/TESTING.md)
- [Version coherence and release preparation](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/TESTING.md#version-coherence-and-release-preparation)
- [Codex setup and task routing](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/TESTING.md#codex-session-setup-and-task-routing)
- [Change history](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/CHANGELOG.md)

<details>
<summary>Maintainers: manual release recovery</summary>

Ordinary commits and PR merges need no version bump. Release preparation and
publication are separate, explicitly authorized operations. Only after the signed
tag exists and the [release preflight](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/TESTING.md#release-maintainer-preflight)
has passed, manual recovery uses the exact tag:

```bash
gh workflow run release.yml \
  --ref v2.4.8 \
  -f tag=v2.4.8 \
  -R OscarFrog/yt-dlp-aria2-downloader-gui
```

A published tag and its assets must never be reused for different contents.

</details>

## Community

- Questions and usage help: [GitHub Discussions](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/discussions).
- Report a [bug](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/issues/new?template=bug-report.yml) or suggest a [feature](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/issues/new?template=feature-request.yml).
- Contribute code or documentation: [contribution guide](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/CONTRIBUTING.md).
- Suspected vulnerability: [report privately](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/security/advisories/new) using the [security policy](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/SECURITY.md).

Use this software only for content you are authorized to download. Website
restrictions and upstream availability can change. Distributed under the
[MIT License](https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui/blob/main/LICENSE).
