#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/installer-integration.sh
# Purpose     : Validate desktop installer and launcher lifecycle behavior.
# ==============================================================================

set -euo pipefail

PROJECT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
readonly PROJECT_DIR
# shellcheck disable=SC1090
source "${PROJECT_DIR}/tests/lib/assert.sh"

for required_command in \
    bash cat chmod cmp cp desktop-file-validate diff dirname env grep ln mkdir \
    mktemp mv python3 readlink realpath rm rmdir sed setsid sleep stat; do
    require_test_command "${required_command}"
done

TEST_ROOT=$(mktemp -d)
readonly TEST_ROOT
trap 'rm -rf -- "${TEST_ROOT}" || true' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

readonly PROJECT_SUFFIX=$'Project space % $ ` quote" backslash\\ equals= apostrophe\' test'
readonly COPIED_PROJECT="${TEST_ROOT}/${PROJECT_SUFFIX}"
readonly DATA_SUFFIX=$'Data space $ ` quote" backslash\\ apostrophe\' test'
readonly DATA_HOME="${TEST_ROOT}/${DATA_SUFFIX}"
readonly APPLICATION_DIR="${DATA_HOME}/applications"
readonly DESKTOP_FILE="${APPLICATION_DIR}/yt-dlp-aria2-downloader.desktop"
readonly LAUNCHER_DIR="${DATA_HOME}/yt-dlp-aria2-downloader"
readonly LAUNCHER_LINK="${LAUNCHER_DIR}/launch"
readonly ICON_FILE="${DATA_HOME}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg"
readonly EXEC_MARKER="${TEST_ROOT}/gio-launch-marker"

