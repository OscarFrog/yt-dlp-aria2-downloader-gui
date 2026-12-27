%{!?project_version:%global project_version 0}
# The native package contains only scripts and data, with no ELF debug sources.
%global debug_package %{nil}
Name:           yt-dlp-aria2-downloader-gui
Version:        %{project_version}
Release:        1%{?dist}
Summary:        Zenity interface and Bash engine for yt-dlp and aria2
License:        MIT
URL:            https://github.com/OscarFrog/yt-dlp-aria2-downloader-gui
Source0:        %{name}-%{version}.tar.gz
ExclusiveArch:  x86_64
Requires:       system-release(45)
BuildRequires:  bash
BuildRequires:  coreutils
BuildRequires:  desktop-file-utils
Requires:       bash >= 5.3
Requires:       coreutils
Requires:       diffutils
Requires:       findutils
Requires:       grep
Requires:       rpm
Requires:       sed
Requires:       util-linux
Requires:       aria2 >= 1.37.0
Requires:       python3 >= 3.15
Requires:       ffmpeg
Requires:       curl
Requires:       gnupg2
Requires:       unzip
Requires:       zenity
Requires:       hicolor-icon-theme
Requires(post): bash
Requires(post): coreutils
Requires(post): diffutils
Requires(post): python3
Requires(post): util-linux
Requires(preun): bash
Requires(preun): coreutils
Requires(preun): python3
Requires(preun): util-linux
Suggests:       firefox

%description
A Zenity graphical interface and Bash engine that downloads one complete MKV
video or the best native audio track using yt-dlp, aria2c, FFmpeg, and Zenity.

%prep
%autosetup
%build
%install
bash packaging/install-tree.sh "%{buildroot}" "%{version}" "%{_libexecdir}/yt-dlp-aria2-downloader"
install -D -m 0644 LICENSE "%{buildroot}%{_licensedir}/%{name}/LICENSE"
%check
desktop-file-validate --no-hints "%{buildroot}%{_datadir}/applications/yt-dlp-aria2-downloader.desktop"
packaged_version=$("%{buildroot}%{_bindir}/yt-dlp-aria2-downloader" --version) || exit $?
test "$packaged_version" = "yt-dlp-aria2-downloader version %{version}"

%post
helper="%{_libexecdir}/yt-dlp-aria2-downloader/package-user-cleanup.sh"
if [ -x "${helper}" ]; then
    "${helper}" --all-users-migrate-launcher || :
fi
:

%preun
if [ "$1" -eq 0 ]; then
    helper="%{_libexecdir}/yt-dlp-aria2-downloader/package-user-cleanup.sh"
    if [ -x "${helper}" ]; then
        "${helper}" --all-users || :
    fi
fi
:

%files
%{_bindir}/yt-dlp-aria2-downloader
%{_bindir}/yt-dlp-aria2-downloader-gui
%dir %{_libexecdir}/yt-dlp-aria2-downloader
%{_libexecdir}/yt-dlp-aria2-downloader/download-video.sh
%{_libexecdir}/yt-dlp-aria2-downloader/download-video-gui.sh
%{_libexecdir}/yt-dlp-aria2-downloader/progress-monitor.sh
%{_libexecdir}/yt-dlp-aria2-downloader/private-aria2-plan.py
%{_libexecdir}/yt-dlp-aria2-downloader/private-art-tracks.py
%{_libexecdir}/yt-dlp-aria2-downloader/private-art-media.py
%{_libexecdir}/yt-dlp-aria2-downloader/private-art-subtitle.py
%{_libexecdir}/yt-dlp-aria2-downloader/private-process-signals.sh
%{_libexecdir}/yt-dlp-aria2-downloader/private-process-supervisor.py
%{_libexecdir}/yt-dlp-aria2-downloader/runtime-manager.sh
%{_libexecdir}/yt-dlp-aria2-downloader/package-user-cleanup.sh
%dir %{_libexecdir}/yt-dlp-aria2-downloader/keys
%{_libexecdir}/yt-dlp-aria2-downloader/keys/yt-dlp-public.key
%{_datadir}/applications/yt-dlp-aria2-downloader.desktop
%{_datadir}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg
%{_mandir}/man1/yt-dlp-aria2-downloader.1*
%{_mandir}/man1/yt-dlp-aria2-downloader-gui.1*
%dir %{_docdir}/%{name}
%doc %{_docdir}/%{name}/README.md
%doc %{_docdir}/%{name}/README.fr.md
%doc %{_docdir}/%{name}/CHANGELOG.md
%dir %{_licensedir}/%{name}
%license %{_licensedir}/%{name}/LICENSE
%changelog
* Fri Nov 27 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.4.8-1
- Validate media language tags and progress fields, reconcile late plans and require diffutils at runtime.