assert_no_install_temporary_files_at() {
    local data_home=$1
    local label=$2
    local application_dir="${data_home}/applications"
    local launcher_dir="${data_home}/yt-dlp-aria2-downloader"
    local -a leftovers=()

    shopt -s nullglob
    leftovers=(
        "${application_dir}"/.yt-dlp-aria2-downloader.*.tmp
        "${application_dir}"/.yt-dlp-aria2-downloader.*.desktop
        "${application_dir}"/.yt-dlp-aria2-downloader.*.backup
        "${launcher_dir}"/.install.*
        "${launcher_dir}"/.launch.*.backup
        "${launcher_dir}"/.validate.*.desktop
        "${data_home}/icons/hicolor/scalable/apps"/.yt-dlp-aria2-downloader.*.tmp
        "${data_home}/icons/hicolor/scalable/apps"/.yt-dlp-aria2-downloader.*.backup
    )
    shopt -u nullglob

    if ((${#leftovers[@]} != 0)); then
        printf 'FAIL: %s\n' "${label}" >&2
        printf 'Temporary installation artifact remained: %s\n' \
            "${leftovers[@]}" >&2
        exit 1
    fi
}

assert_no_install_temporary_files() {
    local label=$1

    assert_no_install_temporary_files_at "${DATA_HOME}" "${label}"
}

assert_no_launcher_leaves_at() {
    local data_home=$1
    local label=$2

    if [[ -e ${data_home}/applications/yt-dlp-aria2-downloader.desktop ||
        -L ${data_home}/applications/yt-dlp-aria2-downloader.desktop ||
        -e ${data_home}/yt-dlp-aria2-downloader/launch ||
        -L ${data_home}/yt-dlp-aria2-downloader/launch ||
        -e ${data_home}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg ||
        -L ${data_home}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg ]]; then
        fail "${label}: a managed launcher leaf remained"
    fi
}

write_fake_gui() {
    local path=$1

    {
        printf '%s\n' '#!/usr/bin/env bash'
        printf '%s\n' 'set -euo pipefail'
        printf "printf '%%s\\\\n' \"\$0\" >%q\n" "${EXEC_MARKER}"
    } >"${path}"
    chmod +x -- "${path}"
}

test_installer_initial_installation() {
    local actual_exec expected_exec gio_start gio_timeout

    [[ -x ${PROJECT_DIR}/src/install-gui.sh ]] \
        || fail 'install-gui.sh is not executable in the source tree.'

    mkdir -p -- "${COPIED_PROJECT}"
    cp -- \
        "${PROJECT_DIR}/src/install-gui.sh" \
        "${PROJECT_DIR}/src/private-launcher-manager.py" \
        "${COPIED_PROJECT}/"
    write_fake_gui "${COPIED_PROJECT}/download-video-gui.sh"
    chmod +x -- "${COPIED_PROJECT}/install-gui.sh"

    # shellcheck disable=SC2016 # $1 and $2 are expanded by the child bash.
    assert_status 0 'install desktop launcher from hostile project path' \
        bash -c '
            set -euo pipefail
            umask 077
            export XDG_DATA_HOME="$1"
            exec bash "$2" install
        ' bash "${DATA_HOME}" "${COPIED_PROJECT}/install-gui.sh"

    [[ -f ${DESKTOP_FILE} ]] || fail 'The desktop launcher was not created.'
    [[ -L ${LAUNCHER_LINK} ]] || fail 'The stable launcher link was not created.'
    assert_link_target \
        "${LAUNCHER_LINK}" \
        "${COPIED_PROJECT}/download-video-gui.sh" \
        'stable launcher link target'

    expected_exec='Exec="'
    expected_exec+="${TEST_ROOT}/Data space "
    expected_exec+='\\$'
    expected_exec+=' '
    expected_exec+='\\`'
    expected_exec+=' quote'
    expected_exec+='\\"'
    expected_exec+=' backslash'
    expected_exec+="\\\\\\\\"
    expected_exec+=" apostrophe' test/yt-dlp-aria2-downloader/launch\""
    actual_exec=$(grep -m1 '^Exec=' -- "${DESKTOP_FILE}") \
        || fail 'The installed desktop file has no Exec line.'
    assert_equals "${expected_exec}" "${actual_exec}" \
        'desktop Exec line uses specification-compliant escaping'

    assert_file_has_line "${DESKTOP_FILE}" 'Terminal=false' \
        'desktop terminal setting'
    assert_file_has_no_line "${DESKTOP_FILE}" 'Terminal=true' \
        'desktop terminal is never enabled'
    assert_file_has_line "${DESKTOP_FILE}" 'Categories=AudioVideo;Network;' \
        'desktop categories'
    assert_file_has_line "${DESKTOP_FILE}" 'StartupNotify=false' \
        'the portable launcher does not implement startup notification'
    python3 -I -B - "${DESKTOP_FILE}" "${PROJECT_DIR}/packaging/yt-dlp-aria2-downloader.desktop" \
        "${LAUNCHER_LINK}" <<'PY_PORTABLE_DESKTOP'
from pathlib import Path
import sys

portable, packaged = (Path(path).read_text(encoding="utf-8").splitlines() for path in sys.argv[1:3])
assert [line for line in portable if not line.startswith(("Exec=", "TryExec="))] == [
    line for line in packaged if not line.startswith(("Exec=", "TryExec="))]
assert sum(line.startswith("Exec=") for line in portable) == 1
check, = (line.removeprefix("TryExec=") for line in portable if line.startswith("TryExec="))
assert check == sys.argv[3].replace("\\", "\\\\").replace("\t", "\\t")
PY_PORTABLE_DESKTOP
    assert_file_has_line "${DESKTOP_FILE}" \
        'Comment=Download a video or extract an audio track' \
        'English desktop comment'
    assert_file_has_line "${DESKTOP_FILE}" \
        'Comment[fr]=Télécharger une vidéo ou extraire une piste audio' \
        'French desktop comment'
    assert_file_has_line "${DESKTOP_FILE}" 'Icon=yt-dlp-aria2-downloader' \
        'dedicated per-user desktop icon name'
    [[ -f ${ICON_FILE} && ! -L ${ICON_FILE} ]] \
        || fail 'The dedicated per-user application icon was not installed.'
    assert_path_mode "${ICON_FILE}" 644 \
        'per-user application icon permissions'

    assert_status 0 'installed launcher passes desktop-file-validate' \
        desktop-file-validate --no-hints "${DESKTOP_FILE}"

    assert_path_mode "${DESKTOP_FILE}" 644 'installed launcher permissions'
    assert_path_mode "${LAUNCHER_DIR}" 700 \
        'private launcher-directory permissions'
    assert_no_install_temporary_files 'temporary cleanup after installation'

    if command -v gio >/dev/null 2>&1; then
        gio_timeout=${GIO_LAUNCH_TIMEOUT:-20}
        [[ ${gio_timeout} =~ ^[123456789][0123456789]*$ ]] \
            || fail "GIO_LAUNCH_TIMEOUT must be a positive integer: ${gio_timeout}"
        # Unlike arithmetic expansion, the test builtin refuses an out-of-range integer.
        if ((${#gio_timeout} > 19)) || ! builtin test "${gio_timeout}" -gt 0 2>/dev/null; then
            fail 'GIO_LAUNCH_TIMEOUT exceeds the signed 64-bit range.'
        fi
        rm -f -- "${EXEC_MARKER}"
        assert_status 0 'GLib launches the installed desktop entry' \
            gio launch "${DESKTOP_FILE}"
        gio_start=${SECONDS}
        while ((SECONDS - gio_start < gio_timeout)); do
            [[ -s ${EXEC_MARKER} ]] && break
            sleep 0.1
        done
        [[ -s ${EXEC_MARKER} ]] \
            || fail "gio did not launch the stable launcher link within ${gio_timeout}s."
        assert_equals \
            "${LAUNCHER_LINK}" \
            "$(<"${EXEC_MARKER}")" \
            'GLib launches the exact stable path'
    fi
}

test_installer_reinstallation() {
    local VALIDATION_MOCK_BIN
    local launcher_snapshot

    # A normal reinstall must remain deterministic and leave no temporary files.
    launcher_snapshot="${TEST_ROOT}/launcher-before-reinstall.desktop"
    cp -- "${DESKTOP_FILE}" "${launcher_snapshot}"
    assert_status 0 'reinstall existing desktop launcher' \
        env XDG_DATA_HOME="${DATA_HOME}" \
        bash "${COPIED_PROJECT}/install-gui.sh" install
    cmp -s -- "${launcher_snapshot}" "${DESKTOP_FILE}" || {
        diff -u -- "${launcher_snapshot}" "${DESKTOP_FILE}" >&2 || true
        fail 'A normal reinstall changed the deterministic desktop entry.'
    }
    assert_no_install_temporary_files 'temporary cleanup after reinstall'

    # A failed validation must not replace the existing launcher or stable link.
    readonly VALIDATION_MOCK_BIN="${TEST_ROOT}/validation-mock-bin"
    mkdir -p -- "${VALIDATION_MOCK_BIN}"
    cat >"${VALIDATION_MOCK_BIN}/desktop-file-validate" <<'EOF_VALIDATE'
#!/usr/bin/env bash
printf 'MOCK_VALIDATE_INVOKED:%s\n' "${*: -1}" >&2
exit 9
EOF_VALIDATE
    chmod +x -- "${VALIDATION_MOCK_BIN}/desktop-file-validate"
    assert_link_target \
        "${LAUNCHER_LINK}" \
        "${COPIED_PROJECT}/download-video-gui.sh" \
        'reinstall preserves the stable launcher link'
    assert_status 1 'failed validation is normalized' \
        env PATH="${VALIDATION_MOCK_BIN}:${PATH}" XDG_DATA_HOME="${DATA_HOME}" \
        bash "${COPIED_PROJECT}/install-gui.sh" install
    assert_text_contains "${ASSERT_OUTPUT}" 'MOCK_VALIDATE_INVOKED:' \
        'validation mock invocation marker'
    assert_text_contains "${ASSERT_OUTPUT}" 'status 9' \
        'validation status diagnostic'
    assert_text_contains "${ASSERT_OUTPUT}" 'previously installed launcher' \
        'failed validation preservation diagnostic'
    cmp -s -- "${launcher_snapshot}" "${DESKTOP_FILE}" \
        || fail 'Failed validation replaced the existing desktop entry.'
    assert_link_target \
        "${LAUNCHER_LINK}" \
        "${COPIED_PROJECT}/download-video-gui.sh" \
        'failed validation preserves the stable launcher link'
    assert_no_install_temporary_files 'temporary cleanup after failed validation'

    # A signal affecting only the validator yields no desktop verdict.
    cat >"${VALIDATION_MOCK_BIN}/desktop-file-validate" <<'EOF_VALIDATE_SIGNAL'
#!/usr/bin/env bash
kill -KILL "$$"
EOF_VALIDATE_SIGNAL
    assert_status 1 'a terminated validator prevents publication' \
        env PATH="${VALIDATION_MOCK_BIN}:${PATH}" XDG_DATA_HOME="${DATA_HOME}" \
        bash "${COPIED_PROJECT}/install-gui.sh" install
    assert_text_contains "${ASSERT_OUTPUT}" 'desktop-file-validate was terminated by signal 9' \
        'validator signal diagnostic'
    assert_text_not_contains "${ASSERT_OUTPUT}" 'launcher failed validation' \
        'a terminated validator supplied no verdict'
    assert_text_contains "${ASSERT_OUTPUT}" 'previously installed launcher' \
        'terminated validator preservation diagnostic'
    cmp -s -- "${launcher_snapshot}" "${DESKTOP_FILE}" \
        || fail 'Validator termination replaced the existing desktop entry.'
    assert_link_target \
        "${LAUNCHER_LINK}" \
        "${COPIED_PROJECT}/download-video-gui.sh" \
        'validator termination preserves the stable launcher link'
    assert_no_install_temporary_files 'temporary cleanup after validator termination'
}

# The adjacent installed copy without the final LF is a valid but wrong source.
test_installer_source_directory_bytes() {
    local project="${COPIED_PROJECT}"$'\n'
    local data_home="${TEST_ROOT}/line-break-source-data"
    local link="${data_home}/yt-dlp-aria2-downloader/launch"
    local bin="${TEST_ROOT}/line-break-source-bin"

    mkdir -- "${project}" "${bin}"
    cp -- "${PROJECT_DIR}/src/install-gui.sh" \
        "${PROJECT_DIR}/src/private-launcher-manager.py" \
        "${PROJECT_DIR}/src/download-video-gui.sh" "${project}/"
    # Stop at the first sibling import, before opening any dialog.
    printf '%s\n' '#!/usr/bin/env bash' 'exit 99' >"${bin}/zenity"
    chmod 700 -- "${bin}/zenity"
    cat >"${project}/private-process-signals.sh" <<'EOF_GUI_SOURCE'
builtin test "${SCRIPT_DIR}" = "${EXPECTED_PROJECT}" || exit 74
builtin test "${SCRIPT_PATH}" = "${EXPECTED_PROJECT}/download-video-gui.sh" || exit 75
printf '%s\n' 'GUI source verified'
exit 73
EOF_GUI_SOURCE

    assert_status 0 'install from a source directory ending in LF' \
        env XDG_DATA_HOME="${data_home}" bash "${project}/install-gui.sh" install
    assert_link_target "${link}" "${project}/download-video-gui.sh" \
        'installer retained the exact source directory'
    assert_status 73 'GUI loads its own signal library through the stable link' \
        env PATH="${bin}:${PATH}" EXPECTED_PROJECT="${project}" bash "${link}"
    assert_equals 'GUI source verified' "${ASSERT_OUTPUT}" 'GUI source probe'
    assert_status 0 'remove the launcher from the LF source' \
        env XDG_DATA_HOME="${data_home}" bash "${project}/install-gui.sh" uninstall
    assert_no_launcher_leaves_at "${data_home}" 'LF source uninstall'
    assert_no_install_temporary_files_at "${data_home}" 'LF source cleanup'
    printf '%s\n' 'Installer and GUI preserved the source directory ending in LF.'
}

test_installer_source_layout_update() {
    local project="${TEST_ROOT}/portable checkout"
    local data_home="${TEST_ROOT}/layout-data"
    local link="${data_home}/yt-dlp-aria2-downloader/launch"
    local icon='yt-dlp-aria2-downloader.svg'

    mkdir -p -- "${project}/src" "${project}/packaging/icons"
    cp -- "${PROJECT_DIR}/src/install-gui.sh" "${PROJECT_DIR}/src/private-launcher-manager.py" "${project}/"
    write_fake_gui "${project}/download-video-gui.sh"
    assert_status 0 'install from a flat checkout' \
        env XDG_DATA_HOME="${data_home}" bash "${project}/install-gui.sh" install
    assert_link_target "${link}" "${project}/download-video-gui.sh" 'flat checkout launcher'

    # A checkout update leaves the old target dangling. The embedded fallback
    # icon must not hide a lookup in src/packaging instead of packaging.
    mv -- "${project}"/{download-video-gui.sh,install-gui.sh,private-launcher-manager.py} "${project}/src/"
    printf '%s\n' '<svg xmlns="http://www.w3.org/2000/svg"><title>Layout test</title></svg>' \
        >"${project}/packaging/icons/${icon}"
    assert_status 0 'refresh launcher after the scripts move into src' \
        env XDG_DATA_HOME="${data_home}" bash "${project}/src/install-gui.sh" install
    assert_link_target "${link}" "${project}/src/download-video-gui.sh" 'updated checkout launcher'
    cmp -- "${project}/packaging/icons/${icon}" "${data_home}/icons/hicolor/scalable/apps/${icon}" \
        || fail 'The updated launcher did not use the project icon.'
    assert_status 0 'remove launcher from the new layout' \
        env XDG_DATA_HOME="${data_home}" bash "${project}/src/install-gui.sh" uninstall
    assert_no_launcher_leaves_at "${data_home}" 'updated checkout uninstall'
    assert_no_install_temporary_files_at "${data_home}" 'updated checkout cleanup'
}

test_installer_failure_modes() {
    local MISSING_PROJECT
    local conflict_data_home conflict_launcher_link no_validator_bin
    local no_validator_data required_command required_command_path
    local shared_data_home shared_victim

    # Scenario group: explicit installation failures.
    assert_status 0 'installer diagnostics preserve the initial refusal' \
        python3 -I -B - "${COPIED_PROJECT}/install-gui.sh" "${TEST_ROOT}" <<'PYTHON_INSTALLER_STDERR'
import os
from pathlib import Path
import subprocess
import sys

installer, root = map(Path, sys.argv[1:])
bin_dir = root / "installer-bin"
bin_dir.mkdir()
env = {"PATH": str(bin_dir), "XDG_DATA_HOME": str(root / "refused-home")}


def check(args, status, marker):
    command = ["/usr/bin/bash", str(installer), *args]
    target = root / (env.get("XDG_DATA_HOME") or f"{env['HOME']}/.local/share")
    # Prove which rejection is reached before making the diagnostic unreadable.
    for sink in ("capture", "closed", "full", "broken"):
        writer = subprocess.PIPE
        argv = command
        if sink == "closed":
            argv = ["/usr/bin/bash", "--noprofile", "--norc", "-c",
                     'exec 2>&-; exec "$@"', "close-stderr", *command]
        elif sink == "full":
            writer = os.open("/dev/full", os.O_WRONLY)
        elif sink == "broken":
            reader, writer = os.pipe()
            os.close(reader)
        try:
            result = subprocess.run(
                argv, cwd=root, env=env, stdout=subprocess.PIPE, stderr=writer,
                timeout=10, check=False,
            )
        finally:
            if sink in ("full", "broken"):
                os.close(writer)
        if os.path.lexists(target):
            raise RuntimeError(f"{marker!r} with {sink} stderr created the refused data path")
        if result.returncode != status or result.stdout:
            raise RuntimeError(f"{marker!r} with {sink} stderr returned {result.returncode}")
        if sink == "capture" and result.stderr != marker:
            raise RuntimeError(f"expected {marker!r}, got {result.stderr!r}")


usage = b"Usage:\n  install-gui.sh install\n  install-gui.sh uninstall\n"
check(["install"], 127, b'Error: required command "python3" was not found.\n')
for tool in ("python3", "realpath", "grep", "rpm"):
    (bin_dir / tool).symlink_to(Path("/usr/bin", tool))
(bin_dir / "uname").symlink_to("/usr/bin/false")
check([], 2, usage)
check(["unknown"], 2, usage)
env["BASHOPTS"] = "nocasematch"
check(["UNINSTALL"], 2, usage)
del env["BASHOPTS"]
check(["install"], 69, b"Error: launcher installation requires Fedora 45 x86_64.\n")
env["XDG_DATA_HOME"] = "relative"
check(["uninstall"], 1, b"Error: the XDG data path must resolve to an absolute path: relative\n")
env["HOME"] = "relative-home"
del env["XDG_DATA_HOME"]
fallback = b"Error: the XDG data path must resolve to an absolute path: relative-home/.local/share\n"
check(["install"], 1, fallback)
env["XDG_DATA_HOME"] = ""
check(["uninstall"], 1, fallback)
PYTHON_INSTALLER_STDERR

    readonly MISSING_PROJECT="${TEST_ROOT}/missing-gui-project"
    mkdir -p -- "${MISSING_PROJECT}"
    cp -- "${PROJECT_DIR}/src/install-gui.sh" "${MISSING_PROJECT}/"
    chmod +x -- "${MISSING_PROJECT}/install-gui.sh"
    assert_status 1 'installation rejects a missing GUI script' \
        env XDG_DATA_HOME="${TEST_ROOT}/missing-data" \
        bash "${MISSING_PROJECT}/install-gui.sh" install
    assert_text_contains "${ASSERT_OUTPUT}" 'absent or not executable' \
        'missing GUI diagnostic'

    write_fake_gui "${MISSING_PROJECT}/download-video-gui.sh"
    chmod -x -- "${MISSING_PROJECT}/download-video-gui.sh"
    assert_status 1 'installation rejects a non-executable GUI script' \
        env XDG_DATA_HOME="${TEST_ROOT}/nonexec-data" \
        bash "${MISSING_PROJECT}/install-gui.sh" install
    assert_text_contains "${ASSERT_OUTPUT}" 'absent or not executable' \
        'non-executable GUI diagnostic'

    assert_status 1 'relative XDG_DATA_HOME is rejected' \
        env XDG_DATA_HOME='relative-data-home' \
        bash "${COPIED_PROJECT}/install-gui.sh" install
    assert_text_contains "${ASSERT_OUTPUT}" 'must resolve to an absolute path' \
        'relative XDG data diagnostic'

    assert_status 1 'filesystem root XDG_DATA_HOME is rejected' \
        env XDG_DATA_HOME=/ \
        bash "${COPIED_PROJECT}/install-gui.sh" uninstall
    assert_text_contains "${ASSERT_OUTPUT}" \
        'refusing the filesystem root as XDG data home' \
        'filesystem-root XDG data diagnostic'

    assert_status 1 'unrepresentable XDG percent path is rejected' \
        env XDG_DATA_HOME="${TEST_ROOT}/data%home" \
        bash "${COPIED_PROJECT}/install-gui.sh" install
    assert_text_contains "${ASSERT_OUTPUT}" 'cannot be represented safely' \
        'unrepresentable XDG path diagnostic'

    conflict_data_home="${TEST_ROOT}/conflict-data"
    conflict_launcher_link="${conflict_data_home}/yt-dlp-aria2-downloader/launch"
    mkdir -p -- "${conflict_launcher_link}"
    assert_status 1 'launcher path directory conflict is rejected' \
        env XDG_DATA_HOME="${conflict_data_home}" \
        bash "${COPIED_PROJECT}/install-gui.sh" install
    assert_text_contains "${ASSERT_OUTPUT}" \
        'already exists and is not a symbolic link' \
        'launcher path conflict diagnostic'
    [[ -d ${conflict_launcher_link} ]] \
        || fail 'The conflicting launcher directory was modified.'

    assert_status 1 'XDG data path line breaks are rejected' \
        env XDG_DATA_HOME="${TEST_ROOT}"$'/broken\npath' \
        bash "${COPIED_PROJECT}/install-gui.sh" install
    assert_text_contains "${ASSERT_OUTPUT}" 'cannot be represented safely' \
        'XDG line-break diagnostic'

    shared_data_home="${TEST_ROOT}/group-writable-data"
    shared_victim="${shared_data_home}/applications/yt-dlp-aria2-downloader.desktop"
    mkdir -p -- "${shared_data_home}/applications"
    touch -- "${shared_victim}"
    chmod 0777 -- "${shared_data_home}"
    assert_status 1 'group-writable XDG data root is rejected' \
        env XDG_DATA_HOME="${shared_data_home}" \
        bash "${COPIED_PROJECT}/install-gui.sh" uninstall
    assert_text_contains "${ASSERT_OUTPUT}" \
        'writable by group or other users' \
        'group-writable XDG data diagnostic'
    [[ -f ${shared_victim} ]] \
        || fail 'Unsafe shared XDG rejection modified a victim file.'
    chmod 0700 -- "${shared_data_home}"

    # The validator is optional at runtime, but skipping it must be explicit.
    no_validator_bin="${TEST_ROOT}/no-validator-bin"
    mkdir -p -- "${no_validator_bin}"
    for required_command in bash dirname grep python3 realpath rpm uname; do
        required_command_path=$(command -v "${required_command}") \
            || fail "Required host command was not found: ${required_command}"
        ln -s -- "${required_command_path}" \
            "${no_validator_bin}/${required_command}"
    done
    no_validator_data="${TEST_ROOT}/no-validator-data"
    assert_status 0 'installation reports skipped optional validation' \
        env PATH="${no_validator_bin}" XDG_DATA_HOME="${no_validator_data}" \
        bash "${COPIED_PROJECT}/install-gui.sh" install
    assert_text_contains "${ASSERT_OUTPUT}" 'validation was skipped' \
        'missing validator note'
}

test_installer_ancestor_directory_policy() {
    assert_status 0 'launcher ancestor trust and strict leaf policy' \
        python3 -I -B - \
        "${COPIED_PROJECT}/private-launcher-manager.py" \
        "${TEST_ROOT}/ancestor-directory-policy" \
        "${COPIED_PROJECT}/download-video-gui.sh" <<'PYTHON_ANCESTOR_POLICY'
import contextlib
import errno
import importlib.util
import io
import os
import pathlib
import sys
from unittest.mock import patch

helper_path, test_root_raw, launcher_target = sys.argv[1:]
test_root = pathlib.Path(test_root_raw)
test_root.mkdir(mode=0o700)
spec = importlib.util.spec_from_file_location("private_launcher_manager", helper_path)
if spec is None or spec.loader is None:
    raise SystemExit(70)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
failures = []
case_count = 0
foreign_uid = max(1, os.geteuid() + 1)
ancestors = ("parent", "icons", "hicolor", "scalable")
strict_leaves = ("data", "applications", "launcher", "apps")


def check_filesystem_diagnostics():
    existing = test_root / "existing"
    existing.mkdir(mode=0o700)
    leaf = existing / "icon"
    leaf.write_bytes(b"fixture")
    descriptor = os.open(existing, module.directory_open_flags())
    try:
        cases = (
            (module.os, "mkdir", errno.ENOSPC, module.open_child_directory,
             (descriptor, "new", str(existing / "new")), {"create": True}),
            (module.os, "open", errno.EACCES, module.open_child_directory,
             (descriptor, "icon-dir", str(existing / "icon-dir")), {"create": False}),
            (module.fcntl, "flock", errno.ENOLCK, module.lock_data_home, (descriptor, str(existing)), {}),
            (module.os, "open", errno.EIO, module.read_bounded_regular_file, (str(leaf), "icon"), {}),
            (module.os, "stat", errno.ESTALE, module.read_icon_content, (str(leaf),), {}),
            (module.os, "open", errno.EACCES, module.open_launcher_target, (str(leaf),), {}),
            (module.os, "link", errno.EPERM, module.create_backup_link, (descriptor, "icon", ".icon."), {}),
            (module.os, "link", 99999, module.create_backup_link, (descriptor, "icon", ".icon."), {}),
        )
        (existing / "icon-dir").mkdir(mode=0o700)
        try:
            module.create_backup_link(descriptor, "icon-dir", ".icon.")
        except module.LauncherError as exc:
            if str(exc) != "cannot back up icon-dir because it is a directory":
                raise AssertionError("directory conflict must describe both install and uninstall") from exc
        else:
            raise AssertionError("accepted a directory as a managed file")
        for owner, operation, number, function, args, kwargs in cases:
            failure = OSError(number, "injected message", "injected filename")
            expected = f"errno={number}, code={errno.errorcode.get(number, 'UNKNOWN')}"
            with patch.object(owner, operation, side_effect=failure) as call:
                try:
                    function(*args, **kwargs)
                except module.LauncherError as exc:
                    if exc.__cause__ is not failure or expected not in str(exc) or "injected" in str(exc):
                        raise AssertionError((function.__name__, expected, str(exc))) from exc
                    if operation == "link" and str(exc) != f"unable to create a backup for icon ({expected})":
                        raise AssertionError("misleading backup diagnostic") from exc
                else:
                    raise AssertionError(f"{function.__name__} ignored {operation} failure")
            call.assert_called_once()
        # A failed second open provides no comparison with the original inode.
        real_open = os.open
        for function, args, affected, number in (
            (module.validate_data_home_path_identity, (str(existing), descriptor), existing.name, errno.EMFILE),
            (module.validate_directory_branch_identity,
             (descriptor, str(existing), ("icon-dir",), None), "icon-dir", errno.EACCES),
            (module.validate_launcher_target_identity, (str(leaf), descriptor), str(leaf), errno.EIO),
        ):
            failure = OSError(number, "injected message", "injected filename")

            def reopen(path, *values, **options):
                if path == affected:
                    raise failure
                return real_open(path, *values, **options)

            with patch.object(module.os, "open", reopen):
                try:
                    function(*args)
                except module.LauncherError as exc:
                    expected = f"errno={number}, code={errno.errorcode[number]}"
                    if not exc.__cause__ or exc.__cause__.__cause__ is not failure:
                        raise AssertionError("lost reopen failure") from exc
                    if expected not in str(exc) or "unable to confirm" not in str(exc):
                        raise AssertionError("missing reinspection cause") from exc
                    if "changed" in str(exc) or "injected" in str(exc):
                        raise AssertionError("unverified replacement or raw exception") from exc
                else:
                    raise AssertionError("reinspection failure ignored")
        if leaf.read_bytes() != b"fixture" or {p.name for p in existing.iterdir()} != {"icon", "icon-dir"}:
            raise AssertionError("an injected failure changed a launcher fixture")
    finally:
        os.close(descriptor)


check_filesystem_diagnostics()


def identity(path):
    metadata = path.stat()
    return metadata.st_dev, metadata.st_ino


@contextlib.contextmanager
def directory_owners(overrides):
    # Only metadata for selected real directory inodes is mocked. UID, access
    # checks, symlink resolution and directory permissions remain unchanged.
    original_fstat = module.os.fstat

    def fstat(descriptor):
        metadata = original_fstat(descriptor)
        owner = overrides.get((metadata.st_dev, metadata.st_ino))
        if owner is None:
            return metadata
        fields = list(metadata)
        fields[4] = owner
        return os.stat_result(fields)

    module.os.fstat = fstat
    try:
        yield
    finally:
        module.os.fstat = original_fstat


def layout(label):
    parent = test_root / label / "parent"
    data = parent / "data"
    paths = {
        "parent": parent,
        "data": data,
        "applications": data / "applications",
        "launcher": data / module.APP_ID,
        "icons": data / "icons",
        "hicolor": data / "icons/hicolor",
        "scalable": data / "icons/hicolor/scalable",
        "apps": data / "icons/hicolor/scalable/apps",
    }
    for path in paths.values():
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.chmod(0o700)
    sentinel = data / "unrelated-user-file"
    sentinel.write_bytes(b"preserve unrelated user data\n")
    return data, paths, sentinel


def leaves(data):
    return [
        data / "applications" / module.DESKTOP_NAME,
        data / module.APP_ID / "launch",
        data / "icons/hicolor/scalable/apps" / module.ICON_NAME,
    ]


def snapshot(paths):
    result = []
    for path in paths:
        if not path.exists() and not path.is_symlink():
            result.append(None)
            continue
        metadata = path.lstat()
        content = os.readlink(path) if path.is_symlink() else path.read_bytes()
        result.append((metadata.st_dev, metadata.st_ino, metadata.st_mode, content))
    return result


def transaction(operation, data, after_anchor=None):
    with contextlib.redirect_stdout(io.StringIO()):
        if operation == "install":
            module.install_launcher(
                str(data), launcher_target, str(test_root / "missing-icon.svg"),
                after_anchor=after_anchor,
            )
        else:
            module.uninstall_launcher(str(data), after_anchor=after_anchor)


def check(label, action):
    global case_count
    case_count += 1
    descriptor_count = len(os.listdir("/proc/self/fd"))
    try:
        action()
    except (AssertionError, module.LauncherError) as error:
        failures.append(f"{label}: {error}")
    if len(os.listdir("/proc/self/fd")) != descriptor_count:
        failures.append(f"{label}: transaction leaked a descriptor")


def static_policy(operation, branch, mode, owner, accepted):
    label = f"{operation}-{branch}-{mode:o}-{owner}"
    data, paths, sentinel = layout(label)
    if operation == "uninstall":
        transaction("install", data)
    before = snapshot(leaves(data) + [sentinel])
    paths[branch].chmod(mode)
    overrides = {} if owner is None else {identity(paths[branch]): owner}
    rejected = False
    with directory_owners(overrides):
        try:
            transaction(operation, data)
        except module.LauncherError:
            rejected = True
    assert rejected != accepted, (
        "unexpected acceptance of unsafe chain" if not accepted else "safe chain rejected"
    )
    if rejected:
        assert snapshot(leaves(data) + [sentinel]) == before, (
            "rejection changed managed leaves or user data"
        )
    else:
        assert sentinel.read_bytes() == b"preserve unrelated user data\n"
        present = [path.exists() or path.is_symlink() for path in leaves(data)]
        assert present == [operation == "install"] * 3, "transaction did not complete"


for operation in ("install", "uninstall"):
    for branch in ancestors:
        for mode, owner, accepted in (
            (0o755, None, True),
            (0o755, 0, True),
            (0o1777, None, True),
            (0o1777, 0, True),
            (0o777, None, False),
            (0o775, None, False),
            (0o755, foreign_uid, False),
        ):
            label = f"{operation}/{branch}/{mode:o}/owner={owner}"
            check(label, lambda: static_policy(operation, branch, mode, owner, accepted))
    for branch in strict_leaves:
        policies = [(0o1777, None), (0o755, foreign_uid)]
        if os.geteuid() != 0:
            policies.append((0o755, 0))
        for mode, owner in policies:
            label = f"strict-{operation}/{branch}/{mode:o}/owner={owner}"
            check(label, lambda: static_policy(operation, branch, mode, owner, False))


def missing_child(branch):
    data, paths, _sentinel = layout(f"missing-child-{branch}")
    paths[branch].chmod(0o777)
    absent = paths[branch] / "must-not-be-created"
    parent_fd = os.open(paths[branch], module.directory_open_flags())
    try:
        try:
            if branch == "parent":
                descriptor = module.open_data_home(str(absent), create=True)
            else:
                descriptor = module.open_directory_branch(
                    parent_fd, str(paths[branch]), (absent.name,), create=True,
                )
        except module.LauncherError:
            pass
        else:
            if descriptor is not None:
                os.close(descriptor)
            raise AssertionError("unsafe parent accepted before creating child")
        assert not absent.exists(), "directory created below rejected parent"
    finally:
        os.close(parent_fd)


for branch in ancestors:
    check(f"missing-child/{branch}", lambda: missing_child(branch))


def changed_policy(operation, branch, timing):
    data, paths, sentinel = layout(f"changed-{operation}-{branch}-{timing}")
    transaction("install", data)
    managed = leaves(data)
    before = snapshot(managed + [sentinel])
    managed_parents = {identity(path.parent) for path in managed}
    publications = []
    original_replace = module.os.replace
    original_unlink = module.os.unlink
    original_backup = module.create_backup_link
    changed = False

    def change():
        nonlocal changed
        paths[branch].chmod(0o1777 if branch in strict_leaves else 0o777)
        changed = True

    def replace(source, destination, *args, **kwargs):
        descriptor = kwargs.get("dst_dir_fd")
        if descriptor is not None:
            metadata = os.fstat(descriptor)
            if (metadata.st_dev, metadata.st_ino) in managed_parents:
                publications.append(("replace", destination))
        return original_replace(source, destination, *args, **kwargs)

    def unlink(path, *args, **kwargs):
        descriptor = kwargs.get("dir_fd")
        if descriptor is not None and path in {
            module.DESKTOP_NAME, module.ICON_NAME, "launch"
        }:
            metadata = os.fstat(descriptor)
            if (metadata.st_dev, metadata.st_ino) in managed_parents:
                publications.append(("unlink", path))
        return original_unlink(path, *args, **kwargs)

    def backup(*args, **kwargs):
        result = original_backup(*args, **kwargs)
        if not changed:
            change()
        return result

    module.os.replace = replace
    module.os.unlink = unlink
    if timing == "backup":
        module.create_backup_link = backup
    rejected = False
    try:
        try:
            transaction(operation, data, change if timing == "anchor" else None)
        except module.LauncherError:
            rejected = True
    finally:
        module.os.replace = original_replace
        module.os.unlink = original_unlink
        module.create_backup_link = original_backup
    assert changed, "race hook did not run"
    assert rejected, "directory became unsafe but transaction succeeded"
    assert not publications, f"managed leaves changed before refusal: {publications}"
    assert snapshot(managed + [sentinel]) == before, (
        "previous installation or unrelated data changed"
    )


for operation in ("install", "uninstall"):
    for branch in ancestors + strict_leaves:
        for timing in ("anchor", "backup"):
            check(
                f"changed-{operation}/{branch}/{timing}",
                lambda: changed_policy(operation, branch, timing),
            )


def replaced_ancestor(operation, branch, symbolic):
    data, paths, sentinel = layout(f"replaced-{operation}-{branch}-{symbolic}")
    transaction("install", data)
    original_leaves = leaves(data) + [sentinel]
    before = snapshot(original_leaves)
    original = paths[branch]
    saved = original.with_name(original.name + "-saved")
    replacement_sentinel = original / "preserve-replacement"

    def change():
        original.rename(saved)
        if symbolic:
            original.symlink_to(saved, target_is_directory=True)
        else:
            original.mkdir(mode=0o700)
            replacement_sentinel.write_bytes(b"replacement user data\n")

    try:
        transaction(operation, data, change)
    except module.LauncherError:
        pass
    else:
        raise AssertionError("replaced ancestor accepted")
    anchored_leaves = [
        saved / path.relative_to(original) if path.is_relative_to(original) else path
        for path in original_leaves
    ]
    assert snapshot(anchored_leaves) == before, (
        "anchored installation changed after replacement"
    )
    if not symbolic:
        assert replacement_sentinel.read_bytes() == b"replacement user data\n"
        assert list(original.iterdir()) == [replacement_sentinel], (
            "replacement directory modified"
        )


for operation in ("install", "uninstall"):
    for branch in ("parent", "hicolor"):
        for symbolic in (False, True):
            check(
                f"replaced-{operation}/{branch}/symlink={symbolic}",
                lambda: replaced_ancestor(operation, branch, symbolic),
            )

if failures:
    print(f"{len(failures)} failures across {case_count} ancestor-policy cases:")
    print("\n".join(failures))
    raise SystemExit(1)
print(f"Launcher ancestor policy: {case_count} cases passed.")
PYTHON_ANCESTOR_POLICY
}

assert_uninstall_symlink_refused() {
    local data_home=$1 component=$2 label=$3
    local expected="Error: refusing a symbolic-link installation directory: ${component}."

    assert_status_split 1 "${label}" \
        env XDG_DATA_HOME="${data_home}" bash "${COPIED_PROJECT}/install-gui.sh" uninstall
    # Match the complete diagnostic line while allowing independent diagnostics.
    assert_text_contains $'\n'"${ASSERT_STDERR}"$'\n' $'\n'"${expected}"$'\n' \
        "${label} diagnostic"
}

test_installer_uninstall_symlink_boundaries() {
    local applications_data="${TEST_ROOT}/uninstall-applications-link"
    local applications_victim="${TEST_ROOT}/uninstall-applications-victim"
    local component_data=''
    local component_parent="${TEST_ROOT}/uninstall-component-parent"
    local component_victim="${TEST_ROOT}/uninstall-component-victim"
    local data_home_link="${TEST_ROOT}/uninstall-data-home-link"
    local data_home_victim="${TEST_ROOT}/uninstall-data-home-victim"
    local icons_data="${TEST_ROOT}/uninstall-icons-link"
    local icons_victim="${TEST_ROOT}/uninstall-icons-victim"
    local launcher_data="${TEST_ROOT}/uninstall-launcher-link"
    local launcher_victim="${TEST_ROOT}/uninstall-launcher-victim"
    local scalable_data="${TEST_ROOT}/uninstall-scalable-link"
    local scalable_victim="${TEST_ROOT}/uninstall-scalable-victim"

    assert_status 0 'installer preserves files and mode on launcher conflict' \
        python3 -I -B - "${COPIED_PROJECT}" "${TEST_ROOT}/uninstall-file" <<'PY_LAUNCHER_FILE'
import os
from pathlib import Path
import subprocess
import sys

project, root = map(Path, sys.argv[1:])
app = "yt-dlp-aria2-downloader"


def snapshot(data):
    return {p.relative_to(data): (p.lstat().st_ino, p.lstat().st_mode, p.read_bytes())
            for p in data.rglob("*") if not p.is_dir()}


for complete in (False, True):
    data = root / ("complete" if complete else "file-only")
    entries = [data / app / "launch"]
    if complete:
        entries.extend([data / "applications" / f"{app}.desktop",
                        data / "icons/hicolor/scalable/apps" / f"{app}.svg"])
    for entry in entries:
        entry.parent.mkdir(mode=0o700, parents=True)
        entry.write_bytes(entry.name.encode())

    before = snapshot(data)
    for expected, command in (
        (65, [sys.executable, "-IB", project / "private-launcher-manager.py", "uninstall", "--data-home", data]),
        (1, ["bash", project / "install-gui.sh", "uninstall"]),
    ):
        result = subprocess.run(command, env={**os.environ, "XDG_DATA_HOME": str(data)},
                                capture_output=True, timeout=15, check=False)
        if result.returncode != expected or result.stdout or b"not a symbolic link" not in result.stderr:
            raise AssertionError((expected, result.returncode, result.stdout, result.stderr))
        if snapshot(data) != before:
            raise AssertionError("uninstall changed files beside a conflicting launcher")
    if complete:
        # A conflicting launch entry must be refused before the install sweep.
        entries[0].parent.chmod(0o755)
        previous = data / "applications" / f".{app}.{'a' * 24}.desktop"
        previous.write_bytes(b"earlier partial")
        initial = snapshot(data)
        result = subprocess.run(["bash", project / "install-gui.sh", "install"],
                                env={**os.environ, "XDG_DATA_HOME": str(data)},
                                capture_output=True, timeout=15, check=False)
        if result.returncode != 1 or b"not a symbolic link" not in result.stderr:
            raise AssertionError((result.returncode, result.stdout, result.stderr))
        if entries[0].parent.stat().st_mode & 0o777 != 0o755 or snapshot(data) != initial:
            raise AssertionError("installation changed directory mode or entries before refusal")
PY_LAUNCHER_FILE

    mkdir -p -- \
        "${data_home_victim}/applications" \
        "${data_home_victim}/yt-dlp-aria2-downloader/.install.stale" \
        "${data_home_victim}/icons/hicolor/scalable/apps"
    touch -- \
        "${data_home_victim}/applications/yt-dlp-aria2-downloader.desktop" \
        "${data_home_victim}/yt-dlp-aria2-downloader/launch" \
        "${data_home_victim}/yt-dlp-aria2-downloader/.install.stale/keep" \
        "${data_home_victim}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg"
    ln -s -- "${data_home_victim}" "${data_home_link}"
    assert_uninstall_symlink_refused "${data_home_link}" "${data_home_link}" \
        'uninstall rejects a symlinked XDG data root'
    [[ -f ${data_home_victim}/applications/yt-dlp-aria2-downloader.desktop &&
        -f ${data_home_victim}/yt-dlp-aria2-downloader/launch &&
        -f ${data_home_victim}/yt-dlp-aria2-downloader/.install.stale/keep &&
        -f ${data_home_victim}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg ]] \
        || fail 'Uninstall modified a symlinked XDG data root target.'

    component_data="${component_parent}/linked/data"
    mkdir -p -- \
        "${component_parent}" \
        "${component_victim}/data/applications" \
        "${component_victim}/data/yt-dlp-aria2-downloader/.install.stale" \
        "${component_victim}/data/icons/hicolor/scalable/apps"
    touch -- \
        "${component_victim}/data/applications/yt-dlp-aria2-downloader.desktop" \
        "${component_victim}/data/yt-dlp-aria2-downloader/launch" \
        "${component_victim}/data/yt-dlp-aria2-downloader/.install.stale/keep" \
        "${component_victim}/data/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg"
    ln -s -- "${component_victim}" "${component_parent}/linked"
    assert_uninstall_symlink_refused "${component_data}" "${component_parent}/linked" \
        'uninstall rejects a symlinked XDG parent component'
    [[ -f ${component_victim}/data/applications/yt-dlp-aria2-downloader.desktop &&
        -f ${component_victim}/data/yt-dlp-aria2-downloader/launch &&
        -f ${component_victim}/data/yt-dlp-aria2-downloader/.install.stale/keep &&
        -f ${component_victim}/data/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg ]] \
        || fail 'Uninstall modified a symlinked XDG parent-component target.'

    mkdir -p -- "${applications_data}" "${applications_victim}"
    touch -- \
        "${applications_victim}/yt-dlp-aria2-downloader.desktop" \
        "${applications_victim}/keep"
    ln -s -- "${applications_victim}" "${applications_data}/applications"
    assert_uninstall_symlink_refused "${applications_data}" "${applications_data}/applications" \
        'uninstall rejects a symlinked applications directory'
    [[ -f ${applications_victim}/yt-dlp-aria2-downloader.desktop &&
        -f ${applications_victim}/keep ]] \
        || fail 'Uninstall modified a symlinked applications target.'

    mkdir -p -- "${launcher_data}" "${launcher_victim}/.install.stale"
    touch -- "${launcher_victim}/launch" "${launcher_victim}/keep"
    ln -s -- "${launcher_victim}" \
        "${launcher_data}/yt-dlp-aria2-downloader"
    assert_uninstall_symlink_refused "${launcher_data}" "${launcher_data}/yt-dlp-aria2-downloader" \
        'uninstall rejects a symlinked launcher directory'
    [[ -f ${launcher_victim}/launch && -d ${launcher_victim}/.install.stale &&
        -f ${launcher_victim}/keep ]] \
        || fail 'Uninstall modified a symlinked launcher target.'

    mkdir -p -- \
        "${scalable_data}/icons/hicolor/scalable" "${scalable_victim}"
    touch -- \
        "${scalable_victim}/yt-dlp-aria2-downloader.svg" \
        "${scalable_victim}/keep"
    ln -s -- "${scalable_victim}" \
        "${scalable_data}/icons/hicolor/scalable/apps"
    assert_uninstall_symlink_refused "${scalable_data}" "${scalable_data}/icons/hicolor/scalable/apps" \
        'uninstall rejects a symlinked icon leaf directory'
    [[ -f ${scalable_victim}/yt-dlp-aria2-downloader.svg &&
        -f ${scalable_victim}/keep ]] \
        || fail 'Uninstall modified a symlinked icon leaf target.'

    mkdir -p -- "${icons_data}" "${icons_victim}/hicolor/scalable/apps"
    touch -- \
        "${icons_victim}/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg" \
        "${icons_victim}/keep"
    ln -s -- "${icons_victim}" "${icons_data}/icons"
    assert_uninstall_symlink_refused "${icons_data}" "${icons_data}/icons" \
        'uninstall rejects a symlinked intermediate icon directory'
    [[ -f ${icons_victim}/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg &&
        -f ${icons_victim}/keep ]] \
        || fail 'Uninstall modified a symlinked intermediate icon target.'
}

test_installer_uninstall_anchor_race() {
    local race_data_home="${TEST_ROOT}/uninstall-anchor-race-data"
    local race_saved_home="${TEST_ROOT}/uninstall-anchor-race-saved"
    local race_victim="${TEST_ROOT}/uninstall-anchor-race-victim"

    mkdir -p -- \
        "${race_data_home}/applications" \
        "${race_data_home}/yt-dlp-aria2-downloader/.install.0123456789abcdef01234567" \
        "${race_data_home}/icons/hicolor/scalable/apps" \
        "${race_victim}/applications" \
        "${race_victim}/yt-dlp-aria2-downloader/.install.stale" \
        "${race_victim}/icons/hicolor/scalable/apps"
    touch -- \
        "${race_data_home}/applications/yt-dlp-aria2-downloader.desktop" \
        "${race_data_home}/yt-dlp-aria2-downloader/launch" \
        "${race_data_home}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg" \
        "${race_victim}/applications/yt-dlp-aria2-downloader.desktop" \
        "${race_victim}/yt-dlp-aria2-downloader/launch" \
        "${race_victim}/yt-dlp-aria2-downloader/.install.stale/keep" \
        "${race_victim}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg"
    ln -s -- \
        "${COPIED_PROJECT}/download-video-gui.sh" \
        "${race_data_home}/yt-dlp-aria2-downloader/.install.0123456789abcdef01234567/launch"

    assert_status 0 'uninstall stays on anchored descriptors after root replacement' \
        python3 -I -B - \
        "${COPIED_PROJECT}/private-launcher-manager.py" \
        "${race_data_home}" \
        "${race_saved_home}" \
        "${race_victim}" <<'PYTHON_ANCHOR_RACE'
import importlib.util
import os
import pathlib
import sys

helper_path, data_home, saved_home, victim = sys.argv[1:]
spec = importlib.util.spec_from_file_location("private_launcher_manager", helper_path)
if spec is None or spec.loader is None:
    raise SystemExit(70)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
staging_relative = pathlib.Path(
    "yt-dlp-aria2-downloader/.install.0123456789abcdef01234567"
)


def staging_snapshot(root: pathlib.Path) -> tuple:
    directory = root / staging_relative
    link = directory / "launch"
    directory_stat = directory.lstat()
    link_stat = link.lstat()
    return (
        directory_stat.st_dev, directory_stat.st_ino, directory_stat.st_mode,
        link_stat.st_dev, link_stat.st_ino, link_stat.st_mode, os.readlink(link),
    )


staging_before = staging_snapshot(pathlib.Path(data_home))


def replace_data_home() -> None:
    os.rename(data_home, saved_home)
    os.symlink(victim, data_home)


try:
    module.uninstall_launcher(data_home, after_anchor=replace_data_home)
except module.LauncherError as error:
    if "changed during the launcher transaction" not in str(error):
        raise
else:
    raise SystemExit(1)

saved_root = pathlib.Path(saved_home)
if not (saved_root / "applications/yt-dlp-aria2-downloader.desktop").is_file():
    raise SystemExit(1)
if not (saved_root / "yt-dlp-aria2-downloader/launch").is_file():
    raise SystemExit(1)
# Root replacement is rejected before stale cleanup, so even an eligible
# staging directory on the old anchored root must remain untouched.
if not (
    saved_root
    / "yt-dlp-aria2-downloader/.install.0123456789abcdef01234567/launch"
).is_symlink():
    raise SystemExit(1)
if staging_snapshot(saved_root) != staging_before:
    raise RuntimeError("root replacement changed the pre-existing staging directory")
if not (
    saved_root / "icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg"
).is_file():
    raise SystemExit(1)
PYTHON_ANCHOR_RACE

    [[ -f ${race_victim}/applications/yt-dlp-aria2-downloader.desktop &&
        -f ${race_victim}/yt-dlp-aria2-downloader/launch &&
        -f ${race_victim}/yt-dlp-aria2-downloader/.install.stale/keep &&
        -f ${race_victim}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg ]] \
        || fail 'Anchored uninstall modified the replacement XDG victim.'
}

test_installer_install_anchor_race() {
    local race_data_home="${TEST_ROOT}/install-anchor-race-data"
    local race_saved_home="${TEST_ROOT}/install-anchor-race-saved"
    local race_victim="${TEST_ROOT}/install-anchor-race-victim"

    mkdir -p -- \
        "${race_victim}/applications" \
        "${race_victim}/yt-dlp-aria2-downloader" \
        "${race_victim}/icons/hicolor/scalable/apps"
    touch -- \
        "${race_victim}/applications/yt-dlp-aria2-downloader.desktop" \
        "${race_victim}/yt-dlp-aria2-downloader/launch" \
        "${race_victim}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg"

    assert_status 0 'install stays on anchored descriptors after root replacement' \
        python3 -I -B - \
        "${COPIED_PROJECT}/private-launcher-manager.py" \
        "${race_data_home}" \
        "${race_saved_home}" \
        "${race_victim}" \
        "${COPIED_PROJECT}/download-video-gui.sh" <<'PYTHON_INSTALL_ANCHOR_RACE'
import importlib.util
import os
import pathlib
import sys

helper_path, data_home, saved_home, victim, launcher_target = sys.argv[1:]
spec = importlib.util.spec_from_file_location("private_launcher_manager", helper_path)
if spec is None or spec.loader is None:
    raise SystemExit(70)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def replace_data_home() -> None:
    os.rename(data_home, saved_home)
    os.symlink(victim, data_home)


try:
    module.install_launcher(
        data_home,
        launcher_target,
        str(pathlib.Path(helper_path).parent / "missing-icon.svg"),
        after_anchor=replace_data_home,
    )
except module.LauncherError as error:
    if "changed during the launcher transaction" not in str(error):
        raise
else:
    raise SystemExit(1)

saved_root = pathlib.Path(saved_home)
if (
    not saved_root.is_dir() or saved_root.is_symlink()
    or not pathlib.Path(data_home).is_symlink() or os.readlink(data_home) != victim
):
    raise AssertionError("the install root replacement did not create its saved directory and link")
for managed_leaf in (
    saved_root / "applications/yt-dlp-aria2-downloader.desktop",
    saved_root / "yt-dlp-aria2-downloader/launch",
    saved_root / "icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg",
):
    if managed_leaf.exists() or managed_leaf.is_symlink():
        raise SystemExit(1)
PYTHON_INSTALL_ANCHOR_RACE

    [[ -f ${race_victim}/applications/yt-dlp-aria2-downloader.desktop &&
        ! -s ${race_victim}/applications/yt-dlp-aria2-downloader.desktop &&
        -f ${race_victim}/yt-dlp-aria2-downloader/launch &&
        ! -L ${race_victim}/yt-dlp-aria2-downloader/launch &&
        -f ${race_victim}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg &&
        ! -s ${race_victim}/icons/hicolor/scalable/apps/yt-dlp-aria2-downloader.svg ]] \
        || fail 'Anchored install modified the replacement XDG victim.'
}

test_installer_install_branch_races() {
    assert_status 0 'install detects every managed directory replacement' \
        python3 -I -B - \
        "${COPIED_PROJECT}/private-launcher-manager.py" \
        "${TEST_ROOT}/install-branch-races" \
        "${COPIED_PROJECT}/download-video-gui.sh" <<'PYTHON_INSTALL_BRANCH_RACES'
import importlib.util
import os
import pathlib
import sys

helper_path, test_root_raw, launcher_target = sys.argv[1:]
test_root = pathlib.Path(test_root_raw)
test_root.mkdir(mode=0o700)
spec = importlib.util.spec_from_file_location("private_launcher_manager", helper_path)
if spec is None or spec.loader is None:
    raise SystemExit(70)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def replacement_paths(data_home: pathlib.Path, branch: str) -> tuple[pathlib.Path, str]:
    if branch == "applications":
        return data_home / "applications", module.DESKTOP_NAME
    if branch == "launcher":
        return data_home / module.APP_ID, "launch"
    return data_home / "icons/hicolor/scalable/apps", module.ICON_NAME


for branch in ("applications", "launcher", "icons"):
    data_home = test_root / branch

    def replace_branch(
        branch_name: str = branch, root: pathlib.Path = data_home
    ) -> None:
        original, victim_name = replacement_paths(root, branch_name)
        saved = root / f".saved-{branch_name}"
        os.rename(original, saved)
        os.mkdir(original, mode=0o700)
        (original / victim_name).touch(mode=0o600)

    try:
        module.install_launcher(
            str(data_home),
            launcher_target,
            str(test_root / "missing-icon.svg"),
            after_anchor=replace_branch,
        )
    except module.LauncherError as error:
        if "managed launcher directory" not in str(error):
            raise
    else:
        raise SystemExit(1)

    replacement, victim_name = replacement_paths(data_home, branch)
    victim = replacement / victim_name
    if not victim.is_file() or victim.is_symlink() or victim.stat().st_size != 0:
        raise SystemExit(1)
PYTHON_INSTALL_BRANCH_RACES
}

test_installer_concurrent_transactions() {
    assert_status 0 'installer transactions serialize on the anchored data root' \
        python3 -I -B - \
        "${COPIED_PROJECT}/private-launcher-manager.py" \
        "${TEST_ROOT}/installer-concurrent-data" \
        "${COPIED_PROJECT}/download-video-gui.sh" <<'PYTHON_CONCURRENT_TRANSACTIONS'
import importlib.util
import pathlib
import sys
import threading

helper_path, data_home, launcher_target = sys.argv[1:]
spec = importlib.util.spec_from_file_location("private_launcher_manager", helper_path)
if spec is None or spec.loader is None:
    raise SystemExit(70)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

install_published = threading.Event()
release_install = threading.Event()
uninstall_lock_attempted = threading.Event()
uninstall_finished = threading.Event()
failures = []
original_flock = module.fcntl.flock
original_validate = module.validate_managed_path_identities


def observing_flock(descriptor: int, operation: int) -> None:
    if threading.current_thread().name == "uninstall-transaction":
        uninstall_lock_attempted.set()
    original_flock(descriptor, operation)


def pausing_validate(*args: object, **kwargs: object) -> None:
    if threading.current_thread().name == "install-transaction":
        install_published.set()
        if not release_install.wait(10):
            raise RuntimeError("timed out releasing the install transaction")
    original_validate(*args, **kwargs)


def run_install() -> None:
    try:
        module.install_launcher(
            data_home,
            launcher_target,
            str(pathlib.Path(data_home) / "missing-icon.svg"),
        )
    except BaseException as error:
        failures.append(error)


def run_uninstall() -> None:
    try:
        module.uninstall_launcher(data_home)
    except BaseException as error:
        failures.append(error)
    finally:
        uninstall_finished.set()


module.fcntl.flock = observing_flock
module.validate_managed_path_identities = pausing_validate
install_thread = threading.Thread(target=run_install, name="install-transaction")
uninstall_thread = threading.Thread(target=run_uninstall, name="uninstall-transaction")
try:
    install_thread.start()
    if not install_published.wait(10):
        raise RuntimeError("install transaction did not reach final validation")
    uninstall_thread.start()
    if not uninstall_lock_attempted.wait(10):
        raise RuntimeError("uninstall transaction did not attempt the shared lock")
    if uninstall_finished.wait(0.25):
        raise RuntimeError("uninstall bypassed the active install transaction")
finally:
    try:
        release_install.set()
        for thread in (install_thread, uninstall_thread):
            if thread.ident is not None:
                thread.join(10)
    finally:
        module.validate_managed_path_identities = original_validate
        module.fcntl.flock = original_flock

if install_thread.is_alive() or uninstall_thread.is_alive() or failures:
    raise SystemExit(1)

data_root = pathlib.Path(data_home)
for leaf in (
    data_root / "applications" / module.DESKTOP_NAME,
    data_root / module.APP_ID / "launch",
    data_root / "icons/hicolor/scalable/apps" / module.ICON_NAME,
):
    if leaf.exists() or leaf.is_symlink():
        raise SystemExit(1)
PYTHON_CONCURRENT_TRANSACTIONS
}

test_installer_transaction_rollbacks() {
    assert_status 0 'installer rolls back partial publication and removal' \
        python3 -I -B - \
        "${COPIED_PROJECT}/private-launcher-manager.py" \
        "${TEST_ROOT}/installer-rollback" <<'PYTHON_TRANSACTION_ROLLBACKS'
import contextlib
import errno
import importlib.util
import inspect
import io
import os
import pathlib
import signal
import stat
import sys
from unittest.mock import patch

helper_path, test_root_raw = sys.argv[1:]
test_root = pathlib.Path(test_root_raw)
test_root.mkdir(mode=0o700)
spec = importlib.util.spec_from_file_location("private_launcher_manager", helper_path)
if spec is None or spec.loader is None:
    raise SystemExit(70)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

# The asynchronous handler must remain flag-only. Changing dispositions from
# inside the callback races with the wrapper's concurrent internal TERM and can
# make CPython emit an otherwise ignored signal-handler traceback.
original_signal_setter = module.signal.signal


def reject_signal_disposition_change(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("shutdown callback changed a signal disposition")


module.signal.signal = reject_signal_disposition_change
try:
    module.request_shutdown(signal.SIGHUP, None)
    module.request_shutdown(signal.SIGTERM, None)
finally:
    module.signal.signal = original_signal_setter
if module._pending_shutdown_signal != signal.SIGHUP:
    raise RuntimeError("repeated shutdown callback replaced the first signal")
module._pending_shutdown_signal = None

module._shutdown_delivery_safe = True
try:
    try:
        module.request_shutdown(signal.SIGHUP, None)
    except module.LauncherInterruptedError as error:
        if error.exit_status != 128 + signal.SIGHUP:
            raise RuntimeError("immediate callback changed signal status") from error
    else:
        raise RuntimeError("first immediate callback did not terminate")
    module.request_shutdown(signal.SIGTERM, None)
    if module._pending_shutdown_signal != signal.SIGHUP:
        raise RuntimeError("late repeated callback replaced the first signal")
finally:
    module._shutdown_delivery_safe = False
    module._pending_shutdown_signal = None


def write_executable(path: pathlib.Path, marker: str) -> None:
    path.write_text(f"#!/usr/bin/env bash\n# {marker}\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)


old_target = test_root / "old-gui.sh"
new_target = test_root / "new-gui.sh"
old_icon = test_root / "old-icon.svg"
new_icon = test_root / "new-icon.svg"
write_executable(old_target, "old")
write_executable(new_target, "new")
old_icon.write_bytes(b"<svg><title>old</title></svg>\n")
new_icon.write_bytes(b"<svg><title>new</title></svg>\n")

invalid_data_home = os.fsencode(str(test_root)) + b"/invalid-utf8-\xff"
invalid_path_result = module.subprocess.run(
    [
        os.fsencode(sys.executable),
        os.fsencode(helper_path),
        b"install",
        b"--data-home",
        invalid_data_home,
        b"--launcher-target",
        os.fsencode(new_target),
        b"--icon-source",
        os.fsencode(new_icon),
    ],
    stdout=module.subprocess.PIPE,
    stderr=module.subprocess.PIPE,
    check=False,
)
if invalid_path_result.returncode != module.EXIT_VALIDATION:
    raise RuntimeError("non-UTF-8 XDG path did not return a validation status")
if b"valid UTF-8" not in invalid_path_result.stderr:
    raise RuntimeError("non-UTF-8 XDG path did not report a stable diagnostic")
if b"Traceback (most recent call last)" in invalid_path_result.stderr:
    raise RuntimeError("non-UTF-8 XDG path emitted a Python traceback")
# A buffered stderr failure can replace the selected exit code at shutdown.
reader, writer = os.pipe()
os.close(reader)
try:
    broken = module.subprocess.run(
        invalid_path_result.args, stdout=module.subprocess.PIPE, stderr=writer,
        timeout=10, check=False,
    )
finally:
    os.close(writer)
if broken.returncode != 65 or broken.stdout:
    raise RuntimeError("a broken diagnostic pipe changed the validation result")
if os.path.lexists(invalid_data_home):
    raise RuntimeError("non-UTF-8 XDG rejection mutated the data path")


def path_state(path: pathlib.Path) -> tuple[object, ...]:
    if not os.path.lexists(path):
        return ("absent",)
    path_stat = path.lstat()
    if stat.S_ISLNK(path_stat.st_mode):
        return ("symlink", os.readlink(path))
    if stat.S_ISREG(path_stat.st_mode):
        return ("file", stat.S_IMODE(path_stat.st_mode), path.read_bytes())
    return ("other", stat.S_IFMT(path_stat.st_mode))


def launcher_state(data_home: pathlib.Path) -> tuple[tuple[object, ...], ...]:
    return (
        path_state(data_home / "applications" / module.DESKTOP_NAME),
        path_state(data_home / module.APP_ID / "launch"),
        path_state(data_home / "icons/hicolor/scalable/apps" / module.ICON_NAME),
    )


def assert_no_private_artifacts(data_home: pathlib.Path) -> None:
    directories = (
        data_home / "applications",
        data_home / module.APP_ID,
        data_home / "icons/hicolor/scalable/apps",
    )
    for directory in directories:
        if not directory.exists():
            continue
        for child in directory.iterdir():
            if (
                child.name.startswith(".install.")
                or child.name.startswith(".launch.")
                or child.name.endswith(".backup")
                or (
                    child.name.startswith(f".{module.APP_ID}.")
                    and child.name != module.DESKTOP_NAME
                )
            ):
                raise RuntimeError(f"private transaction artifact remained: {child}")


def fail_install_publication(
    data_home: pathlib.Path,
    launcher_target: pathlib.Path,
    icon_source: pathlib.Path,
    failure_step: int,
) -> None:
    original_replace = module.os.replace
    publication_count = 0
    injected_error = OSError(errno.EIO, "injected publication failure")

    def failing_replace(*args: object, **kwargs: object) -> None:
        nonlocal publication_count
        destination = args[1]
        if destination in {"launch", module.ICON_NAME, module.DESKTOP_NAME}:
            publication_count += 1
            if publication_count == failure_step:
                raise injected_error
        original_replace(*args, **kwargs)

    module.os.replace = failing_replace
    try:
        module.install_launcher(
            str(data_home), str(launcher_target), str(icon_source)
        )
    except OSError as error:
        if error is not injected_error:
            raise
    else:
        raise SystemExit(1)
    finally:
        module.os.replace = original_replace


for failure_step in (1, 2, 3):
    data_home = test_root / f"fresh-{failure_step}"
    state_before = launcher_state(data_home)
    fail_install_publication(data_home, new_target, new_icon, failure_step)
    if launcher_state(data_home) != state_before:
        raise RuntimeError(f"fresh install rollback mismatch at step {failure_step}")
    assert_no_private_artifacts(data_home)

for failure_step in (1, 2, 3):
    data_home = test_root / f"reinstall-{failure_step}"
    module.install_launcher(str(data_home), str(old_target), str(old_icon))
    state_before = launcher_state(data_home)
    fail_install_publication(data_home, new_target, new_icon, failure_step)
    if launcher_state(data_home) != state_before:
        raise RuntimeError(f"reinstall rollback mismatch at step {failure_step}")
    assert_no_private_artifacts(data_home)

for failure_step in (1, 2, 3):
    data_home = test_root / f"uninstall-{failure_step}"
    module.install_launcher(str(data_home), str(old_target), str(old_icon))
    state_before = launcher_state(data_home)
    original_unlink = module.os.unlink
    removal_count = [0]
    injected_error = OSError(errno.EIO, "injected removal failure")

    def failing_unlink(*args: object, **kwargs: object) -> None:
        target_name = args[0]
        if target_name in {module.DESKTOP_NAME, "launch", module.ICON_NAME}:
            removal_count[0] += 1
            if removal_count[0] == failure_step:
                raise injected_error
        original_unlink(*args, **kwargs)

    module.os.unlink = failing_unlink
    try:
        module.uninstall_launcher(str(data_home))
    except OSError as error:
        if error is not injected_error:
            raise
    else:
        raise SystemExit(1)
    finally:
        module.os.unlink = original_unlink
    if launcher_state(data_home) != state_before:
        raise RuntimeError(f"uninstall rollback mismatch at step {failure_step}")
    assert_no_private_artifacts(data_home)


# A refused mutation leaves the original and its backup on the same inode.
# Restoring it succeeds even if removing the extra name later fails.
for action in ("install", "uninstall"):
    data_home = test_root / f"surplus-backup-{action}"
    module.install_launcher(str(data_home), str(old_target), str(old_icon))
    state_before = launcher_state(data_home)
    icon = data_home / "icons/hicolor/scalable/apps" / module.ICON_NAME
    identity = icon.lstat()
    original_unlink = module.os.unlink
    removal_error = OSError(errno.EACCES, "injected icon removal failure")
    surplus_errors: list[OSError] = []

    def refuse_surplus(name: str, *, dir_fd: int | None = None) -> None:
        if action == "uninstall" and name == module.ICON_NAME:
            raise removal_error
        if name.endswith(".backup") and os.path.samestat(
            identity, os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        ):
            surplus_errors.append(OSError(errno.EACCES, "injected surplus cleanup failure", name))
            raise surplus_errors[-1]
        original_unlink(name, dir_fd=dir_fd)

    diagnostics = io.StringIO()
    module.os.unlink = refuse_surplus
    try:
        with contextlib.redirect_stderr(diagnostics):
            if action == "install":
                fail_install_publication(data_home, new_target, new_icon, 2)
            else:
                try:
                    module.uninstall_launcher(str(data_home))
                except OSError as error:
                    if error is not removal_error:
                        raise
                else:
                    raise RuntimeError("icon removal refusal was not observed")
    finally:
        module.os.unlink = original_unlink
    if launcher_state(data_home) != state_before or not os.path.samestat(identity, icon.lstat()):
        raise RuntimeError(f"{action} changed the previous launcher")
    if len(surplus_errors) != 1 or not os.path.samestat(
        identity, icon.with_name(surplus_errors[0].filename).lstat()
    ):
        raise RuntimeError(f"{action} did not retain the surplus backup after one attempt")
    if diagnostics.getvalue() != f"Warning: unable to confirm cleanup of the application icon backup: {surplus_errors[0]}.\n":
        raise RuntimeError(f"incorrect {action} backup warning: {diagnostics.getvalue()}")


# A lookup failure cannot tell whether restoring the icon consumed its backup.
for action in ("rollback", "install", "uninstall"):
    data_home = test_root / f"backup-lookup-{action}"
    module.install_launcher(str(data_home), str(old_target), str(old_icon))
    state_before = launcher_state(data_home)
    icon = data_home / "icons/hicolor/scalable/apps" / module.ICON_NAME
    icon_directory, original_icon = icon.parent.stat(), icon.lstat()
    original_stat = module.os.stat
    lookup_errors: list[OSError] = []

    def refuse_icon_backup_lookup(name, *, dir_fd=None, follow_symlinks=True):
        if dir_fd is not None and name.endswith(".backup") and os.path.samestat(
            os.fstat(dir_fd), icon_directory
        ):
            lookup_errors.append(OSError(errno.EACCES, "injected backup lookup failure", name))
            raise lookup_errors[-1]
        return original_stat(name, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    output, diagnostics = io.StringIO(), io.StringIO()
    with (
        patch.object(module.os, "stat", refuse_icon_backup_lookup),
        contextlib.redirect_stdout(output),
        contextlib.redirect_stderr(diagnostics),
    ):
        if action == "rollback":
            fail_install_publication(data_home, new_target, new_icon, 3)
        elif action == "install":
            module.install_launcher(str(data_home), str(new_target), str(new_icon))
        else:
            module.uninstall_launcher(str(data_home))
    if len(lookup_errors) != 1 or diagnostics.getvalue() != (
        f"Warning: unable to confirm cleanup of the application icon backup: {lookup_errors[0]}.\n"
    ):
        raise RuntimeError(f"incorrect {action} lookup warning: {diagnostics.getvalue()}")
    if action == "rollback":
        if output.getvalue() or launcher_state(data_home) != state_before:
            raise RuntimeError("backup lookup failure changed the rollback result")
        assert_no_private_artifacts(data_home)
        continue
    success, expected_icon = (
        ("Launcher installed: ", ("file", 0o644, new_icon.read_bytes()))
        if action == "install" else ("Launcher removed: ", ("absent",))
    )
    if not output.getvalue().startswith(success) or path_state(icon) != expected_icon:
        raise RuntimeError(f"backup lookup failure changed the committed {action}")
    backup = icon.with_name(lookup_errors[0].filename)
    if not os.path.samestat(original_icon, backup.lstat()) or path_state(backup) != state_before[2]:
        raise RuntimeError(f"committed {action} lost the old icon backup")


# A partial installation must only attempt to remove entries it backed up.
for missing in (module.DESKTOP_NAME, "launch", module.ICON_NAME):
    data_home = test_root / f"partial-removal-{missing}"
    module.install_launcher(str(data_home), str(old_target), str(old_icon))
    entries = (
        data_home / "applications" / module.DESKTOP_NAME,
        data_home / module.APP_ID / "launch",
        data_home / "icons/hicolor/scalable/apps" / module.ICON_NAME,
    )
    next(entry for entry in entries if entry.name == missing).unlink()
    attempted = []
    original_remove = module.unlink_known_file

    def track_removal(directory_fd: int, name: str, label: str) -> bool:
        attempted.append(name)
        return original_remove(directory_fd, name, label)

    module.unlink_known_file = track_removal
    try:
        module.uninstall_launcher(str(data_home))
    finally:
        module.unlink_known_file = original_remove
    if attempted != [entry.name for entry in entries if entry.name != missing]:
        raise RuntimeError(f"unexpected removal attempts for missing {missing}: {attempted}")
    if any(map(os.path.lexists, entries)):
        raise RuntimeError(f"partial cleanup left a component for missing {missing}")
    assert_no_private_artifacts(data_home)


# If removal and then restoration both fail, the remaining links can be
# the only copies. A later transaction must not sweep them as stale stages.
recovery_home = test_root / "failed-restoration"
module.install_launcher(str(recovery_home), str(old_target), str(old_icon))
originals = (
    recovery_home / "applications" / module.DESKTOP_NAME,
    recovery_home / module.APP_ID / "launch",
    recovery_home / "icons/hicolor/scalable/apps" / module.ICON_NAME,
)
saved = {leaf.name: (leaf, leaf.lstat(), path_state(leaf)) for leaf in originals}
backups: dict[str, pathlib.Path] = {}
primary = OSError(errno.EIO, "injected after final removal")
real_unlink = module.unlink_known_file
real_replace = module.os.replace


def interrupt_after_removal(directory_fd: int, name: str, label: str) -> bool:
    removed = real_unlink(directory_fd, name, label)
    if name == module.ICON_NAME and removed:
        raise primary
    return removed


def refuse_restore(source: str, target: str, **_kwargs: object) -> None:
    backups[target] = saved[target][0].with_name(source)
    raise OSError(errno.EIO, "injected restoration failure")


def check_recovery_copies() -> None:
    for name, copy in backups.items():
        _, identity, state = saved[name]
        if not os.path.lexists(copy) or not os.path.samestat(identity, copy.lstat()):
            raise RuntimeError(f"lost original launcher backup for {name}")
        if path_state(copy) != state:
            raise RuntimeError(f"changed original launcher backup for {name}")


diagnostics = io.StringIO()
module.unlink_known_file = interrupt_after_removal
module.os.replace = refuse_restore
try:
    with contextlib.redirect_stderr(diagnostics):
        module.uninstall_launcher(str(recovery_home))
except OSError as error:
    if error is not primary:
        raise
else:
    raise RuntimeError("final removal injection was not observed")
finally:
    module.os.replace = real_replace
    module.unlink_known_file = real_unlink
if list(backups) != list(reversed(saved)) or any(map(os.path.lexists, originals)):
    raise RuntimeError("rollback did not attempt all three removed leaves in reverse")
if diagnostics.getvalue().count("injected restoration failure") != 3:
    raise RuntimeError("missing rollback diagnostics")
if diagnostics.getvalue().count("unable to confirm rollback of the ") != 3:
    raise RuntimeError("missing rollback confirmation warnings")
check_recovery_copies()
module.uninstall_launcher(str(recovery_home))
check_recovery_copies()
module.install_launcher(str(recovery_home), str(new_target), str(new_icon))
check_recovery_copies()
module.uninstall_launcher(str(recovery_home))
check_recovery_copies()


# The restore may already have completed when its final check fails.
late_home = test_root / "late-restore-error"
module.install_launcher(str(late_home), str(old_target), str(old_icon))
late_state = launcher_state(late_home)
real_restore = module.restore_published_leaf


def restore_then_fail(directory_fd: int, name: str, backup: str) -> None:
    real_restore(directory_fd, name, backup)
    if name == module.ICON_NAME:
        raise OSError(errno.EIO, "injected after successful restore")


diagnostics = io.StringIO()
module.unlink_known_file = interrupt_after_removal
module.restore_published_leaf = restore_then_fail
try:
    with contextlib.redirect_stderr(diagnostics):
        module.uninstall_launcher(str(late_home))
except OSError as error:
    if error is not primary:
        raise
else:
    raise RuntimeError("expected the original removal failure")
finally:
    module.restore_published_leaf = real_restore
    module.unlink_known_file = real_unlink
if launcher_state(late_home) != late_state:
    raise RuntimeError("late restore error changed the previous launcher")
if "unable to confirm rollback of the application icon" not in diagnostics.getvalue():
    raise RuntimeError("late restore error was not described as an uncertain result")
assert_no_private_artifacts(late_home)


# Fail the last publication, then one restore and the cleanup of another
# entry. The original error must survive both warnings in that order.
def check_mixed_install(failed_name: str, failed_label: str) -> None:
    mixed_home = test_root / f"mixed-backup-errors-{failed_name}"
    module.install_launcher(str(mixed_home), str(old_target), str(old_icon))
    desktop = mixed_home / "applications" / module.DESKTOP_NAME
    icon = mixed_home / "icons/hicolor/scalable/apps" / module.ICON_NAME
    link = mixed_home / module.APP_ID / "launch"
    original = {leaf: (leaf.lstat(), path_state(leaf)) for leaf in (desktop, icon, link)}
    mixed_unlink = module.os.unlink
    restore_order: list[str] = []
    copies: dict[str, str] = {}
    restore_error = OSError(errno.EIO, "injected restore failure")
    cleanup_error = OSError(errno.EACCES, "injected desktop cleanup failure")

    def refuse_restore(directory_fd: int, name: str, backup: str) -> None:
        restore_order.append(name)
        copies[name] = backup
        if name == failed_name:
            raise restore_error
        real_restore(directory_fd, name, backup)

    def refuse_desktop_cleanup(name: str, *, dir_fd: int | None = None) -> None:
        if name == copies.get(module.DESKTOP_NAME):
            raise cleanup_error
        mixed_unlink(name, dir_fd=dir_fd)

    diagnostics = io.StringIO()
    with (
        patch.object(module, "restore_published_leaf", refuse_restore),
        patch.object(module.os, "unlink", refuse_desktop_cleanup),
        contextlib.redirect_stderr(diagnostics),
    ):
        fail_install_publication(mixed_home, new_target, new_icon, 3)
    if restore_order != [module.DESKTOP_NAME, module.ICON_NAME, "launch"]:
        raise RuntimeError(f"unexpected restore order: {restore_order}")
    if diagnostics.getvalue() != (
        f"Warning: unable to confirm rollback of the {failed_label}: {restore_error}.\n"
        f"Warning: unable to confirm cleanup of the desktop entry backup: {cleanup_error}.\n"
    ):
        raise RuntimeError(f"unexpected mixed warnings: {diagnostics.getvalue()}")
    for leaf, (identity, state) in original.items():
        backup = leaf.with_name(copies[leaf.name])
        if leaf == desktop or leaf.name == failed_name:
            if not os.path.samestat(identity, backup.lstat()) or path_state(backup) != state:
                raise RuntimeError(f"lost original copy of {leaf.name}")
        elif os.path.lexists(backup):
            raise RuntimeError(f"unexpected backup of {leaf.name}")
        if leaf.name != failed_name:
            if not os.path.samestat(identity, leaf.lstat()) or path_state(leaf) != state:
                raise RuntimeError(f"unexpected state after restoring {leaf.name}")
        elif leaf == icon:
            if icon.read_bytes() != new_icon.read_bytes():
                raise RuntimeError("unexpected icon after failed restore")
        elif os.readlink(link) != str(new_target):
            raise RuntimeError("unexpected link after failed restore")


check_mixed_install(module.ICON_NAME, "application icon")
check_mixed_install("launch", "launcher link")


def expect_interrupted_install(
    data_home: pathlib.Path,
    signal_number: int,
    install_call: object,
) -> None:
    state_before = launcher_state(data_home)
    module.install_shutdown_signal_handlers()
    try:
        install_call()
    except module.LauncherInterruptedError as error:
        if error.exit_status != 128 + signal_number:
            raise RuntimeError("incorrect interrupted-install status") from error
    else:
        raise RuntimeError("installer interruption was not propagated")
    if launcher_state(data_home) != state_before:
        raise RuntimeError("interrupted install did not restore its prior state")
    assert_no_private_artifacts(data_home)


module.shutil.which = lambda _name: None
# The first publication must still roll back when HUP was initially ignored.
signal.signal(signal.SIGHUP, signal.SIG_IGN)
for signal_number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    data_home = test_root / f"signal-publication-{signal_number}"
    original_replace = module.os.replace
    signal_injected = False

    def signal_after_publication(*args: object, **kwargs: object) -> None:
        global signal_injected
        original_replace(*args, **kwargs)
        if args[1] == "launch" and not signal_injected:
            signal_injected = True
            os.kill(os.getpid(), signal_number)

    module.os.replace = signal_after_publication
    try:
        expect_interrupted_install(
            data_home,
            signal_number,
            lambda: module.install_launcher(
                str(data_home), str(new_target), str(new_icon)
            ),
        )
    finally:
        module.os.replace = original_replace
    if not signal_injected:
        raise RuntimeError("publication signal was not injected")

# Resource names must be registered atomically even when the signal arrives
# after the allocating syscall but before its Python caller resumes.
data_home = test_root / "signal-post-open"
original_open = module.os.open
signal_injected = False


def signal_after_temporary_open(*args: object, **kwargs: object) -> int:
    global signal_injected
    descriptor = original_open(*args, **kwargs)
    flags = args[1]
    if flags & os.O_CREAT and flags & os.O_EXCL and not signal_injected:
        signal_injected = True
        os.kill(os.getpid(), signal.SIGTERM)
    return descriptor


module.os.open = signal_after_temporary_open
try:
    expect_interrupted_install(
        data_home,
        signal.SIGTERM,
        lambda: module.install_launcher(
            str(data_home), str(new_target), str(new_icon)
        ),
    )
finally:
    module.os.open = original_open
if not signal_injected:
    raise RuntimeError("post-open signal was not injected")

data_home = test_root / "signal-post-link"
module.install_shutdown_signal_handlers()
module.install_launcher(str(data_home), str(old_target), str(old_icon))
state_before = launcher_state(data_home)
original_link = module.os.link
signal_injected = False


def signal_after_backup_link(*args: object, **kwargs: object) -> None:
    global signal_injected
    original_link(*args, **kwargs)
    if not signal_injected:
        signal_injected = True
        os.kill(os.getpid(), signal.SIGTERM)


module.os.link = signal_after_backup_link
try:
    expect_interrupted_install(
        data_home,
        signal.SIGTERM,
        lambda: module.install_launcher(
            str(data_home), str(new_target), str(new_icon)
        ),
    )
finally:
    module.os.link = original_link
if not signal_injected:
    raise RuntimeError("post-link signal was not injected")
if launcher_state(data_home) != state_before:
    raise RuntimeError("post-link interruption changed the installed launcher")

# Popen itself is a registration boundary: an interruption after fork but
# before the process object returns must still kill and reap the validator.
validator = test_root / "blocking-validator.sh"
validator.write_text(
    "#!/usr/bin/env bash\n"
    "trap '' HUP INT TERM\n"
    "while :; do sleep 1; done\n",
    encoding="utf-8",
)
validator.chmod(0o755)
module.shutil.which = lambda _name: str(validator)
real_popen = module.subprocess.Popen
validator_processes = []


def signal_before_popen_returns(*args: object, **kwargs: object) -> object:
    process = real_popen(*args, **kwargs)
    validator_processes.append(process)
    os.kill(os.getpid(), signal.SIGTERM)
    return process


module.subprocess.Popen = signal_before_popen_returns
data_home = test_root / "signal-popen-registration"
try:
    expect_interrupted_install(
        data_home,
        signal.SIGTERM,
        lambda: module.install_launcher(
            str(data_home), str(new_target), str(new_icon)
        ),
    )
finally:
    module.subprocess.Popen = real_popen
if not validator_processes or any(
    process.poll() is None for process in validator_processes
):
    raise RuntimeError("interrupted validator was not reaped")

# A signal at the first bytecode of the validator's finally block must not
# escape before its already-forked child is killed, reaped, and disconnected.
validator_finally_source, validator_start_line = inspect.getsourcelines(
    module.validate_desktop_file
)
validator_finally_line = next(
    validator_start_line + index
    for index, line in enumerate(validator_finally_source)
    if line.strip() == "if process is not None:"
)
validator_processes = []
validator_finally_hit = False
original_select = module.PollSelector.select
validator_read_fault = False


def capture_validator(*args: object, **kwargs: object) -> object:
    process = real_popen(*args, **kwargs)
    validator_processes.append(process)
    return process


def force_validator_finally(*_args: object, **_kwargs: object) -> object:
    global validator_read_fault
    validator_read_fault = True
    raise RuntimeError("injected validator read failure")


def signal_at_validator_finally(
    frame: object, event: str, _argument: object
) -> object:
    global validator_finally_hit
    if (
        getattr(frame, "f_code", None) is module.validate_desktop_file.__code__
        and event == "line"
        and getattr(frame, "f_lineno", None) == validator_finally_line
        and not validator_finally_hit
    ):
        validator_finally_hit = True
        sys.settrace(None)
        os.kill(os.getpid(), signal.SIGHUP)
        os.kill(os.getpid(), signal.SIGTERM)
        return None
    return signal_at_validator_finally


module.subprocess.Popen = capture_validator
module.PollSelector.select = force_validator_finally
data_home = test_root / "signal-validator-finally"
sys.settrace(signal_at_validator_finally)
try:
    expect_interrupted_install(
        data_home,
        signal.SIGHUP,
        lambda: module.install_launcher(
            str(data_home), str(new_target), str(new_icon)
        ),
    )
finally:
    sys.settrace(None)
    module.PollSelector.select = original_select
    module.subprocess.Popen = real_popen
if not validator_read_fault or not validator_finally_hit:
    raise RuntimeError("validator capture failure or finally signal was not injected")
if not validator_processes or any(
    process.poll() is None for process in validator_processes
):
    raise RuntimeError("validator-finally interruption leaked its child")

# Final validation is the transaction commit point. A signal at the first
# cleanup bytecode may leave the complete new state, but never a subset or any
# private stage/backup artifact.
module.shutil.which = lambda _name: None
install_source, install_start_line = inspect.getsourcelines(module.install_launcher)
install_cleanup_line = next(
    install_start_line + index + 1
    for index, line in enumerate(install_source[:-1])
    if line.strip() == "finally:"
    and install_source[index + 1].strip() == "with defer_shutdown_interruptions():"
)
install_finally_hit = False


def signal_at_install_finally(
    frame: object, event: str, _argument: object
) -> object:
    global install_finally_hit
    if (
        getattr(frame, "f_code", None) is module.install_launcher.__code__
        and event == "line"
        and getattr(frame, "f_lineno", None) == install_cleanup_line
        and not install_finally_hit
    ):
        install_finally_hit = True
        sys.settrace(None)
        os.kill(os.getpid(), signal.SIGHUP)
        os.kill(os.getpid(), signal.SIGTERM)
        return None
    return signal_at_install_finally


data_home = test_root / "signal-install-finally"
module.install_shutdown_signal_handlers()
sys.settrace(signal_at_install_finally)
try:
    module.install_launcher(str(data_home), str(new_target), str(new_icon))
except module.LauncherInterruptedError as error:
    if error.exit_status != 128 + signal.SIGHUP:
        raise RuntimeError("install-finally did not preserve first signal") from error
else:
    raise RuntimeError("install-finally interruption was not propagated")
finally:
    sys.settrace(None)
if not install_finally_hit:
    raise RuntimeError("install-finally signal was not injected")
expected_installed_state = (
    ("file", 0o644, module.build_desktop_content(str(data_home))),
    ("symlink", str(new_target)),
    ("file", 0o644, new_icon.read_bytes()),
)
if launcher_state(data_home) != expected_installed_state:
    raise RuntimeError("install-finally interruption left a partial commit")
assert_no_private_artifacts(data_home)

uninstall_source, uninstall_start_line = inspect.getsourcelines(
    module.uninstall_launcher
)
uninstall_cleanup_line = next(
    uninstall_start_line + index + 1
    for index, line in enumerate(uninstall_source[:-1])
    if line.strip() == "finally:"
    and uninstall_source[index + 1].strip()
    == "with defer_shutdown_interruptions():"
)
uninstall_finally_hit = False


def signal_at_uninstall_finally(
    frame: object, event: str, _argument: object
) -> object:
    global uninstall_finally_hit
    if (
        getattr(frame, "f_code", None) is module.uninstall_launcher.__code__
        and event == "line"
        and getattr(frame, "f_lineno", None) == uninstall_cleanup_line
        and not uninstall_finally_hit
    ):
        uninstall_finally_hit = True
        sys.settrace(None)
        os.kill(os.getpid(), signal.SIGINT)
        os.kill(os.getpid(), signal.SIGTERM)
        return None
    return signal_at_uninstall_finally


module.install_shutdown_signal_handlers()
sys.settrace(signal_at_uninstall_finally)
try:
    module.uninstall_launcher(str(data_home))
except module.LauncherInterruptedError as error:
    if error.exit_status != 128 + signal.SIGINT:
        raise RuntimeError("uninstall-finally did not preserve first signal") from error
else:
    raise RuntimeError("uninstall-finally interruption was not propagated")
finally:
    sys.settrace(None)
if not uninstall_finally_hit:
    raise RuntimeError("uninstall-finally signal was not injected")
if launcher_state(data_home) != (("absent",), ("absent",), ("absent",)):
    raise RuntimeError("uninstall-finally interruption left a partial commit")
assert_no_private_artifacts(data_home)

# A signal recorded while main() prints a translated diagnostic must override
# that diagnostic status, and a later catchable signal must not replace it.
class FailingArguments:
    action = "uninstall"
    data_home = str(test_root / "signal-diagnostic")


class FailingParser:
    @staticmethod
    def parse_args() -> FailingArguments:
        return FailingArguments()


def fail_main_uninstall(_data_home: str) -> None:
    raise module.LauncherError("injected diagnostic failure")


def fail_main_io(_data_home: str) -> None:
    raise OSError(errno.EIO, "injected launcher I/O failure")


class SignalDuringDiagnostic(io.StringIO):
    injected = False

    def __init__(self, fail_write: bool) -> None:
        super().__init__()
        self.fail_write = fail_write

    def write(self, text: str) -> int:
        if not self.injected and text.startswith("Error: injected diagnostic failure"):
            self.injected = True
            os.kill(os.getpid(), signal.SIGHUP)
            os.kill(os.getpid(), signal.SIGTERM)
            if self.fail_write:
                raise BrokenPipeError()
        return super().write(text)


original_parser_builder = module.build_argument_parser
original_uninstall = module.uninstall_launcher
module.build_argument_parser = lambda: FailingParser()
module.uninstall_launcher = fail_main_uninstall
try:
    with io.StringIO() as output, contextlib.redirect_stdout(output), contextlib.redirect_stderr(None):
        if module.main() != 65 or output.getvalue():
            raise RuntimeError("missing stderr redirected the validation diagnostic")
    for fail_write in (False, True):
        with SignalDuringDiagnostic(fail_write) as sink, contextlib.redirect_stderr(sink):
            diagnostic_status = module.main()
            if not sink.injected:
                raise RuntimeError("diagnostic signal was not injected")
            if diagnostic_status != 128 + signal.SIGHUP:
                raise RuntimeError("diagnostic return masked or replaced the first signal")
            if not fail_write and sink.getvalue() != "Error: injected diagnostic failure.\n":
                raise RuntimeError("incomplete launcher diagnostic")
    module.uninstall_launcher = fail_main_io
    with contextlib.redirect_stdout(None), contextlib.redirect_stderr(io.StringIO()) as errors:
        if module.main() != 70 or "injected launcher I/O failure" not in errors.getvalue():
            raise RuntimeError("missing stdout masked a launcher I/O failure")
finally:
    module.build_argument_parser = original_parser_builder
    module.uninstall_launcher = original_uninstall

# After all work is complete, main switches to immediate delivery. A shim that
# sends the first signal immediately after that switch exercises the final
# call-to-return window without relying on version-specific opcode tracing.
class SuccessfulArguments:
    action = "uninstall"
    data_home = str(test_root / "signal-main-return")


class SuccessfulParser:
    @staticmethod
    def parse_args() -> SuccessfulArguments:
        return SuccessfulArguments()


immediate_delivery_hit = False
original_enable_immediate_delivery = module.enable_immediate_shutdown_delivery


def signal_after_immediate_delivery() -> None:
    global immediate_delivery_hit
    original_enable_immediate_delivery()
    immediate_delivery_hit = True
    os.kill(os.getpid(), signal.SIGTERM)


module.build_argument_parser = lambda: SuccessfulParser()
module.uninstall_launcher = lambda _data_home: None
module.enable_immediate_shutdown_delivery = signal_after_immediate_delivery
try:
    main_return_status = module.main()
finally:
    module.build_argument_parser = original_parser_builder
    module.uninstall_launcher = original_uninstall
    module.enable_immediate_shutdown_delivery = original_enable_immediate_delivery
if not immediate_delivery_hit:
    raise RuntimeError("immediate-delivery signal was not injected")
if main_return_status != 128 + signal.SIGTERM:
    raise RuntimeError("main final return window lost the shutdown signal")

# Observe both the SystemExit selected on main's return and the real process
# status after interpreter shutdown, when buffered output could still fail.
entrypoint_probe = """
import os
import pathlib
import runpy
import signal
import sys

sys.argv = sys.argv[1:]
helper_resolved = pathlib.Path(sys.argv[0]).resolve()
entrypoint_signal_hit = False


def signal_at_entrypoint_return(
    frame: object, event: str, return_value: object
) -> object:
    global entrypoint_signal_hit
    if (
        event == "return"
        and getattr(getattr(frame, "f_code", None), "co_name", None) == "main"
        and pathlib.Path(frame.f_code.co_filename).resolve() == helper_resolved
        and not entrypoint_signal_hit
    ):
        if return_value != 0:
            raise RuntimeError("absent launcher failed before the return signal")
        entrypoint_signal_hit = True
        sys.settrace(None)
        os.kill(os.getpid(), signal.SIGTERM)
        return None
    return signal_at_entrypoint_return


sys.settrace(signal_at_entrypoint_return)
try:
    runpy.run_path(str(helper_resolved), run_name="__main__")
except SystemExit as error:
    if not entrypoint_signal_hit:
        raise RuntimeError("entrypoint return signal was not injected")
    if error.code != 128 + signal.SIGTERM:
        raise RuntimeError("entrypoint return lost the shutdown signal")
    raise
else:
    raise RuntimeError("launcher entrypoint did not terminate with SystemExit")
"""


def check_launcher_reports(home: pathlib.Path, output: int) -> None:
    def check(command: list[str], expected: str, status: int = 0) -> None:
        result = module.subprocess.run(
            command, stdout=output, stderr=module.subprocess.PIPE,
            env={**os.environ, "XDG_DATA_HOME": str(home),
                 "PATH": str(report_bin) + os.pathsep + os.environ["PATH"]},
            timeout=15, check=False,
        )
        if result.returncode != status or result.stderr:
            raise RuntimeError(
                f"{home.name} expected status {status} and quiet stderr, got "
                f"{result.returncode} and {len(result.stderr)} diagnostic bytes"
            )
        if output == module.subprocess.PIPE and result.stdout != os.fsencode(expected):
            raise RuntimeError("launcher report changed on a working stdout")

    python = [sys.executable, "-I", "-B"]
    uninstall = [helper_path, "uninstall", "--data-home", str(home)]
    desktop = home / "applications" / module.DESKTOP_NAME
    icon = home / "icons/hicolor/scalable/apps" / module.ICON_NAME
    absent = f"No launcher is installed at: {desktop}\n"
    for options in ([], ["-u"]):
        check([*python, *options, *uninstall], absent)
        check([*python, *options, "-c", entrypoint_probe, *uninstall], absent, 143)
    if output == module.subprocess.PIPE:
        check(["/usr/bin/bash", "-c", 'exec 1>&-; exec "$@"', "close-stdout",
               *python, *uninstall], "")
    wrapper = pathlib.Path(helper_path).with_name("install-gui.sh")
    check(["/usr/bin/bash", str(wrapper), "uninstall"], absent)
    if os.path.lexists(home):
        raise RuntimeError("an absent launcher report created the data home")

    check(
        [*python, helper_path, "install", "--data-home", str(home),
         "--launcher-target", str(new_target), "--icon-source", str(new_icon)],
        f"Launcher installed: {desktop}\nLauncher target:    {new_target}\n"
        f"Application icon:   {icon}\n"
        "Reinstall the launcher if the project directory is moved.\n",
    )
    if launcher_state(home) != (
        ("file", 0o644, module.build_desktop_content(str(home))),
        ("symlink", str(new_target)),
        ("file", 0o644, new_icon.read_bytes()),
    ):
        raise RuntimeError("launcher report left an incomplete installation")
    assert_no_private_artifacts(home)
    check([*python, *uninstall], f"Launcher removed: {desktop}\n")
    if launcher_state(home) != (("absent",),) * 3:
        raise RuntimeError("launcher report left an incomplete removal")
    assert_no_private_artifacts(home)
    check([*python, *uninstall], absent)


# A known validator avoids optional-tool diagnostics in the stderr oracle.
report_bin = test_root / "report-bin"
report_bin.mkdir(mode=0o700)
write_executable(report_bin / "desktop-file-validate", "successful validator")
check_launcher_reports(test_root / "stdout-captured", module.subprocess.PIPE)
reader, writer = os.pipe()
os.close(reader)
try:
    check_launcher_reports(test_root / "stdout-broken", writer)
finally:
    os.close(writer)

# Descriptor-close diagnostics are secondary to the transaction error.
module.shutil.which = lambda _name: None
data_home = test_root / "close-failure"
module.install_shutdown_signal_handlers()
original_close = module.os.close
close_failure_enabled = False
close_failure_injected = False


def failing_close(descriptor: int) -> None:
    global close_failure_injected
    original_close(descriptor)
    if close_failure_enabled and not close_failure_injected:
        close_failure_injected = True
        raise OSError(errno.EIO, "injected close failure")


def fail_after_anchor() -> None:
    global close_failure_enabled
    close_failure_enabled = True
    raise module.LauncherError("primary anchored failure")


module.os.close = failing_close
try:
    module.install_launcher(
        str(data_home),
        str(new_target),
        str(new_icon),
        after_anchor=fail_after_anchor,
    )
except module.LauncherError as error:
    if str(error) != "primary anchored failure":
        raise RuntimeError("descriptor close masked the primary failure") from error
else:
    raise RuntimeError("primary anchored failure was not propagated")
finally:
    module.os.close = original_close
if not close_failure_injected:
    raise RuntimeError("descriptor-close failure was not injected")
PYTHON_TRANSACTION_ROLLBACKS
}

test_installer_directory_descriptor_ownership() {
    python3 -I -B - "${PROJECT_DIR}/src/private-launcher-manager.py" "${TEST_ROOT}" <<'PY_DIRECTORY_OWNERSHIP'
import errno
import importlib.util
import io
import os
from pathlib import Path
import sys
from unittest import mock

spec = importlib.util.spec_from_file_location("launcher_ownership", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
root = Path(sys.argv[2])
(root / "owned-branch").mkdir(mode=0o700)
real_open, real_dup, real_close = os.open, os.dup, os.close
def register(fd):
    owned.append(fd)
    return fd


def closing(fd):
    attempts.append(fd)
    real_close(fd)
    if len(attempts) == 1:
        raise first
    raise OSError(errno.EBADF, "secondary close failure")


closed_stderr = io.StringIO()
closed_stderr.close()
anchor = real_open(root, os.O_DIRECTORY)
try:
    for operation in ("root", "branch", "absent"):
        owned, attempts = [], []
        first = OSError(errno.EIO, "post-close failure")

        try:
            with (mock.patch.object(os, "open", side_effect=lambda *a, **k: register(real_open(*a, **k))),
                  mock.patch.object(os, "dup", side_effect=lambda fd: register(real_dup(fd))),
                  mock.patch.object(os, "close", side_effect=closing),
                  mock.patch.object(sys, "stderr", closed_stderr)):
                if operation == "root":
                    module.open_data_home(str(root), create=False)
                else:
                    component = "owned-branch" if operation == "branch" else "absent"
                    module.open_directory_branch(anchor, str(root), (component,), create=False)
        except OSError as error:
            if error is not first or sorted(attempts) != sorted(owned):
                raise AssertionError("directory transfer lost ownership or primary failure") from error
        else:
            raise AssertionError("close failure was discarded")
        finally:
            for fd in set(owned) - set(attempts):
                real_close(fd)
        os.fstat(anchor)

    child = root / "owned-branch"
    original_stat = os.fstat
    for fault in ("child-stat", "unsafe-child"):
        child.chmod(0o777 if fault == "unsafe-child" else 0o700)
        owned, attempts = [], []
        stat_error = OSError(errno.EACCES, "child stat failure")
        first = OSError(errno.EIO, "post-close failure")

        def inspect(fd):
            if fault == "child-stat" and fd in owned:
                raise stat_error
            return original_stat(fd)

        try:
            with (mock.patch.object(os, "open", side_effect=lambda *a, **k: register(real_open(*a, **k))),
                  mock.patch.object(os, "fstat", side_effect=inspect),
                  mock.patch.object(os, "close", side_effect=closing),
                  mock.patch.object(sys, "stderr", closed_stderr)):
                module.open_child_directory(anchor, child.name, str(child), create=False)
        except (OSError, module.LauncherError) as error:
            preserved = error is stat_error if fault == "child-stat" else isinstance(error, module.LauncherError)
            if not preserved or len(owned) != 1 or attempts != owned:
                raise AssertionError("failed child inspection lost ownership or primary failure") from error
        else:
            raise AssertionError("invalid directory passed inspection")
        finally:
            for fd in set(owned) - set(attempts):
                real_close(fd)
        os.fstat(anchor)
    child.chmod(0o700)

    # Staging inspection owns the child as soon as open returns. Measure its
    # release before rescuing an unclosed descriptor in the test fixture.
    real_fstat = os.fstat
    for fault in ("child", "parent", "list"):
        for fail_close in (False, True):
            stage = root / f"stage-{fault}-{fail_close}"
            stage.mkdir(mode=0o700)
            witness = stage / "keep"
            witness.write_bytes(b"keep")
            owned, attempts = [], []
            primary = OSError(errno.ESTALE, "injected staging inspection error")

            def inspect_staging(fd):
                if (fault == "child" and fd in owned) or (fault == "parent" and fd == anchor):
                    raise primary
                return real_fstat(fd)

            def list_staging(fd):
                if fault == "list" and fd in owned:
                    raise primary
                raise AssertionError("reached enumeration after stat injection")

            def close_staging(fd):
                attempts.append(fd)
                real_close(fd)
                if fail_close:
                    raise OSError(errno.EIO, "injected late close")

            try:
                with (mock.patch.object(os, "open", side_effect=lambda *a, **k: register(real_open(*a, **k))),
                      mock.patch.object(os, "fstat", side_effect=inspect_staging),
                      mock.patch.object(os, "close", side_effect=close_staging),
                      mock.patch.object(os, "listdir", side_effect=list_staging),
                      mock.patch.object(sys, "stderr", closed_stderr)):
                    try:
                        module.remove_launcher_staging_directory(anchor, stage.name)
                    except OSError as error:
                        if error is not primary:
                            raise AssertionError("staging cleanup lost the first failure") from error
                    else:
                        raise AssertionError("staging inspection fault was not reached")
                if len(owned) != 1 or attempts != owned or witness.read_bytes() != b"keep":
                    raise AssertionError(f"staging ownership failed: {fault} / {fail_close}")
                real_fstat(anchor)
            finally:
                for fd in set(owned) - set(attempts):
                    real_close(fd)

    # Fail only the close of the inspected inode, never a borrowed anchor or
    # an intermediate directory released while walking the path.
    asset = root / "oversized-icon"
    with asset.open("xb") as stream:
        stream.truncate(module.MAX_ASSET_BYTES + 1)
    asset.chmod(0o600)
    target = root / "executable-target"
    target.write_bytes(b"fixture")
    target.chmod(0o700)
    mismatches = []

    def check_inspection(path, operation, expected):
        inspected = path.stat()
        closed = []
        late = OSError(errno.EIO, "injected inspection close failure")

        def close_inspected(fd):
            if fd == anchor:
                raise AssertionError("borrowed anchor was closed")
            # A second fstat would raise EBADF, which best-effort cleanup can absorb.
            if fd in closed:
                raise AssertionError("retried close of the inspected descriptor")
            selected = os.path.samestat(real_fstat(fd), inspected)
            real_close(fd)
            if selected:
                closed.append(fd)
                raise late

        with (mock.patch.object(os, "close", side_effect=close_inspected),
              mock.patch.object(sys, "stderr", closed_stderr)):
            try:
                operation()
            except module.LauncherError as error:
                if type(error) is not module.LauncherError or str(error) != expected:
                    raise
            except KeyboardInterrupt as error:
                if error is not expected:
                    raise
            except OSError as error:
                if error is not late:
                    raise
                if expected is not None:
                    mismatches.append(expected)
            else:
                raise AssertionError("inspection accepted a failed close")
        if len(closed) != 1 or not os.path.samestat(real_fstat(anchor), root.stat()):
            raise AssertionError("inspection close not injected exactly once or anchor lost")

    check_inspection(asset, lambda: module.read_icon_content(str(asset)),
                     "icon source exceeds the one-MiB safety limit")
    check_inspection(asset, lambda: module.open_launcher_target(str(asset)),
                     f"launcher target is not a regular executable file: {asset}")
    interruption = KeyboardInterrupt("injected target inspection interruption")
    with mock.patch.object(os, "fstat", side_effect=interruption):
        check_inspection(target, lambda: module.open_launcher_target(str(target)), interruption)
    check_inspection(target, lambda: module.validate_launcher_target_identity(str(target), anchor),
                     f"launcher target changed during the transaction: {target}")
    check_inspection(child, lambda: module.validate_data_home_path_identity(str(child), anchor),
                     "XDG data home changed during the launcher transaction")
    for previous, change in ((None, "appeared"), (anchor, "changed")):
        check_inspection(child, lambda: module.validate_directory_branch_identity(
            anchor, str(root), (child.name,), previous
        ), f"managed launcher directory {change} during the transaction: {child.name}")
    # Without a primary failure the close error itself must escape.
    check_inspection(root, lambda: module.validate_data_home_path_identity(str(root), anchor), None)
    check_inspection(target, lambda: module.read_icon_content(str(target)), None)
    if mismatches:
        raise AssertionError(f"late close displaced validation failures: {mismatches}")
finally:
    real_close(anchor)
PY_DIRECTORY_OWNERSHIP
}

test_validator_descendant_quiescence() {
    python3 -I -B - "${PROJECT_DIR}/src/private-launcher-manager.py" "${TEST_ROOT}" <<'PY_VALIDATOR_DESCENDANTS'
import ctypes
import importlib.util
import os
from pathlib import Path
import signal
import sys
import time
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location("launcher_descendants", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(36, 1, 0, 0, 0) != 0:
    raise OSError(ctypes.get_errno(), "unable to adopt validator fixture descendants")
root = Path(sys.argv[2]) / "validator-descendants"
root.mkdir(mode=0o700)
applications = root / "applications"
applications.mkdir(mode=0o700)
(applications / "candidate.desktop").write_text("[Desktop Entry]\nType=Application\nName=Fixture\nExec=true\n")
validator = root / "desktop-file-validate"
validator.write_text('''#!/usr/bin/python3
import ctypes, os, threading, time
from pathlib import Path
child = os.fork()
if child:
    while not os.path.exists(os.environ["VALIDATOR_CHILD_MARKER"]):
        time.sleep(0.01)
    os._exit(0)
mode = os.environ["VALIDATOR_CHILD_MODE"]
if mode in ("new-group", "thread"):
    os.setpgid(0, 0)
if mode in ("closed-output", "new-group", "thread"):
    os.close(1)
    os.close(2)
def hold_directory():
    marker = Path(os.environ["VALIDATOR_CHILD_MARKER"])
    if mode == "thread":
        deadline = time.monotonic() + 2
        while Path("/proc/self/stat").read_text().rsplit(") ", 1)[1].split()[0] != "Z":
            if time.monotonic() >= deadline:
                os._exit(90)
            time.sleep(0.001)
        marker.with_suffix(".tid").write_text(str(threading.get_native_id()))
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(str(os.getpid()))
    temporary.replace(marker)
    time.sleep(30)
if mode == "thread":
    threading.Thread(target=hold_directory).start()
    ctypes.CDLL(None).pthread_exit(None)
else:
    hold_directory()
''')
validator.chmod(0o700)
module.shutil.which = lambda _name: str(validator)
real_select = module.PollSelector.select
application_fd = os.open(applications, os.O_RDONLY | os.O_DIRECTORY)

def live(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
    except FileNotFoundError:
        return False
    return fields[0] not in {"Z", "X"}

try:
    for mode in ("timeout", "signal", "closed-output", "new-group", "thread"):
        marker = root / (mode + ".pid")
        os.environ["VALIDATOR_CHILD_MARKER"] = str(marker)
        os.environ["VALIDATOR_CHILD_MODE"] = mode
        module.install_shutdown_signal_handlers()
        child = 0
        descendant_reaped = False
        interrupted = False
        deadline_advanced = False

        def observe_child(*args):
            global child, interrupted, deadline_advanced
            if not child:
                # Admission is a separate, bounded condition. A cold Python
                # start must not consume the simulated timeout or skip TERM.
                while time.monotonic() - started < 2:
                    if marker.exists():
                        break
                    time.sleep(0.01)
                else:
                    raise AssertionError(f"validator {mode} missed the admission deadline")
                child = int(marker.read_text())
                owner = child
                if mode == "thread":
                    owner = int(marker.with_suffix(".tid").read_text())
                    if owner == child or live(child) or not live(owner):
                        raise AssertionError("validator sibling was not alive after leader exit")
                    os.stat(f"/proc/{child}/task/{owner}")
                inherited = os.stat(f"/proc/{owner}/fd/{application_fd}")
                if not os.path.samestat(inherited, os.fstat(application_fd)):
                    raise AssertionError(f"validator {mode} inherited the wrong directory")
                if mode in ("new-group", "thread") and (os.getpgid(child) != child or os.getsid(child) == child):
                    raise AssertionError("validator child did not change groups inside the session")
                if mode == "signal":
                    interrupted = True
                    os.kill(os.getpid(), signal.SIGTERM)
            result = real_select(*args)
            if mode == "timeout" and not deadline_advanced:
                if result:
                    raise AssertionError("validator timeout fixture did not hold the pipe open")
                deadline_advanced = True
                module.time = SimpleNamespace(
                    monotonic=lambda: time.monotonic() + module.VALIDATOR_TIMEOUT_SECONDS,
                    sleep=time.sleep,
                )
            return result

        module.PollSelector.select = observe_child
        started = time.monotonic()
        try:
            try:
                module.validate_desktop_file(application_fd, "candidate.desktop")
            except module.TemporaryLauncherError as error:
                if (mode != "timeout" or not deadline_advanced
                        or str(error) != "desktop-file-validate exceeded the ten-second safety limit"):
                    raise
            except module.LauncherInterruptedError as error:
                if mode != "signal" or not interrupted or error.exit_status != 143:
                    raise
            else:
                if mode not in ("closed-output", "new-group", "thread"):
                    raise AssertionError("validator did not report its bounded interruption")
            if time.monotonic() - started > 3:
                raise AssertionError("validator descendant cleanup exceeded its bound")
            if not child or child != int(marker.read_text()):
                raise AssertionError(f"validator {mode} child was not observed before cleanup")
            if live(child) or (mode == "thread" and live(int(marker.with_suffix(".tid").read_text()))):
                raise AssertionError(f"validator {mode} left its descendant alive with inherited directory FD")
            # A stopped adopted child can retain a procfs entry whose FD view
            # returns EACCES until reaping. Authenticate its wait ownership
            # without consuming it, then reap before checking descriptor absence.
            observation = os.waitid(os.P_PID, child, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if observation is None or observation.si_pid != child:
                raise AssertionError("stopped validator descendant is not an exited owned child")
            reaped_pid, wait_status = os.waitpid(child, os.WNOHANG)
            if reaped_pid != child:
                raise AssertionError("stopped validator descendant was not reaped")
            descendant_reaped = True
            if not os.WIFSIGNALED(wait_status) or os.WTERMSIG(wait_status) != signal.SIGKILL:
                raise AssertionError(f"validator {mode} ended without the expected group cleanup")
            try:
                os.stat(f"/proc/{child}/fd/{application_fd}")
            except FileNotFoundError:
                pass
            else:
                raise AssertionError("stopped validator descendant retained its directory FD")
        finally:
            module.time = time
            module.PollSelector.select = real_select
            if marker.exists() and not descendant_reaped:
                child = int(marker.read_text())
                try:
                    observation = os.waitid(os.P_PID, child, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    if observation is None:
                        os.kill(child, signal.SIGKILL)
                    os.waitpid(child, 0)
                except (ProcessLookupError, ChildProcessError):
                    pass
finally:
    os.close(application_fd)
PY_VALIDATOR_DESCENDANTS
}

# A cancellation status cannot establish what an unavailable log contained.
assert_installer_signal_log() {
    local log=$1 forbidden=$2 label=$3

    [[ -f ${log} && ! -L ${log} && -r ${log} ]] \
        || test_error "${label}: cannot verify the installer signal log."
    assert_file_not_contains "${log}" "${forbidden}" "${label}"
    assert_file_not_contains "${log}" 'launcher helper returned status' "${label}"
    assert_file_not_contains "${log}" 'Check the launcher files before retrying.' "${label}"
}

test_installer_signal_supervision() {
    local data_home decoy_pid decoy_survived=false index installer_source_copy
    local launcher_pid launcher_status registration_status=0 signal_log signal_name
    local stale_status=0 waiting_status=0 identity_status=0
    local python_shim_bin real_python shim_pid validator_bin validator_pid validator_started
    local -a signal_names=(HUP INT TERM)
    local -a signal_statuses=(129 130 143)

    # Even wait -f can retain the stop status if Bash launched a monitored
    # job. Check how it starts as well as the resumed helper's real status.
    python3 -I -B - "${COPIED_PROJECT}/install-gui.sh" "${TEST_ROOT}" <<'PY_STOPPED_HELPER'
from contextlib import suppress
from pathlib import Path
import os
import select
import signal
import subprocess
import sys
import tempfile
import time

# A helper exit code alone says nothing about a signal to the wrapper.
with tempfile.TemporaryDirectory(dir=sys.argv[2]) as work:
    root = Path(work).resolve(strict=True)
    (root / "install-gui.sh").write_bytes(Path(sys.argv[1]).read_bytes())
    (root / "download-video-gui.sh").touch(mode=0o700)
    (root / "private-launcher-manager.py").write_text(
        "import os, signal, sys\n"
        "if sys.argv[1] != os.environ['ACTION']: sys.exit(80)\n"
        "if os.environ['STATUS'] == 'kill': signal.raise_signal(signal.SIGKILL)\n"
        "if os.environ['NOTE']: print('helper note', file=sys.stderr)\n"
        "sys.exit(int(os.environ['STATUS']))\n",
        encoding="utf-8",
    )
    for action in ("install", "uninstall"):
        for code in (0, 65, 70, 75, 129, 130, 137, 143):
            summary = b""
            if code in (129, 130, 137, 143):
                summary = (f"Error: launcher helper returned status {code}. "
                           "Check the launcher files before retrying.\n").encode()
            for mode in ("quiet", "note", "closed"):
                command = ["bash", "./install-gui.sh", action]
                expected = summary
                if mode == "note":
                    expected = b"helper note\n" + summary
                if mode == "closed":
                    command = ["bash", "-c", 'exec 2>&-; exec "$@"', "closed", *command]
                    expected = b""
                result = subprocess.run(
                    command, cwd=work, capture_output=True, timeout=10, check=False,
                    env=dict(os.environ, XDG_DATA_HOME=work, ACTION=action, STATUS=str(code),
                             NOTE="yes" if mode == "note" else ""),
                )
                if (result.returncode, result.stdout, result.stderr) != (int(code != 0), b"", expected):
                    raise RuntimeError(("helper status", action, code, mode, result))

    # Bash can add its own termination notice. Require the wrapper's
    # advice exactly once even when the helper could not run cleanup.
    # The expected output fits in one page. Leave both pipes bounded until
    # exit so a looping wait builtin cannot flood the test runner's memory.
    with subprocess.Popen(
        ["bash", "./install-gui.sh", "uninstall"], cwd=work,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, pipesize=4096,
        env=dict(os.environ, LC_ALL="C", XDG_DATA_HOME=work, ACTION="uninstall", STATUS="kill", NOTE=""),
    ) as wrapper:
        try:
            wrapper.wait(timeout=10)
        except subprocess.TimeoutExpired as error:
            wrapper.kill()
            output, errors = wrapper.communicate(timeout=1)
            raise RuntimeError(("terminated helper timeout", output, errors)) from error
        output, errors = wrapper.communicate(timeout=1)
    advice = b"Error: launcher helper returned status 137. Check the launcher files before retrying."
    if wrapper.returncode != 1 or output or errors.splitlines().count(advice) != 1 or b"wait_for:" in errors:
        raise RuntimeError(("terminated helper", wrapper.returncode, output, errors))

    # Exercise interrupted and missing waits without starting a helper.
    before, after = (root / "install-gui.sh").read_text(encoding="utf-8").split(
        '    python3 -I -B "${PRIVATE_LAUNCHER_HELPER}" "$@" &\n    INSTALLER_HELPER_PID=$!')
    # Inject on either side of the handoff, before the deferred cancellation check.
    handoff = "    INSTALLER_HELPER_PHASE=waiting\n"
    registered, waiting = after[:after.index('\nmain "$@"')].split(handoff)
    actor = before + r'''    if [[ $scenario == starting ]]; then request_installer_shutdown HUP 129; fi
    INSTALLER_HELPER_PID=900001''' + registered + handoff + r'''    if [[ $scenario == waiting ]]; then
        request_installer_shutdown HUP 129
        ((stops == 1)) || exit 84
    fi
    if [[ $scenario == nested-* ]]; then
        # A trap can interrupt the first handler on either side of its guard.
        local nested=false
        declare -ft request_installer_shutdown
        trap 'if [[ ${FUNCNAME[0]-} == request_installer_shutdown && $nested == false &&
                    ($scenario == nested-entry || $BASH_COMMAND == INSTALLER_REQUESTED_EXIT_STATUS=*) ]]; then
            nested=true
            request_installer_shutdown TERM 143
            [[ -z $INSTALLER_REQUESTED_EXIT_STATUS && $stops == 0 ]] || exit 89
        fi' DEBUG
        request_installer_shutdown HUP 129
        trap - DEBUG
        [[ $nested == true ]] || exit 87
    fi
    if [[ $scenario == starting || $scenario == waiting ]]; then request_installer_shutdown TERM 143; fi
''' + waiting + r'''
terminate_installer_helper_if_child() {
    [[ $INSTALLER_HELPER_PHASE == waiting && $INSTALLER_HELPER_PID == 900001 ]] || exit 85
    ((++stops))
}
installer_stderr() { printf '%s %s\n' "$scenario" "$@" >&2; }
wait() {
    [[ $# == 3 && $1 == -p && $3 == 900001 && $INSTALLER_HELPER_PHASE == waiting ]] || exit 81
    ((++calls))
    case $scenario:$calls in
        collected:1) printf -v "$2" '%s' "$3"; return 127 ;;
        missing:1) return 127 ;;
        interrupted:1) INSTALLER_REQUESTED_EXIT_STATUS=143; return 143 ;;
        starting:1 | waiting:1 | nested-*:1) ((stops == 1)) || exit 86; printf -v "$2" '%s' "$3"; return 143 ;;
        interrupted:2) printf -v "$2" '%s' "$3"; return 137 ;;
        *) exit 82 ;;
    esac
}
# Check the initial state before resetting it for each simulated launch.
[[ -v INSTALLER_REQUESTED_EXIT_STATUS && -z $INSTALLER_REQUESTED_EXIT_STATUS ]] || exit 88
for scenario in collected missing interrupted starting waiting nested-entry nested-write; do
    calls=0 stops=0 status=0 INSTALLER_REQUESTED_EXIT_STATUS='' INSTALLER_DEFERRED_SIGNAL=''
    run_private_launcher_helper uninstall || status=$?
    [[ -z $INSTALLER_HELPER_PID && $INSTALLER_HELPER_PHASE == idle ]] || exit 83
    printf '%s %s %s %s\n' "$scenario" "$calls" "$status" "$stops"
done
'''
    result = subprocess.run(["bash", "-s"], cwd=work, input=actor.encode("utf-8"), capture_output=True, timeout=5)
    if (result.returncode, result.stdout, result.stderr) != (
            0, b"collected 1 1 0\nmissing 1 1 0\ninterrupted 2 143 0\nstarting 1 129 1\nwaiting 1 129 1\n"
            b"nested-entry 1 129 1\nnested-write 1 129 1\n",
            b"missing Error: unable to collect the launcher helper status.\n"):
        raise RuntimeError(("helper collection", result))

# The helper cannot exit successfully until the controller resumes it.
helper = """
import os, signal, sys
if sys.argv[1:] != ['uninstall', '--data-home', os.getcwd()]:
    sys.exit(80)
signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCONT})
print(os.getpid(), flush=True)
if signal.sigtimedwait({signal.SIGCONT}, 8) is None:
    sys.exit(81)
print('resumed', flush=True)
"""
actor = r'''
[[ $- == *m* ]] || exit 82
wait() {
    local rc=0
    printf 'waiting %s\n' "${!#}"
    builtin wait "$@" || rc=$?
    printf 'wait %s %s\n' "${completed_pid:-missing}" "$rc"
    # The fixture still owns a stopped job if the wrapper returns early.
    if ((rc != 0)); then
        local cleanup_rc=0
        builtin wait -f "$INSTALLER_HELPER_PID" || cleanup_rc=$?
        printf 'cleanup wait %s\n' "$cleanup_rc"
    fi
    if [[ $- == *m* || $# != 3 || $1 != -p || $2 != completed_pid || $3 != "$INSTALLER_HELPER_PID" ]]; then
        exit 83
    fi
    return "$rc"
}
source ./install-gui.sh uninstall
[[ $- == *m* ]] || exit 84
printf 'restored\n'
'''
with tempfile.TemporaryDirectory(dir=sys.argv[2]) as work:
    root = Path(work).resolve(strict=True)
    (root / "install-gui.sh").write_bytes(Path(sys.argv[1]).read_bytes())
    (root / "private-launcher-manager.py").write_text(helper, encoding="utf-8")
    env = dict(os.environ, SHELLOPTS="monitor", XDG_DATA_HOME=str(root))
    with subprocess.Popen(["bash", "-c", actor], cwd=work, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, start_new_session=True) as wrapper:
        try:
            ready = []
            for _ in range(2):
                if not select.select([wrapper.stdout], [], [], 5)[0]:
                    raise RuntimeError("helper or wait readiness missing")
                ready.append(wrapper.stdout.readline())
            line, wait_line = sorted(ready)
            pid = int(line)
            if wait_line != f"waiting {pid}\n".encode("ascii"):
                raise RuntimeError("helper PID mismatch")
            stat = Path(f"/proc/{pid}/stat")
            descriptor = os.pidfd_open(pid)
            try:
                if int(stat.read_bytes().rsplit(b") ", 1)[1].split()[1]) != wrapper.pid:
                    raise RuntimeError("unexpected launcher parent")
                # The wrapper leads a new session. A monitored job would
                # lead its own group even if monitor were disabled later.
                if os.getpgid(pid) != wrapper.pid:
                    raise RuntimeError("launcher started with job control enabled")
                signal.pidfd_send_signal(descriptor, signal.SIGSTOP)
                try:
                    deadline = time.monotonic() + 3
                    while stat.read_bytes().rsplit(b") ", 1)[1].split()[0] != b"T":
                        if time.monotonic() >= deadline:
                            raise RuntimeError("helper never stopped")
                        time.sleep(0.005)
                    early = bool(select.select([wrapper.stdout], [], [], 0.25)[0])
                finally:
                    try:
                        signal.pidfd_send_signal(descriptor, signal.SIGCONT)
                    except OSError:
                        # A stopped helper cannot run its own timeout.
                        with suppress(OSError):
                            signal.pidfd_send_signal(descriptor, signal.SIGKILL)
                        raise
            finally:
                os.close(descriptor)
            output, errors = wrapper.communicate(timeout=5)
            expected = f"resumed\nwait {pid} 0\nrestored\n".encode("ascii")
            if early or wrapper.returncode or output != expected or stat.exists():
                raise RuntimeError(("unexpected launcher wait or return", early, output, errors, wrapper.returncode))
        finally:
            if wrapper.poll() is None:
                # Let the wrapper retire its own helper even if observation
                # failed before its pidfd was available. The helper also
                # bounds its own wait for CONT to eight seconds.
                wrapper.terminate()
                try:
                    wrapper.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    wrapper.kill()
                    wrapper.wait()
PY_STOPPED_HELPER

    # A PID retained across a completed wait must never authorize signaling a
    # same-UID process that is not a direct child of the installer wrapper.
    installer_source_copy="${TEST_ROOT}/install-gui-source-only.sh"
    sed '$d' "${COPIED_PROJECT}/install-gui.sh" >"${installer_source_copy}"
    chmod 0600 -- "${installer_source_copy}"
    sleep 30 &
    decoy_pid=$!
    # shellcheck disable=SC2016 # Variables belong to the nested source probe.
    bash -c '
        set -euo pipefail
        source "$1"
        INSTALLER_HELPER_PHASE=starting
        request_installer_shutdown TERM 143
        [[ ${INSTALLER_DEFERRED_SIGNAL} == TERM ]] || exit 98
        INSTALLER_HELPER_PID=$2
        INSTALLER_HELPER_PHASE=waiting
        probes=0 result=0
        mapfile() {
            ((++probes))
            builtin mapfile "$@"
        }
        python3() { exit 97; }
        terminate_installer_helper_if_child || result=$?
        [[ $probes == 1 && $result == 1 ]]
    ' bash "${installer_source_copy}" "${decoy_pid}" || registration_status=$?
    # Force one read failure, then require a fresh check of the actual
    # non-child. A signal in the waiting phase must return to the wait.
    # shellcheck disable=SC2016 # Variables belong to the nested source probe.
    bash -c '
        set -euo pipefail
        source "$1"
        set_installer_shutdown_traps
        handlers=$(trap -p HUP INT TERM)
        probes=0
        mapfile() {
            ((++probes))
            ((probes > 1)) || return 1
            builtin mapfile "$@"
        }
        INSTALLER_HELPER_PID=$2
        INSTALLER_HELPER_PHASE=waiting
        request_installer_shutdown TERM 143
        [[ $(trap -p HUP INT TERM) == "$handlers" ]] || exit 92
        request_installer_shutdown INT 130
        [[ ${probes} == 2 && ${INSTALLER_REQUESTED_EXIT_STATUS} == 143 ]]
    ' bash "${installer_source_copy}" "${decoy_pid}" || waiting_status=$?
    # Make the first observation look admissible, then require a fresh
    # rejection for the wrong parent and for a different child generation.
    # shellcheck disable=SC2016 # Variables belong to the nested source probe.
    bash -c '
        set -euo pipefail
        source "$1"
        mapfile() {
            local tail prefix
            local -a fields=()
            builtin mapfile "$@" || return 1
            ((++probes))
            tail=${stat_record[0]##*) }
            prefix=${stat_record[0]%"$tail"}
            read -r -a fields <<<"$tail" || return 1
            if [[ $mode == parent ]]; then
                [[ ${fields[1]} != "$BASHPID" ]] || exit 91
                fields[1]=$BASHPID
            else
                [[ ${fields[1]} == "$BASHPID" ]] || exit 92
                fields[19]=$((fields[19] + 1))
            fi
            printf -v "stat_record[0]" "%s%s\n" "$prefix" "${fields[*]}"
        }
        INSTALLER_HELPER_PID=$2
        for mode in parent start; do
            if [[ $mode == start ]]; then
                coproc WITNESS {
                    trap "exit 93" TERM
                    printf "ready\n"
                    IFS= read -r -t 10 request && [[ $request == release ]]
                }
                INSTALLER_HELPER_PID=$WITNESS_PID
                exec {release_fd}>&"${WITNESS[1]}"
                IFS= read -r -t 10 -u "${WITNESS[0]}" reply && [[ $reply == ready ]] || exit 94
            fi
            probes=0
            result=0
            terminate_installer_helper_if_child || result=$?
            if [[ $mode == start ]]; then
                released=false
                (printf "release\n" >&"$release_fd") 2>/dev/null && released=true
                exec {release_fd}>&-
                wait "$INSTALLER_HELPER_PID" 2>/dev/null && [[ $released == true ]] || exit 95
            fi
            [[ $probes == 1 && $result == 3 ]] || exit 96
        done
    ' bash "${installer_source_copy}" "${decoy_pid}" || identity_status=$?
    # shellcheck disable=SC2016 # Variables belong to the nested source probe.
    bash -c '
        set -euo pipefail
        source "$1"
        INSTALLER_HELPER_PID=$2
        request_installer_shutdown TERM 143
        exit 99
    ' bash "${installer_source_copy}" "${decoy_pid}" || stale_status=$?
    if kill -0 -- "${decoy_pid}" 2>/dev/null; then
        decoy_survived=true
    fi
    kill -TERM -- "${decoy_pid}" 2>/dev/null || true
    wait "${decoy_pid}" 2>/dev/null || true
    assert_equals 0 "${registration_status}" \
        'installer rejects a retained non-child PID after one read without starting the sender'
    assert_equals 0 "${waiting_status}" \
        'installer rechecks a failed observation without abandoning the first signal or wait'
    assert_equals 0 "${identity_status}" \
        'installer rejects changed parent and start after the first observation'
    assert_equals 143 "${stale_status}" \
        'installer rejects a retained non-child helper PID'
    [[ ${decoy_survived} == true ]] \
        || fail 'Installer signaled a retained non-child PID.'

    validator_bin="${TEST_ROOT}/signal-validator-bin"
    mkdir -p -- "${validator_bin}"
    cat >"${validator_bin}/desktop-file-validate" <<'EOF_SIGNAL_VALIDATOR'
#!/usr/bin/env bash
set -euo pipefail
trap '' HUP INT TERM
printf '%s\n' "$$" >"${MOCK_VALIDATOR_STARTED_MARKER:?}"
while :; do
    sleep 1
done
EOF_SIGNAL_VALIDATOR
    chmod +x -- "${validator_bin}/desktop-file-validate"

    # A signal sent only to the public Bash wrapper must reach the helper,
    # interrupt validation, reap the validator, and leave no partial state.
    for index in "${!signal_names[@]}"; do
        signal_name=${signal_names[index]}
        data_home="${TEST_ROOT}/installer-wrapper-signal-${signal_name}"
        validator_started="${TEST_ROOT}/installer-validator-${signal_name}.pid"
        signal_log="${TEST_ROOT}/installer-wrapper-signal-${signal_name}.log"
        env --default-signal=HUP \
            --default-signal=INT \
            --default-signal=TERM \
            PATH="${validator_bin}:${PATH}" \
            XDG_DATA_HOME="${data_home}" \
            MOCK_VALIDATOR_STARTED_MARKER="${validator_started}" \
            bash "${COPIED_PROJECT}/install-gui.sh" install \
            >"${signal_log}" 2>&1 &
        launcher_pid=$!
        for _attempt in {1..100}; do
            [[ -s ${validator_started} ]] && break
            sleep 0.05
        done
        [[ -s ${validator_started} ]] \
            || fail "Installer ${signal_name} validator did not start."
        IFS= read -r validator_pid <"${validator_started}"
        kill "-${signal_name}" -- "${launcher_pid}"
        launcher_status=0
        wait "${launcher_pid}" || launcher_status=$?
        assert_equals "${signal_statuses[index]}" "${launcher_status}" \
            "installer wrapper ${signal_name} status"
        for _attempt in {1..40}; do
            ! kill -0 -- "${validator_pid}" 2>/dev/null && break
            sleep 0.05
        done
        ! kill -0 -- "${validator_pid}" 2>/dev/null \
            || fail "Installer ${signal_name} left its validator alive."
        assert_no_launcher_leaves_at "${data_home}" \
            "installer wrapper ${signal_name} rollback"
        assert_no_install_temporary_files_at "${data_home}" \
            "installer wrapper ${signal_name} cleanup"
        assert_installer_signal_log "${signal_log}" 'Traceback (most recent call last)' \
            "Installer wrapper ${signal_name} diagnostics"
    done

    # Bash starts asynchronous children with SIGINT ignored. A delayed python3
    # shim makes that startup window deterministic: the wrapper must translate
    # INT to an internal TERM instead of letting the helper install afterward.
    python_shim_bin="${TEST_ROOT}/signal-python-shim-bin"
    real_python=$(command -v python3)
    mkdir -p -- "${python_shim_bin}"
    # Exercise an actual kernel comm with an internal delimiter and LF.
    ln -s -- /usr/bin/bash "${python_shim_bin}/"$'delay) \nshim'
    cat >"${python_shim_bin}/python3" <<'EOF_SIGNAL_PYTHON'
#!/usr/bin/env bash
set -euo pipefail
if [[ ${1-} == -I && ${2-} == -B && ${3-} == - ]]; then
    # HUP, INT and TERM must already be ignored in the wrapper before
    # it forks the sender. Setting traps in the child leaves a gap.
    ignored=''
    while read -r field value; do
        if [[ ${field} == SigIgn: ]]; then
            ignored=${value}
            break
        fi
    done <"/proc/${PPID}/status"
    [[ ${ignored} =~ ^[[:xdigit:]]+$ ]] || exit 71
    (((16#${ignored} & 0x4003) == 0x4003)) || exit 72
    # Replay the second interrupt on the signal sender alone. It must
    # survive to cancel the helper that still inherits INT ignored.
    kill -INT -- "$$"
    exec "${REAL_PYTHON:?}" "$@"
fi
exec "${0%/*}/"$'delay) \nshim' "${0%/*}/delay.sh" "$@"
EOF_SIGNAL_PYTHON
    cat >"${python_shim_bin}/delay.sh" <<'EOF_SIGNAL_DELAY'
#!/usr/bin/env bash
set -euo pipefail
[[ $(<"/proc/$$/comm") == $'delay) \nshim' ]] || exit 70
delay_pid=''
terminate_delay() {
    if [[ -n ${delay_pid} ]]; then
        kill -TERM -- "${delay_pid}" 2>/dev/null || true
        wait "${delay_pid}" 2>/dev/null || true
    fi
    printf '%s\n' "$$" >"${MOCK_PYTHON_STARTED_MARKER:?}.term"
    exit 143
}
trap terminate_delay TERM
sleep 0.8 &
delay_pid=$!
printf '%s\n' "$$" >"${MOCK_PYTHON_STARTED_MARKER:?}"
wait "${delay_pid}"
delay_pid=''
trap - TERM
exec "${REAL_PYTHON:?}" "$@"
EOF_SIGNAL_DELAY
    chmod +x -- "${python_shim_bin}/python3"
    data_home="${TEST_ROOT}/installer-pre-python-INT"
    validator_started="${TEST_ROOT}/installer-python-shim-INT.pid"
    signal_log="${TEST_ROOT}/installer-pre-python-INT.log"
    env --default-signal=HUP \
        --default-signal=INT \
        --default-signal=TERM \
        PATH="${python_shim_bin}:${PATH}" \
        XDG_DATA_HOME="${data_home}" \
        REAL_PYTHON="${real_python}" \
        MOCK_PYTHON_STARTED_MARKER="${validator_started}" \
        bash "${COPIED_PROJECT}/install-gui.sh" install \
        >"${signal_log}" 2>&1 &
    launcher_pid=$!
    for _attempt in {1..100}; do
        [[ -s ${validator_started} ]] && break
        sleep 0.05
    done
    [[ -s ${validator_started} ]] \
        || fail 'Installer delayed python3 shim did not start.'
    IFS= read -r shim_pid <"${validator_started}" \
        || test_error 'Cannot read the delayed helper PID.'
    [[ ${shim_pid} =~ ^[1-9][0-9]*$ && -r /proc/${shim_pid}/stat ]] \
        || test_error 'Expected a live delayed helper before INT.'
    kill -INT -- "${launcher_pid}"
    launcher_status=0
    wait "${launcher_pid}" || launcher_status=$?
    assert_equals 130 "${launcher_status}" \
        'installer pre-Python INT status'
    assert_file_text_lf "${validator_started}.term" "${shim_pid}" \
        'The delayed helper did not acknowledge TERM with its own PID.' \
        'Cannot read the delayed helper TERM acknowledgement.'
    [[ ! -e /proc/${shim_pid}/stat ]] \
        || fail 'The delayed helper was still present after the wrapper exited.'
    assert_no_launcher_leaves_at "${data_home}" \
        'installer pre-Python INT cancellation'
    assert_no_install_temporary_files_at "${data_home}" \
        'installer pre-Python INT cleanup'
    assert_installer_signal_log "${signal_log}" 'Launcher installed:' \
        'Installer pre-Python INT cancellation'

    # The same guarantee applies when the signal reaches the wrapper and helper
    # together through their complete foreground process group.
    for index in "${!signal_names[@]}"; do
        signal_name=${signal_names[index]}
        data_home="${TEST_ROOT}/installer-group-signal-${signal_name}"
        validator_started="${TEST_ROOT}/installer-group-validator-${signal_name}.pid"
        signal_log="${TEST_ROOT}/installer-group-signal-${signal_name}.log"
        setsid --wait env \
            --default-signal=HUP \
            --default-signal=INT \
            --default-signal=TERM \
            PATH="${validator_bin}:${PATH}" \
            XDG_DATA_HOME="${data_home}" \
            MOCK_VALIDATOR_STARTED_MARKER="${validator_started}" \
            bash "${COPIED_PROJECT}/install-gui.sh" install \
            >"${signal_log}" 2>&1 &
        launcher_pid=$!
        for _attempt in {1..100}; do
            [[ -s ${validator_started} ]] && break
            sleep 0.05
        done
        [[ -s ${validator_started} ]] \
            || fail "Installer group-signal ${signal_name} validator did not start."
        IFS= read -r validator_pid <"${validator_started}"
        kill "-${signal_name}" -- "-${launcher_pid}"
        launcher_status=0
        wait "${launcher_pid}" || launcher_status=$?
        assert_equals "${signal_statuses[index]}" "${launcher_status}" \
            "installer foreground-group ${signal_name} status"
        for _attempt in {1..40}; do
            ! kill -0 -- "${validator_pid}" 2>/dev/null && break
            sleep 0.05
        done
        ! kill -0 -- "${validator_pid}" 2>/dev/null \
            || fail "Installer foreground-group ${signal_name} left its validator alive."
        assert_no_launcher_leaves_at "${data_home}" \
            "installer foreground-group ${signal_name} rollback"
        assert_no_install_temporary_files_at "${data_home}" \
            "installer foreground-group ${signal_name} cleanup"
        assert_installer_signal_log "${signal_log}" 'Traceback (most recent call last)' \
            "Installer foreground-group ${signal_name} diagnostics"
    done
}

test_installer_final_revalidation() {
    assert_status 0 'installer revalidates visible root and launcher target last' \
        python3 -I -B - \
        "${COPIED_PROJECT}/private-launcher-manager.py" \
        "${TEST_ROOT}/installer-final-revalidation" <<'PYTHON_FINAL_REVALIDATION'
import importlib.util
import os
import pathlib
import sys

helper_path, test_root_raw = sys.argv[1:]
test_root = pathlib.Path(test_root_raw)
test_root.mkdir(mode=0o700)
spec = importlib.util.spec_from_file_location("private_launcher_manager", helper_path)
if spec is None or spec.loader is None:
    raise SystemExit(70)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def write_target(path: pathlib.Path) -> None:
    path.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)


def assert_no_launcher(data_home: pathlib.Path) -> None:
    for leaf in (
        data_home / "applications" / module.DESKTOP_NAME,
        data_home / module.APP_ID / "launch",
        data_home / "icons/hicolor/scalable/apps" / module.ICON_NAME,
    ):
        if leaf.exists() or leaf.is_symlink():
            raise RuntimeError(f"managed leaf survived a rejected transaction: {leaf}")


launcher_target = test_root / "gui.sh"
write_target(launcher_target)
data_home = test_root / "late-root"
saved_home = test_root / "late-root-saved"
original_validate_root = module.validate_data_home_path_identity
root_replaced = False
uninstalling = False


def replace_after_first_final_root_check(path: str, descriptor: int) -> None:
    global root_replaced
    original_validate_root(path, descriptor)
    managed_leaves = (
        data_home / "applications" / module.DESKTOP_NAME,
        data_home / module.APP_ID / "launch",
        data_home / "icons/hicolor/scalable/apps" / module.ICON_NAME,
    )
    present = [leaf.exists() or leaf.is_symlink() for leaf in managed_leaves]
    # Observe completed publication/removal, not a count of validation calls:
    # adding an earlier revalidation must not move this final-window race.
    if not root_replaced and present == [not uninstalling] * 3:
        os.rename(path, saved_home)
        os.mkdir(path, mode=0o700)
        root_replaced = True


module.validate_data_home_path_identity = replace_after_first_final_root_check
try:
    module.install_launcher(
        str(data_home), str(launcher_target), str(test_root / "missing-icon.svg")
    )
except module.LauncherError as error:
    if "changed during the launcher transaction" not in str(error):
        raise
else:
    raise SystemExit(1)
finally:
    module.validate_data_home_path_identity = original_validate_root
if not root_replaced:
    raise RuntimeError("late installation root-replacement hook did not run")
assert_no_launcher(saved_home)
assert_no_launcher(data_home)

data_home = test_root / "late-uninstall-root"
saved_home = test_root / "late-uninstall-root-saved"
module.install_launcher(
    str(data_home), str(launcher_target), str(test_root / "missing-icon.svg")
)
root_replaced = False
uninstalling = True
module.validate_data_home_path_identity = replace_after_first_final_root_check
try:
    module.uninstall_launcher(str(data_home))
except module.LauncherError as error:
    if "changed during the launcher transaction" not in str(error):
        raise
else:
    raise SystemExit(1)
finally:
    module.validate_data_home_path_identity = original_validate_root
if not root_replaced:
    raise RuntimeError("late uninstall root-replacement hook did not run")
if not (
    (saved_home / "applications" / module.DESKTOP_NAME).is_file()
    and (saved_home / module.APP_ID / "launch").is_symlink()
    and (
        saved_home / "icons/hicolor/scalable/apps" / module.ICON_NAME
    ).is_file()
):
    raise SystemExit(1)
assert_no_launcher(data_home)

data_home = test_root / "removed-target"
launcher_target = test_root / "removed-target-gui.sh"
write_target(launcher_target)
original_validate_desktop = module.validate_desktop_file


def remove_target_after_desktop_validation(
    applications_fd: int, temporary_name: str
) -> None:
    original_validate_desktop(applications_fd, temporary_name)
    launcher_target.unlink()


module.validate_desktop_file = remove_target_after_desktop_validation
try:
    module.install_launcher(
        str(data_home), str(launcher_target), str(test_root / "missing-icon.svg")
    )
except module.LauncherError as error:
    if "launcher target changed during the transaction" not in str(error):
        raise
else:
    raise SystemExit(1)
finally:
    module.validate_desktop_file = original_validate_desktop
assert_no_launcher(data_home)

data_home = test_root / "late-removed-target"
launcher_target = test_root / "late-removed-target-gui.sh"
write_target(launcher_target)
original_validate_managed = module.validate_managed_path_identities
late_target_removed = False


def remove_target_after_managed_validation(*args: object, **kwargs: object) -> None:
    global late_target_removed
    original_validate_managed(*args, **kwargs)
    if all(
        leaf.exists() or leaf.is_symlink()
        for leaf in (
            data_home / "applications" / module.DESKTOP_NAME,
            data_home / module.APP_ID / "launch",
            data_home / "icons/hicolor/scalable/apps" / module.ICON_NAME,
        )
    ):
        launcher_target.unlink()
        late_target_removed = True


module.validate_managed_path_identities = remove_target_after_managed_validation
try:
    module.install_launcher(
        str(data_home), str(launcher_target), str(test_root / "missing-icon.svg")
    )
except module.LauncherError as error:
    if "launcher target changed during the transaction" not in str(error):
        raise
else:
    raise SystemExit(1)
finally:
    module.validate_managed_path_identities = original_validate_managed
if not late_target_removed:
    raise RuntimeError("post-publication target-removal hook did not run")
assert_no_launcher(data_home)

missing_target_data = test_root / "missing-target-data"
try:
    module.install_launcher(
        str(missing_target_data),
        str(test_root / "never-created-gui.sh"),
        str(test_root / "missing-icon.svg"),
    )
except module.LauncherError as error:
    if "launcher target is absent or unsafe" not in str(error):
        raise
else:
    raise SystemExit(1)
if missing_target_data.exists():
    raise SystemExit(1)

original_cwd = os.getcwd()
missing_branches_data = test_root / "missing-branches-data"
missing_branches_data.mkdir(mode=0o700)
directory_decoy_cwd = test_root / "directory-decoy-cwd"
(directory_decoy_cwd / "launch").mkdir(parents=True, mode=0o700)
try:
    os.chdir(directory_decoy_cwd)
    module.uninstall_launcher(str(missing_branches_data))
finally:
    os.chdir(original_cwd)
if not (directory_decoy_cwd / "launch").is_dir():
    raise SystemExit(1)

rollback_decoy_data = test_root / "rollback-decoy-data"
rollback_decoy_data.mkdir(mode=0o700)
# Keep the launcher branch absent, but remove a real desktop leaf so the hook
# can observe the final rollback window independently of earlier validations.
(rollback_decoy_data / "applications").mkdir(mode=0o700)
rollback_desktop = rollback_decoy_data / "applications" / module.DESKTOP_NAME
rollback_desktop.write_text("preserve desktop\n", encoding="utf-8")
rollback_decoy_cwd = test_root / "rollback-decoy-cwd"
rollback_decoy_cwd.mkdir(mode=0o700)
original_validate_managed = module.validate_managed_path_identities
decoy_injected = False


def create_cwd_decoy_then_fail(*args: object, **kwargs: object) -> None:
    global decoy_injected
    original_validate_managed(*args, **kwargs)
    if not rollback_desktop.exists():
        pathlib.Path("launch").write_text("preserve\n", encoding="utf-8")
        decoy_injected = True
        raise module.LauncherError("injected final validation failure")


module.validate_managed_path_identities = create_cwd_decoy_then_fail
try:
    os.chdir(rollback_decoy_cwd)
    try:
        module.uninstall_launcher(str(rollback_decoy_data))
    except module.LauncherError as error:
        if "injected final validation failure" not in str(error):
            raise
    else:
        raise SystemExit(1)
finally:
    os.chdir(original_cwd)
    module.validate_managed_path_identities = original_validate_managed
if not decoy_injected:
    raise RuntimeError("post-removal CWD-decoy hook did not run")
if rollback_desktop.read_text(encoding="utf-8") != "preserve desktop\n":
    raise SystemExit(1)
if (rollback_decoy_cwd / "launch").read_text(encoding="utf-8") != "preserve\n":
    raise SystemExit(1)
if any(rollback_decoy_cwd.glob(".launch.*.backup")):
    raise SystemExit(1)
PYTHON_FINAL_REVALIDATION
}

test_installer_allocation_failure_cleanup() {
    assert_status 0 'installer allocations clean up every partial stage' \
        python3 -I -B - \
        "${COPIED_PROJECT}/private-launcher-manager.py" \
        "${TEST_ROOT}/installer-allocation-failures" \
        "${COPIED_PROJECT}/download-video-gui.sh" <<'PYTHON_ALLOCATION_FAILURES'
import contextlib
import errno
import importlib.util
import io
import os
import pathlib
import sys
from unittest import mock

helper_path, test_root_raw, launcher_target = sys.argv[1:]
test_root = pathlib.Path(test_root_raw)
test_root.mkdir(mode=0o700)
spec = importlib.util.spec_from_file_location("private_launcher_manager", helper_path)
if spec is None or spec.loader is None:
    raise SystemExit(70)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def assert_no_staging(data_home: pathlib.Path) -> None:
    applications = data_home / "applications"
    launcher = data_home / module.APP_ID
    icons = data_home / "icons/hicolor/scalable/apps"
    leftovers = []
    if applications.exists():
        leftovers.extend(
            path for path in applications.iterdir() if path.name.startswith(f".{module.APP_ID}.")
        )
    if launcher.exists():
        leftovers.extend(path for path in launcher.iterdir() if path.name.startswith(".install."))
    if icons.exists():
        leftovers.extend(path for path in icons.iterdir() if path.name.startswith(f".{module.APP_ID}."))
    if leftovers:
        raise SystemExit(1)


data_home = test_root / "second-file"
original_create = module.create_temporary_file
create_count = 0
second_file_error = OSError(errno.ENOSPC, "injected second-file failure")


def fail_second_file(*args: object, **kwargs: object) -> str:
    global create_count
    create_count += 1
    if create_count == 2:
        raise second_file_error
    return original_create(*args, **kwargs)


module.create_temporary_file = fail_second_file
try:
    module.install_launcher(
        str(data_home), launcher_target, str(test_root / "missing-icon.svg")
    )
except OSError as error:
    if error is not second_file_error:
        raise
else:
    raise SystemExit(1)
finally:
    module.create_temporary_file = original_create
assert_no_staging(data_home)

data_home = test_root / "staging-open"
original_open_child = module.open_child_directory


def fail_staging_open(
    parent_fd: int,
    name: str,
    display_path: str,
    *,
    create: bool,
    missing_ok: bool = False,
) -> int | None:
    if name.startswith(".install."):
        expected = data_home / module.APP_ID / name
        if display_path != str(expected) or not expected.is_dir():
            raise AssertionError("incorrect launcher staging diagnostic path")
        raise module.LauncherError("injected staging-open failure")
    return original_open_child(
        parent_fd,
        name,
        display_path,
        create=create,
        missing_ok=missing_ok,
    )


module.open_child_directory = fail_staging_open
try:
    module.install_launcher(
        str(data_home), launcher_target, str(test_root / "missing-icon.svg")
    )
except module.LauncherError as error:
    if "injected staging-open failure" not in str(error):
        raise
else:
    raise SystemExit(1)
finally:
    module.open_child_directory = original_open_child
assert_no_staging(data_home)


def check_stage_collision(with_link: bool) -> None:
    data_home = test_root / ("occupied-link" if with_link else "occupied-empty")
    token = "a" * 24
    occupied = data_home / module.APP_ID / f".install.{token}"
    link = occupied / "launch"
    target = data_home / "other-launcher"
    prior = {}

    def occupy_stage() -> None:
        # Arrive after stale cleanup, before the installer's real mkdir.
        occupied.mkdir(mode=0o700)
        prior[occupied] = occupied.lstat()
        if with_link:
            target.write_bytes(b"retain")
            link.symlink_to(target)
            prior[link] = link.lstat()
            prior[target] = target.lstat()

    with mock.patch.object(module.secrets, "token_hex", return_value=token):
        try:
            module.install_launcher(
                str(data_home), launcher_target, str(test_root / "missing-icon.svg"),
                after_anchor=occupy_stage,
            )
        except FileExistsError as error:
            if error.errno != errno.EEXIST or error.filename != occupied.name or occupied not in prior:
                raise
        else:
            raise AssertionError("launcher staging collision was not reported")
    for path, original in prior.items():
        if not path.exists(follow_symlinks=False) or not module.os.path.samestat(path.lstat(), original):
            raise AssertionError(f"failed allocation changed the unowned entry: {path.name}")
    if with_link:
        if link.readlink() != target or target.read_bytes() != b"retain":
            raise AssertionError("failed allocation changed the unowned launcher target")
        link.unlink()
    occupied.rmdir()
    assert_no_staging(data_home)


check_stage_collision(False)
check_stage_collision(True)

data_home = test_root / "first-write"
original_write = module.os.write
first_write_error = OSError(errno.ENOSPC, "injected write failure")


def fail_first_write(_descriptor: int, _content: object) -> int:
    raise first_write_error


module.os.write = fail_first_write
try:
    module.install_launcher(
        str(data_home), launcher_target, str(test_root / "missing-icon.svg")
    )
except OSError as error:
    if error is not first_write_error:
        raise
else:
    raise SystemExit(1)
finally:
    module.os.write = original_write
assert_no_staging(data_home)


def check_io_diagnostic(action, failure, operation, number):
    data = test_root / f"diagnostic-{action}-{failure}-{number}"
    data.mkdir(mode=0o700)
    if failure == "inspect":
        (data / "applications").mkdir(mode=0o700)
    argv = [helper_path, action, "--data-home", str(data)]
    if action == "install":
        argv += ["--launcher-target", launcher_target, "--icon-source", str(test_root / "missing-icon.svg")]
    injected = OSError(number, "injected message", "unrelated name")
    injected.add_note("unrelated note")
    original_stat, original_write, original_replace = os.stat, os.write, os.replace
    original_mkdir, original_symlink = os.mkdir, os.symlink
    staging_name = ""
    calls = 0

    def mkdir(name, *args, **kwargs):
        if failure == "stage-mkdir" and kwargs.get("dir_fd") is not None and name.startswith(".install."):
            raise injected
        return original_mkdir(name, *args, **kwargs)

    def symlink(source, target, **kwargs):
        if failure == "stage-link" and target == "launch" and kwargs.get("dir_fd") is not None:
            raise injected
        return original_symlink(source, target, **kwargs)

    def inspect(name, *args, **kwargs):
        nonlocal staging_name
        # The cleanup path inspects the same name again before rmdir.
        if (failure == "stage-inspect" and not staging_name and kwargs.get("dir_fd") is not None
                and isinstance(name, str) and name.startswith(".install.")):
            staging_name = name
            raise injected
        if failure == "inspect" and name == "applications" and kwargs.get("dir_fd") is not None:
            raise injected
        return original_stat(name, *args, **kwargs)

    def write(fd, payload):
        nonlocal calls
        if failure in ("desktop", "icon") and fd > 2:
            suffix = ".desktop" if failure == "desktop" else ".tmp"
            if os.readlink(f"/proc/self/fd/{fd}").endswith(suffix):
                calls += 1
                if calls == 1:
                    return original_write(fd, payload[:7])
                raise injected
        return original_write(fd, payload)

    def publish(source, target, **kwargs):
        if failure == "publish" and source == target == "launch":
            raise injected
        if failure == "publish-icon" and target == module.ICON_NAME and source.endswith(".tmp"):
            raise injected
        if failure == "publish-desktop" and target == module.DESKTOP_NAME and source.endswith(".desktop"):
            raise injected
        return original_replace(source, target, **kwargs)

    out, err = io.StringIO(), io.StringIO()
    with (mock.patch.object(sys, "argv", argv), mock.patch.object(module.os, "stat", inspect),
          mock.patch.object(module.os, "mkdir", mkdir), mock.patch.object(module.os, "symlink", symlink),
          mock.patch.object(module.os, "write", write), mock.patch.object(module.os, "replace", publish),
          mock.patch.object(module, "install_shutdown_signal_handlers"),
          mock.patch.object(module, "enable_immediate_shutdown_delivery"),
          contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
        status = module.main()
    code = f"(errno={number}, code={errno.errorcode[number]})"
    message = f"Error: unable to {operation.format(data=data, stage=staging_name)} {code}.\n"
    if (status, out.getvalue(), err.getvalue()) != (70, "", message):
        raise AssertionError((action, failure, status, out.getvalue(), err.getvalue(), message))
    if failure in ("desktop", "icon") and calls != 2:
        raise AssertionError("partial write not reached")
    assert_no_staging(data)
    if any(path.is_symlink() or path.is_file() for path in data.rglob("*")):
        raise AssertionError("unexpected launcher publication")


for action in ("install", "uninstall"):
    check_io_diagnostic(action, "inspect", "inspect installation directory: {data}/applications", errno.EACCES)
check_io_diagnostic("install", "desktop", "prepare the desktop entry", errno.ENOSPC)
check_io_diagnostic("install", "icon", "prepare the application icon", errno.ENOSPC)
check_io_diagnostic("install", "stage-mkdir", "prepare the launcher staging directory", errno.ENOSPC)
check_io_diagnostic("install", "stage-inspect", "inspect installation directory: {data}/" + module.APP_ID + "/{stage}", errno.EIO)
check_io_diagnostic("install", "stage-link", "prepare the launcher link", errno.EACCES)
check_io_diagnostic("install", "publish", "publish the launcher link: {data}/" + module.APP_ID + "/launch", errno.EIO)
for number in (errno.EACCES, errno.ENOSPC):
    check_io_diagnostic("install", "publish-icon", "publish the application icon", number)
    check_io_diagnostic("install", "publish-desktop", "publish the desktop entry", number)
PYTHON_ALLOCATION_FAILURES
}

test_installer_bounded_dependencies() {
    assert_status 0 'installer bounds locks validators and cleanup diagnostics' \
        python3 -I -B - \
        "${COPIED_PROJECT}/private-launcher-manager.py" \
        "${TEST_ROOT}/installer-bounded-dependencies" <<'PYTHON_BOUNDED_DEPENDENCIES'
import contextlib
import errno
import fcntl
import importlib.util
import io
import os
import pathlib
import resource
import sys
import time
from unittest import mock

helper_path, test_root_raw = sys.argv[1:]
test_root = pathlib.Path(test_root_raw)
test_root.mkdir(mode=0o700)
spec = importlib.util.spec_from_file_location("private_launcher_manager", helper_path)
if spec is None or spec.loader is None:
    raise SystemExit(70)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

fifo_path = test_root / "non-regular-input.fifo"
os.mkfifo(fifo_path, mode=0o700)
for operation, expected_diagnostic in (
    (
        lambda: module.open_launcher_target(str(fifo_path)),
        "launcher target is not a regular executable file",
    ),
    (
        lambda: module.read_bounded_regular_file(str(fifo_path), "icon source"),
        "icon source is not a regular non-symlink file",
    ),
):
    started = time.monotonic()
    try:
        operation()
    except module.LauncherError as error:
        if expected_diagnostic not in str(error):
            raise
    else:
        raise SystemExit(1)
    if time.monotonic() - started >= 1:
        raise SystemExit(1)

lock_root = test_root / "lock-root"
lock_root.mkdir(mode=0o700)
lock_fd = os.open(lock_root, module.directory_open_flags())
original_flock = module.fcntl.flock
original_lock_timeout = module.LOCK_TIMEOUT_SECONDS


def always_busy(_descriptor: int, _operation: int) -> None:
    raise BlockingIOError(errno.EAGAIN, "injected busy lock")


module.fcntl.flock = always_busy
module.LOCK_TIMEOUT_SECONDS = 0.05
started = time.monotonic()
try:
    module.lock_data_home(lock_fd, str(lock_root))
except module.TemporaryLauncherError as error:
    if "timed out waiting" not in str(error):
        raise
else:
    raise SystemExit(1)
finally:
    module.LOCK_TIMEOUT_SECONDS = original_lock_timeout
    module.fcntl.flock = original_flock
    os.close(lock_fd)
if time.monotonic() - started >= 1:
    raise SystemExit(1)

applications = test_root / "applications"
applications.mkdir(mode=0o700)
temporary_name = ".desktop-under-test"
(applications / temporary_name).write_text("[Desktop Entry]\n", encoding="utf-8")
applications_fd = os.open(applications, module.directory_open_flags())
original_which = module.shutil.which
original_validator_timeout = module.VALIDATOR_TIMEOUT_SECONDS
# A truncated session ID must not turn a live member into a foreign process.
stat_prefix = "314 (name) with\nline) S 1 101 "
stat_tail = " 0" * 15 + " 42\n"
live = stat_prefix + "101" + stat_tail
reaping = "314 (worker) S 0 -1 -1" + stat_tail
for label, samples, expected_member in (
    ("member", [live], True),
    ("threaded-exit", ["314 (worker) Z 1 101 101" + " 0" * 13 + " 2 0 42\n"], True),
    ("single-exit", ["314 (worker) Z 1 101 101" + " 0" * 13 + " 1 0 42\n"], False),
    ("single-live", ["314 (worker) S 1 101 101" + " 0" * 13 + " 1 0 42\n"], True),
    ("foreign", [stat_prefix + "102" + stat_tail], False),
    ("cut-session", [stat_prefix + "10"], None),
    ("short", [stat_prefix + "10\n"], None),
    ("wrong-pid", ["315" + live[3:]], None),
    # Splitting the whole line would yield 20 fields and a plausible foreign SID.
    ("missing-separator", ["314 (worker 101 102" + stat_tail], None),
    ("invalid-start", [live[:-3] + "bad\n"], None),
    ("reap-member", [reaping, live], True),
    ("reap-removed", [reaping, FileNotFoundError()], False),
    ("gone-member", [ProcessLookupError(), live], True),
    ("gone-removed", [ProcessLookupError(), FileNotFoundError()], False),
    ("persistent", [reaping, reaping], None),
    ("persistent-error", [ProcessLookupError(), ProcessLookupError()], None),
    ("mixed", [reaping, ProcessLookupError()], None),
    ("mixed-reverse", [ProcessLookupError(), reaping], None),
    ("malformed", ["314 (worker) S 1 -1 -1" + stat_tail], None),
):
    entry = pathlib.Path("/proc/314")
    replies = [io.StringIO(x) if isinstance(x, str) else x for x in samples]
    with mock.patch.object(module.os, "scandir", return_value=contextlib.nullcontext([entry])) as census, \
            mock.patch.object(module, "open", create=True, side_effect=replies) as opened:
        try:
            member = module.retire_validator_members(101)
        except module.LauncherError as error:
            if expected_member is not None or str(error) != "unable to inspect desktop-file-validate group":
                raise
        else:
            if expected_member is None or member is not expected_member:
                raise AssertionError(f"unexpected validator census result for {label}: {member}")
        census.assert_called_once_with("/proc")
        if ([call.args for call in opened.call_args_list] != [("/proc/314/stat",)] * len(samples)
                or any(not x.closed for x in replies if isinstance(x, io.StringIO))):
            raise AssertionError(f"incomplete validator observation or cleanup for {label}")

# Only the anchored session, followed by a matching pidfd reread, authorizes
# a send outside the validator's initial group. Never signal a numeric PID.
entry = pathlib.Path("/proc/314")
member_fields = ["S", "1", "314", "101"] + ["0"] * 15 + ["42"]
for label, current, expected in (
    ("stable", member_fields, True),
    # Joining after the initial group signal does not establish delivery.
    ("rejoined-group", [*member_fields[:2], "101", *member_fields[3:]], True),
    ("gone", None, False),
    ("new-ticks", [*member_fields[:-1], "43"], False),
    ("other-session", [*member_fields[:3], "102", *member_fields[4:]], False),
):
    with (mock.patch.object(module.os, "scandir", return_value=contextlib.nullcontext([entry])),
          mock.patch.object(module, "validator_process_fields", side_effect=[member_fields, current]) as read,
          mock.patch.object(module.os, "pidfd_open", return_value=901) as pin,
          mock.patch.object(module.signal, "pidfd_send_signal") as send,
          mock.patch.object(module.os, "kill") as direct,
          mock.patch.object(module.os, "killpg") as group,
          mock.patch.object(module.os, "close") as close):
        order = mock.Mock()
        for action, name in ((read, "read"), (pin, "pin"), (send, "send"), (close, "close")):
            order.attach_mock(action, name)
        if not module.retire_validator_members(101):
            raise AssertionError(f"validator {label} skipped the post-delivery census")
        calls = [mock.call.read("314"), mock.call.pin(314), mock.call.read("314")]
        if expected:
            calls.append(mock.call.send(901, module.signal.SIGKILL))
        direct.assert_not_called()
        group.assert_not_called()
        if order.mock_calls != calls + [mock.call.close(901)]:
            raise AssertionError(f"unexpected validator subgroup handling for {label}: {order.mock_calls}")

reaped_events: list[str] = []


class ReapedValidator:
    pid = 424242
    stdout = None
    returncode = 0

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        reaped_events.append("spawn")

    @staticmethod
    def poll() -> int:
        return 0

    @staticmethod
    def wait(*, timeout: float) -> int:
        return 0


def observe_shutdown() -> bool:
    reaped_events.append("shutdown")
    return True


original_popen = module.subprocess.Popen
original_shutdown_requested = module.shutdown_requested
original_killpg = module.os.killpg
stale_group_signals: list[tuple[int, int]] = []
module.shutil.which = lambda _name: "/already-reaped-validator"
module.subprocess.Popen = ReapedValidator
module.shutdown_requested = observe_shutdown
module.os.killpg = lambda pid, sig: stale_group_signals.append((pid, sig))
try:
    module.validate_desktop_file(applications_fd, temporary_name)
finally:
    module.os.killpg = original_killpg
    module.shutdown_requested = original_shutdown_requested
    module.subprocess.Popen = original_popen
    module.shutil.which = original_which
if stale_group_signals:
    raise RuntimeError("validator cleanup signaled an already-reaped process group")
if reaped_events.count("spawn") != 1 or reaped_events[-1] != "shutdown":
    raise RuntimeError("reaped validator admission was not exercised before the shutdown observation")

timeout_marker = test_root / "validator-timeout.pid"
timeout_validator = test_root / "validator-timeout.py"
timeout_validator.write_text(
    f"#!{sys.executable}\n"
    "import os\n"
    "import time\n"
    f"open({str(timeout_marker)!r}, 'w', encoding='ascii').write(str(os.getpid()))\n"
    "time.sleep(30)\n",
    encoding="utf-8",
)
timeout_validator.chmod(0o755)
module.shutil.which = lambda _name: str(timeout_validator)
module.VALIDATOR_TIMEOUT_SECONDS = 0.2
started = time.monotonic()
try:
    module.validate_desktop_file(applications_fd, temporary_name)
except module.TemporaryLauncherError as error:
    if "ten-second safety limit" not in str(error):
        raise
else:
    raise SystemExit(1)
if time.monotonic() - started >= 2:
    raise SystemExit(1)
validator_pid = int(timeout_marker.read_text(encoding="ascii"))
try:
    os.kill(validator_pid, 0)
except ProcessLookupError:
    pass
else:
    raise SystemExit(1)

output_validator = test_root / "validator-output.py"
output_validator.write_text(
    f"#!{sys.executable}\n"
    "import os\n"
    "os.write(1, b'x' * 131072)\n"
    "raise SystemExit(9)\n",
    encoding="utf-8",
)
output_validator.chmod(0o755)
module.shutil.which = lambda _name: str(output_validator)
module.VALIDATOR_TIMEOUT_SECONDS = 2
validator_diagnostic = io.StringIO()
# Move just the real pipe above FD_SETSIZE. Never fill the descriptor table.
limits = resource.getrlimit(resource.RLIMIT_NOFILE)
high_allowed = limits[1] == resource.RLIM_INFINITY or limits[1] > 1024
if not high_allowed:
    print("High validator descriptor unavailable under the hard NOFILE limit.", file=sys.stderr)
with contextlib.ExitStack() as cleanup:
    def output_child(*args, **kwargs):
        child = cleanup.enter_context(original_popen(*args, **kwargs))
        if high_allowed:
            try:
                if 0 <= limits[0] <= 1024:
                    resource.setrlimit(resource.RLIMIT_NOFILE, (1025, limits[1]))
                original = child.stdout
                high = fcntl.fcntl(original.fileno(), fcntl.F_DUPFD_CLOEXEC, 1024)
                try:
                    child.stdout = os.fdopen(high, "rb")
                except BaseException:
                    with contextlib.suppress(OSError):
                        os.close(high)
                    raise
                original.close()
            finally:
                if 0 <= limits[0] <= 1024:
                    resource.setrlimit(resource.RLIMIT_NOFILE, limits)
            if child.stdout.fileno() < 1024:
                raise AssertionError("validator pipe was not relocated")
        observed.append(child)
        return child

    observed = []
    with mock.patch.object(module.subprocess, "Popen", output_child), contextlib.redirect_stderr(validator_diagnostic):
        try:
            module.validate_desktop_file(applications_fd, temporary_name)
        except module.ReportedLauncherError:
            pass
        else:
            raise SystemExit(1)
    child, = observed
    if child.returncode != 9 or not child.stdout.closed:
        raise AssertionError("validator output, wait or pipe closure was lost")
diagnostic = validator_diagnostic.getvalue()
if ("validator output truncated at 64 KiB" not in diagnostic or len(diagnostic) > 70000
        or "x" * 65536 not in diagnostic or "x" * 65537 in diagnostic):
    raise SystemExit(1)

# Use the actual validator child and wait for it before simulating a late
# wait error. Inspect its pipe before closing anything on the fixture's behalf.
real_wait = original_popen.wait
real_members = module.retire_validator_members
real_observe = module.validator_child_has_exited
for failure in ("capture", "clock", "timeout-eof", "group", "wait", "timeout-group", "timeout-wait"):
    post_eof = failure == "timeout-eof"
    clock_fault = OSError(errno.EIO, "injected post-EOF clock failure")
    capture_fault = OSError(errno.EMFILE, "injected capture failure")
    group_fault = module.LauncherError("injected group observation failure")
    wait_fault = OSError(errno.EIO, "injected late wait failure")
    events = []
    children = []

    def launch(*args, **kwargs):
        if post_eof:
            # Close both writers but keep the child alive until the simulated deadline.
            code = "import os, time\nos.close(1)\nos.close(2)\ntime.sleep(30)"
            args = ([sys.executable, "-I", "-B", "-c", code],)
        child = original_popen(*args, **kwargs)
        children.append(child)
        return child

    def fail_capture(*args):
        events.append("capture")
        raise capture_fault

    def observe(child):
        # Keep the first post-EOF poll pending. Ownership must still be
        # checked by the real observer before the group can be signalled.
        if not events:
            if post_eof and (os.read(child.stdout.fileno(), 1) != b"" or real_observe(child)):
                raise AssertionError("expected EOF with a live validator")
            events.append("pending")
            return False
        if post_eof:
            events.append("stop")
        return real_observe(child)

    def clock():
        if events == ["pending"]:
            events.append("clock")
            if not post_eof:
                raise clock_fault
        if post_eof and events:
            return time.monotonic() + module.VALIDATOR_TIMEOUT_SECONDS
        return time.monotonic()

    def inspect_group(pid):
        if pid != children[0].pid:
            raise AssertionError("wrong validator group")
        if real_members(pid):
            return True
        events.append("group")
        if failure in ("capture", "group", "timeout-group"):
            raise group_fault
        # A late member invalidates the first idle scan. Require two fresh ones.
        return failure == "wait" and events.count("group") == 2

    def wait_then_fail(child, *, timeout):
        if child is not children[0]:
            raise AssertionError("wrong validator child")
        status = real_wait(child, timeout=timeout)
        events.append("wait")
        if failure == "timeout-group" or post_eof:
            return status
        raise wait_fault

    deadline = failure.startswith("timeout-")
    expected = {"capture": capture_fault, "clock": clock_fault,
                "group": group_fault, "wait": wait_fault}.get(failure)
    try:
        with contextlib.ExitStack() as patches:
            patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if failure == "capture":
                patches.enter_context(mock.patch.object(module.PollSelector, "select", fail_capture))
            if failure == "clock" or post_eof:
                patches.enter_context(mock.patch.object(module, "validator_child_has_exited", observe))
                patches.enter_context(mock.patch.object(module, "time", monotonic=clock, sleep=time.sleep))
            if deadline and not post_eof:
                patches.enter_context(mock.patch.object(module, "VALIDATOR_TIMEOUT_SECONDS", 0))
            patches.enter_context(mock.patch.object(module.subprocess, "Popen", launch))
            patches.enter_context(mock.patch.object(module, "retire_validator_members", inspect_group))
            patches.enter_context(mock.patch.object(original_popen, "wait", wait_then_fail))
            try:
                module.validate_desktop_file(applications_fd, temporary_name)
            except (OSError, module.LauncherError) as error:
                if deadline:
                    if (type(error) is not module.TemporaryLauncherError
                            or str(error) != "desktop-file-validate exceeded the ten-second safety limit"):
                        raise AssertionError(f"validator lost its deadline: {failure}") from error
                elif error is not expected:
                    raise AssertionError(f"validator lost its first failure: {failure}") from error
            else:
                raise AssertionError("validator accepted a failed wait")
        scans = 1 if failure in ("capture", "group", "timeout-group") else 2
        if failure == "wait":
            scans = 4
        prefix = {"capture": ["capture"], "clock": ["pending", "clock"]}.get(failure, [])
        if post_eof:
            prefix = ["pending", "clock", "stop"]
        if events != prefix + ["group"] * scans + ["wait"]:
            raise AssertionError(f"validator injections not reached in order: {events}")
        child, = children
        if child.returncode is None or not child.stdout.closed:
            raise AssertionError("validator did not reap its child and close its pipe")
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                real_wait(child, timeout=2)
            if not child.stdout.closed:
                child.stdout.close()

module.VALIDATOR_TIMEOUT_SECONDS = original_validator_timeout
module.shutil.which = original_which
os.close(applications_fd)

partial_root = test_root / "partial-file"
partial_root.mkdir(mode=0o700)
partial_fd = os.open(partial_root, module.directory_open_flags())
original_write = module.os.write
original_unlink = module.os.unlink


def fail_write(_descriptor: int, _content: object) -> int:
    raise OSError(errno.ENOSPC, "injected primary write failure")


def fail_partial_unlink(name: str, *args: object, **kwargs: object) -> None:
    if name.startswith(".probe."):
        raise OSError(errno.EACCES, "injected secondary cleanup failure")
    original_unlink(name, *args, **kwargs)


module.os.write = fail_write
module.os.unlink = fail_partial_unlink
cleanup_diagnostic = io.StringIO()
try:
    with contextlib.redirect_stderr(cleanup_diagnostic):
        module.create_temporary_file(partial_fd, ".probe.", ".tmp", b"content")
except OSError as error:
    if error.errno != errno.ENOSPC:
        raise
else:
    raise SystemExit(1)
finally:
    module.os.unlink = original_unlink
    module.os.write = original_write
    os.close(partial_fd)
if "unable to remove a partial launcher temporary file" not in cleanup_diagnostic.getvalue():
    raise SystemExit(1)
partial_files = list(partial_root.iterdir())
if len(partial_files) != 1:
    raise SystemExit(1)
partial_files[0].unlink()
PYTHON_BOUNDED_DEPENDENCIES
}

test_installer_stale_mount_boundaries() {
    assert_status 0 'stale cleanup preserves unverified mount boundaries' \
        python3 -I -B - \
        "${COPIED_PROJECT}/private-launcher-manager.py" \
        "${TEST_ROOT}/installer-stale-mounts" \
        "${COPIED_PROJECT}/download-video-gui.sh" <<'PYTHON_STALE_MOUNTS'
import importlib.util
import io
import os
import pathlib
import sys
from unittest.mock import patch

helper_path, test_root_raw, launcher_target = sys.argv[1:]
test_root = pathlib.Path(test_root_raw)
test_root.mkdir(mode=0o700)
spec = importlib.util.spec_from_file_location("private_launcher_manager", helper_path)
if spec is None or spec.loader is None:
    raise SystemExit(70)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def make_stage(launcher: pathlib.Path, stage_name: str) -> pathlib.Path:
    stage = launcher / stage_name
    stage.mkdir(parents=True, mode=0o700)
    (stage / "launch").symlink_to(launcher_target)
    return stage


launcher = test_root / "different-mount"
stage = make_stage(launcher, ".install.0123456789abcdef01234567")
parent_identity, stage_identity = launcher.stat(), stage.stat()
observed_roles: set[str] = set()
original_mount_id = module.descriptor_mount_id


def observe_mount_role(descriptor: int) -> str:
    identity = os.fstat(descriptor)
    if os.path.samestat(identity, parent_identity):
        role = "parent"
    elif os.path.samestat(identity, stage_identity):
        role = "stage"
    else:
        raise AssertionError("mount observation used an unrelated descriptor")
    observed_roles.add(role)
    return role


def mismatched_mount_id(descriptor: int) -> int:
    return 100 if observe_mount_role(descriptor) == "parent" else 101


launcher_fd = os.open(launcher, module.directory_open_flags())
module.descriptor_mount_id = mismatched_mount_id
try:
    module.remove_stale_artifacts(None, launcher_fd, None)
finally:
    module.descriptor_mount_id = original_mount_id
    os.close(launcher_fd)
if observed_roles != {"parent", "stage"}:
    raise AssertionError("different-mount comparison was not exercised on both directories")
if not (stage / "launch").is_symlink():
    raise SystemExit(1)

launcher = test_root / "unknown-mount"
stage = make_stage(launcher, ".install.Ab12Cd34")
parent_identity, stage_identity = launcher.stat(), stage.stat()
observed_roles.clear()


def unknown_mount_id(descriptor: int) -> None:
    observe_mount_role(descriptor)
    return None


launcher_fd = os.open(launcher, module.directory_open_flags())
try:
    # Model open's newline conversion so a default text reader would hide CR.
    def fdinfo_open(filename, **options):
        if filename != f"/proc/self/fdinfo/{launcher_fd}":
            raise AssertionError("unexpected launcher descriptor")
        return io.StringIO(record, newline=options.get("newline"))

    for record, expected in (
        ("pos:\t0\nmnt_id:\t17\nino:\t1\n", 17), ("mnt_id:\t0\n", 0),
        ("ino:\t1\n", None), ("mnt_id:\t17", None), ("mnt_id:\t17\nino:\t1", None),
        ("mnt_id:\t17\r", None), ("mnt_id:\t17\r\n", None), ("mnt_id:\t17\nino:\t1\r\n", None),
        ("mnt_id:\t1_7\n", None), ("mnt_id:\t+17\n", None),
        ("mnt_id:\t17\nmnt_id:\t17\n", None), ("mnt_id:\t0\nmnt_id:\t17\n", None),
    ):
        with patch.object(module, "open", fdinfo_open, create=True):
            actual = module.descriptor_mount_id(launcher_fd)
        if type(actual) is not type(expected) or actual != expected:
            raise AssertionError(("unexpected launcher mount identity", record, actual))

    module.descriptor_mount_id = unknown_mount_id
    real_listdir = os.listdir

    def checked_listdir(fd):
        if os.path.samestat(os.fstat(fd), stage_identity):
            raise AssertionError("inspected a stage with unknown mount identity")
        return real_listdir(fd)

    with patch.object(module.os, "listdir", checked_listdir):
        module.remove_stale_artifacts(None, launcher_fd, None)
finally:
    module.descriptor_mount_id = original_mount_id
    os.close(launcher_fd)
# Either unknown operand is sufficient to preserve the stage.
if not observed_roles:
    raise AssertionError("unknown-mount observation was not exercised on a fixture directory")
if not (stage / "launch").is_symlink():
    raise SystemExit(1)
PYTHON_STALE_MOUNTS
}

test_installer_uninstall_lifecycle() {
    assert_status 0 'uninstall existing launcher' \
        env XDG_DATA_HOME="${DATA_HOME}" \
        bash "${COPIED_PROJECT}/install-gui.sh" uninstall
    assert_text_contains "${ASSERT_OUTPUT}" 'Launcher removed:' \
        'existing launcher removal message'
    [[ ! -e ${DESKTOP_FILE} && ! -L ${DESKTOP_FILE} ]] \
        || fail 'The desktop launcher was not removed.'
    [[ ! -e ${LAUNCHER_LINK} && ! -L ${LAUNCHER_LINK} ]] \
        || fail 'The stable launcher link was not removed.'
    [[ ! -e ${ICON_FILE} && ! -L ${ICON_FILE} ]] \
        || fail 'The dedicated per-user application icon was not removed.'

    # Scenario: uninstall removes only exact current/legacy temporary namespaces
    # and preserves close names or impossible directory types.
    mkdir -p -- \
        "${LAUNCHER_DIR}/.install.Ab12Cd34" \
        "${LAUNCHER_DIR}/.install.0123456789abcdef01234567" \
        "${LAUNCHER_DIR}/.install.personal" \
        "${LAUNCHER_DIR}/.validate.Ab12Cd34.desktop" \
        "${LAUNCHER_DIR}/.launch.fedcbafedcbafedcbafedcba.backup" \
        "${APPLICATION_DIR}/.yt-dlp-aria2-downloader.abcdefabcdefabcdefabcdef.desktop" \
        "${APPLICATION_DIR}/.yt-dlp-aria2-downloader.Zy98Xw76.tmp" \
        "${APPLICATION_DIR}/.yt-dlp-aria2-downloader.fedcbafedcbafedcbafedcba.backup" \
        "${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.abcdefabcdefabcdefabcdef.tmp" \
        "${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.fedcbafedcbafedcbafedcba.backup"
    : >"${LAUNCHER_DIR}/.install.personal/keep"
    : >"${LAUNCHER_DIR}/.validate.Ab12Cd34.desktop/keep"
    : >"${LAUNCHER_DIR}/.launch.fedcbafedcbafedcbafedcba.backup/keep"
    : >"${APPLICATION_DIR}/.yt-dlp-aria2-downloader.abcdefabcdefabcdefabcdef.desktop/keep"
    : >"${APPLICATION_DIR}/.yt-dlp-aria2-downloader.Zy98Xw76.tmp/keep"
    : >"${APPLICATION_DIR}/.yt-dlp-aria2-downloader.fedcbafedcbafedcbafedcba.backup/keep"
    : >"${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.abcdefabcdefabcdefabcdef.tmp/keep"
    : >"${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.fedcbafedcbafedcbafedcba.backup/keep"
    : >"${LAUNCHER_DIR}/.validate.Zy98Xw76.desktop"
    : >"${LAUNCHER_DIR}/.launch.0123456789abcdef01234567.backup"
    : >"${APPLICATION_DIR}/.yt-dlp-aria2-downloader.Ab12Cd34.tmp"
    : >"${APPLICATION_DIR}/.yt-dlp-aria2-downloader.0123456789abcdef01234567.desktop"
    : >"${APPLICATION_DIR}/.yt-dlp-aria2-downloader.0123456789abcdef01234567.backup"
    : >"${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.Ab12Cd34.tmp"
    : >"${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.0123456789abcdef01234567.tmp"
    : >"${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.0123456789abcdef01234567.backup"
    assert_status 0 'uninstall cleans stale installer artifacts' \
        env XDG_DATA_HOME="${DATA_HOME}" \
        bash "${COPIED_PROJECT}/install-gui.sh" uninstall
    local stale_path
    for stale_path in \
        "${LAUNCHER_DIR}/.install.Ab12Cd34" \
        "${LAUNCHER_DIR}/.install.0123456789abcdef01234567" \
        "${LAUNCHER_DIR}/.validate.Zy98Xw76.desktop" \
        "${LAUNCHER_DIR}/.launch.0123456789abcdef01234567.backup" \
        "${APPLICATION_DIR}/.yt-dlp-aria2-downloader.Ab12Cd34.tmp" \
        "${APPLICATION_DIR}/.yt-dlp-aria2-downloader.0123456789abcdef01234567.desktop" \
        "${APPLICATION_DIR}/.yt-dlp-aria2-downloader.0123456789abcdef01234567.backup" \
        "${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.Ab12Cd34.tmp" \
        "${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.0123456789abcdef01234567.tmp" \
        "${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.0123456789abcdef01234567.backup"; do
        [[ ! -e ${stale_path} && ! -L ${stale_path} ]] \
            || fail "An exact stale installer artifact remained: ${stale_path}"
    done
    local preserved_decoy
    for preserved_decoy in \
        "${LAUNCHER_DIR}/.install.personal/keep" \
        "${LAUNCHER_DIR}/.validate.Ab12Cd34.desktop/keep" \
        "${LAUNCHER_DIR}/.launch.fedcbafedcbafedcbafedcba.backup/keep" \
        "${APPLICATION_DIR}/.yt-dlp-aria2-downloader.abcdefabcdefabcdefabcdef.desktop/keep" \
        "${APPLICATION_DIR}/.yt-dlp-aria2-downloader.Zy98Xw76.tmp/keep" \
        "${APPLICATION_DIR}/.yt-dlp-aria2-downloader.fedcbafedcbafedcbafedcba.backup/keep" \
        "${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.abcdefabcdefabcdefabcdef.tmp/keep" \
        "${DATA_HOME}/icons/hicolor/scalable/apps/.yt-dlp-aria2-downloader.fedcbafedcbafedcbafedcba.backup/keep"; do
        [[ -f ${preserved_decoy} ]] \
            || fail "Stale cleanup removed the decoy: ${preserved_decoy}"
    done

    assert_status 0 'repeat uninstall without launcher' \
        env XDG_DATA_HOME="${DATA_HOME}" \
        bash "${COPIED_PROJECT}/install-gui.sh" uninstall
    assert_text_contains "${ASSERT_OUTPUT}" 'No launcher is installed at:' \
        'idempotent uninstall message'
}

main() {
    test_installer_directory_descriptor_ownership
    test_installer_initial_installation
    test_installer_reinstallation
    test_installer_source_directory_bytes
    test_installer_source_layout_update
    test_installer_failure_modes
    test_installer_ancestor_directory_policy
    test_installer_uninstall_symlink_boundaries
    test_installer_uninstall_anchor_race
    test_installer_install_anchor_race
    test_installer_install_branch_races
    test_installer_concurrent_transactions
    test_installer_transaction_rollbacks
    test_validator_descendant_quiescence
    test_installer_signal_supervision
    test_installer_final_revalidation
    test_installer_allocation_failure_cleanup
    test_installer_bounded_dependencies
    test_installer_stale_mount_boundaries
    test_installer_uninstall_lifecycle
    printf 'Installer integration tests passed.\n'
}

main "$@"