* Fri Nov 27 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.4.7-1
- Fix undetermined audio language validation and use provider-neutral diagnostics.

* Wed Nov 25 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.4.6-1
- Preserve Unicode in Zenity dialogs and make engine protocols independent of the caller locale.

* Fri Nov 06 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.4.5-1
- Harden HLS privacy, media integrity, runtime links and qualification

* Mon Oct 26 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.4.4-1
- Improve audio and subtitle selection, media validation and CI reliability

* Sat Oct 24 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.4.3-1
- Improve error diagnostics and support localized ARTE formats

* Sat Oct 10 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.4.2-1
- Harden shared destination admission and qualification.

* Tue Oct 06 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.4.1-1
- Fix procfs admission and process identity handling

* Wed Sep 30 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.4.0-1
- Add shared destination concurrency and harden process lifecycle

* Sun Sep 27 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.29-1
- Fix audited correctness recovery confidentiality and qualification defects

* Sun Sep 20 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.28-1
- Harden production invariants after full code audit

* Sun Sep 20 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.27-1
- Simplify GUI progress and cover CIFS workspace cleanup

* Sun Sep 13 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.26-1
- Prepare release candidate metadata and artifact references

* Sun Sep 13 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.25-1
- Preserve pre-env observer diagnostics and distinguish procfs metadata from process identity

* Sun Sep 13 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.24-1
- Bound pre-env cancellation checks and retain authenticated failure diagnostics

* Sun Sep 13 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.23-1
- Synchronize engine worker identity publication in qualification fixtures.
- Make child readiness ordering deterministic in runner integration tests.

* Sun Sep 13 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.22-1
- Match monitor fixtures to Bash script entry points and preserve strict stderr checks
- Preserve monitor-mode cancellation and foreground startup errors on Bash 5.2

* Sun Sep 13 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.21-1
- Support ShellCheck 0.9.0 while preserving optional cleanup signals

* Sun Sep 13 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.20-1
- Prepare 2.3.20 development version after PR 78 merge sync

* Sun Sep 13 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.19-1
- Prepare 2.3.19 development version for Phase 3 fixes

* Sat Sep 12 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.18-1
- Fix isolated shfmt candidate permissions

* Sat Sep 12 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.17-1
- Prepare v2.3.17 release metadata.

* Sat Sep 12 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.16-1
- Bind release checkouts to the triggering commit.

* Sat Sep 12 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.15-1
- Optimize CI qualification promotion.

* Sat Sep 12 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.14-1
- Prepare v2.3.14 release

* Sat Sep 12 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.13-1
- Enforce coherent source versions before contributor pushes and improve agent routing.
- Qualify workflow syntax and Python 3.10; drain signal-test diagnostics safely.

* Sat Sep 12 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.12-1
- Prepare unreleased network-destination support with private local staging.
- Preserve complete media on failed publication and refuse final-name overwrites.
- Qualify transport, cleanup, and permissive-filesystem regression scenarios.

* Mon Sep 07 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.11-1
- Publish the audited concurrency, cancellation, runtime, and formatter fixes.
- Align package documentation and release references with v2.3.11.

* Mon Sep 07 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.10-1
- Share destination locks and roll back interrupted private component publication.
- Preserve GUI settings and runtime attestations; reject NUL-bearing URL files.
- Isolate shfmt validation and make documentation updates recoverable.
- Harden cancellation and count tests, reject failed ps observations, and support ARM fixtures.

* Mon Sep 07 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.9-1
- Skip service accounts during automatic launcher migration.
- Preserve active download files and diagnostic filters during cancellation.
- Clean interrupted runtime staging and preserve identical verified binaries.
- Validate runtime settings, registry paths, and private aria2 publication inputs.

* Sun Sep 06 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.8-1
- Preserve supervised command status and authenticate process-group signaling.
- Harden private transfer cleanup and HLS no-overwrite publication.
- Harden managed-runtime paths, locks, probes, updates, and recovery.
- Retire only exactly verified historical per-user launchers that mask the RPM icon.

* Sun Aug 30 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.7-1
- Improve GUI profile continuity and one-click diagnostic access.
- Add final retained-log identity with fail-closed atomic publication.
- Add fixed unattended read-only Git inspection actions.

* Sun Aug 30 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.6-1
- Improve two-stream Zenity progress weighting while preserving exact byte progress.
- Align release installation documentation and add guarded post-release updates.

* Sun Aug 30 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.5-1
- Harden runtime, GUI, launcher, cancellation, privacy, and trust boundaries.
- Reduce managed-runtime and validation latency while preserving exact checks.
- Add architecture, agent guidance, and a mechanically enforced file inventory.

* Fri Aug 28 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.4-1
- Make startup-signal qualification deterministic under parallel load.

* Fri Aug 28 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.3-1
- Repair release version validation and select the latest published upgrade baseline.

* Fri Aug 28 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.2-1
- Remove superseded audit and qualification documents from the source tree.

* Fri Aug 28 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.1-1
- Authenticate RPM Fusion bootstrap and harden release-tag authorization.
- Close test-runner startup races and improve media validation diagnostics.

* Fri Aug 28 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.3.0-1
- Unify shell architecture, runtime checks, packaging, and release validation.
- Parallelize profiled validation while retaining dedicated stress coverage.

* Thu Aug 27 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.2.6-1
- Harden shell/workflow consistency checks and runtime-manager diagnostics.
- Harden RPM per-user cleanup metadata and privilege boundaries.

* Thu Aug 27 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.2.5-1
- Add package manual pages shared with the Debian package.
- Deduplicate package runtime-preservation qualification helpers.

* Thu Aug 27 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.2.4-1
- Preserve replacement or ambiguous private aria2 staging during active cleanup.
- Add deterministic pathname-replacement regression coverage.

* Thu Aug 27 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.2.3-1
- Harden direct URL replay safety and overflow-safe numeric validation.
- Strengthen private aria2 rollback, final-media tail validation, and progress recovery.
- Align current documentation and qualification with the implemented behavior.

* Wed Aug 26 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.2.2-1
- Prevent unsafe HTTP-header replay across aria2 redirects.
- Require real content video during final-media validation.
- Terminate complete run-all process groups on interruption.
- Harden runtime timeout bounds against Bash arithmetic overflow.

* Tue Aug 25 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.2.1-1
- Recover abandoned private aria2 staging conservatively, qualify private HTTP headers, and fix GUI progress.

* Fri Aug 21 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.1.28-1
- Add OpenPGP signing for the exact Fedora release RPM and fail-closed verification.

* Fri Aug 21 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.1.27-1
- Clean managed per-user runtime and exact legacy GUI XDG data on final package erase.

* Fri Aug 21 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.1.26-1
- Qualify exact previous immutable packages, preserve user runtimes, and harden release verification.

* Thu Aug 20 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.1.25-1
- Close 2.1.24 audit findings: runtime transactions, exact artifacts, upgrades, and immutable releases.

* Thu Aug 20 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.1.24-1
- Fix managed Deno discovery, bound runtime updates, add rollback, and requalify DEB packaging.

* Sun Aug 02 2026 OscarFrog <151366285+OscarFrog@users.noreply.github.com> - 2.1.20-1
- Harden privacy, media validation, progress, dependencies, and release tests.
