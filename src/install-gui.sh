#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : src/install-gui.sh
# Purpose     : Install or remove the per-user desktop launcher and icon.
# ==============================================================================

set -euo pipefail
# Only the documented lowercase actions may install or remove a launcher.
shopt -u nocasematch
umask 077

readonly APP_ID='yt-dlp-aria2-downloader'
readonly SCRIPT_NAME="${0##*/}"
INSTALLER_HELPER_PID=''
INSTALLER_HELPER_PHASE=idle
INSTALLER_DEFERRED_SIGNAL=''
INSTALLER_REQUESTED_EXIT_STATUS=''

# A failed diagnostic must not replace the refusal. Only the writer may
# receive SIGPIPE when the caller has stopped reading.
installer_stderr() {
    (printf '%s\n' "$@" >&2) || :
}

usage() {
    installer_stderr 'Usage:' "  ${SCRIPT_NAME} install" "  ${SCRIPT_NAME} uninstall"
}

resolve_script_dir() {
    local output_variable=$1
    local source=${BASH_SOURCE[0]}
    local path
    local script_dir

    if [[ ${source} != */* ]]; then
        if [[ -e ./${source} ]]; then
            source="./${source}"
        else
            source=$(type -P -- "${source}" && printf '.') || return 1
            [[ ${source} == *$'\n.' ]] || return 1
            source=${source%$'\n.'}
        fi
    fi
    # Keep terminal newlines in both the resolved filename and its parent.
    path=$(realpath -e -- "${source}" && printf '.') || return 1
    [[ ${path} == *$'\n.' ]] || return 1
    path=${path%$'\n.'}
    [[ ${path} == /* ]] || return 1
    script_dir=${path%/*}
    script_dir=${script_dir:-/}
    printf -v "${output_variable}" '%s' "${script_dir}" || return 1
    return 0
}

validate_install_environment() {
    if [[ -z ${HOME:-} && -z ${XDG_DATA_HOME:-} ]]; then
        installer_stderr 'Error: HOME or XDG_DATA_HOME must be defined.'
        exit 1
    fi
}

require_installer_commands() {
    local command_name=''

    for command_name in python3 realpath; do
        if ! command -v "${command_name}" >/dev/null 2>&1; then
            installer_stderr "Error: required command \"${command_name}\" was not found."
            exit 127
        fi
    done
}

validate_install_arguments() {
    if (($# != 1)); then
        usage
        exit 2
    fi
}

initialize_install_paths() {
    local resolve_status=0
    local data_home=''

    set +e
    resolve_script_dir SCRIPT_DIR
    resolve_status=$?
    set -e
    if ((resolve_status != 0)); then
        installer_stderr 'Error: unable to resolve the script directory.'
        exit 1
    fi
    readonly SCRIPT_DIR
    readonly GUI_SCRIPT="${SCRIPT_DIR}/download-video-gui.sh"
    readonly ICON_SOURCE="${SCRIPT_DIR%/src}/packaging/icons/${APP_ID}.svg"
    readonly PRIVATE_LAUNCHER_HELPER="${SCRIPT_DIR}/private-launcher-manager.py"

    data_home=${XDG_DATA_HOME:-${HOME}/.local/share}
    if [[ ${data_home} != /* ]]; then
        installer_stderr "Error: the XDG data path must resolve to an absolute path: ${data_home}"
        exit 1
    fi
    if [[ ${data_home} == / ]]; then
        installer_stderr 'Error: refusing the filesystem root as XDG data home.'
        exit 1
    fi
    readonly DATA_HOME=${data_home}
    readonly LAUNCHER_LINK="${DATA_HOME}/${APP_ID}/launch"
}

validate_launcher_target() {
    if [[ ! -x ${GUI_SCRIPT} ]]; then
        installer_stderr "Error: ${GUI_SCRIPT} is absent or not executable."
        exit 1
    fi

    if [[ ${LAUNCHER_LINK} == *'%'* || ${LAUNCHER_LINK} == *'='* ||
        ${LAUNCHER_LINK} == *$'\n'* || ${LAUNCHER_LINK} == *$'\r'* ]]; then
        installer_stderr \
            "Error: the XDG data path cannot be represented safely in a desktop Exec key: ${LAUNCHER_LINK}"
        exit 1
    fi

}

validate_private_launcher_helper() {
    if [[ -L ${PRIVATE_LAUNCHER_HELPER} ||
        ! -f ${PRIVATE_LAUNCHER_HELPER} ||
        ! -r ${PRIVATE_LAUNCHER_HELPER} ]]; then
        installer_stderr "Error: private launcher helper is missing or unsafe: ${PRIVATE_LAUNCHER_HELPER}"
        return 1
    fi
}

installer_helper_is_direct_child() {
    local pid=$1 output_variable=$2
    local -a stat_record=() process_fields=()

    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 1
    [[ -r /proc/${pid}/stat ]] || return 2
    # Linux comm can contain both LF and ") ". Only split the fields after
    # the last delimiter of a complete record.
    if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${stat_record[0]-} != "${pid} ("*") "*$'\n' ]]; then
        return 2
    fi
    IFS=' ' read -r -a process_fields <<<"${stat_record[0]##*) }" || return 2
    ((${#process_fields[@]} >= 20)) || return 2
    [[ ${process_fields[1]} == "${BASHPID}" ]] || return 1
    [[ ${process_fields[19]} =~ ^[0-9]+$ ]] || return 2
    printf -v "${output_variable}" '%s' "${process_fields[19]}" || return 2
}

terminate_installer_helper_if_child() {
    local probe_status=0 helper_start='' wrapper_pid=${BASHPID}

    [[ -n ${INSTALLER_HELPER_PID} ]] || return 1
    # One fresh observation after an unreadable record. A known non-child
    # or a second inconclusive read never authorizes a signal.
    # shellcheck disable=SC2310 # The probe distinguishes absence from read failure.
    installer_helper_is_direct_child "${INSTALLER_HELPER_PID}" helper_start || probe_status=$?
    if ((probe_status == 2)); then
        # shellcheck disable=SC2310 # Delivery requires a positive result.
        installer_helper_is_direct_child "${INSTALLER_HELPER_PID}" helper_start || return 1
    elif ((probe_status != 0)); then
        return 1
    fi

    # A background child may inherit SIGINT ignored before Python installs its
    # handlers. TERM is the reliable internal cancellation signal; the wrapper
    # still returns the caller's original conventional status.
    # Pin delivery before checking parent and start again. A reused PID
    # must never redirect TERM, even if the child exits after this check.
    python3 -I -B - "${INSTALLER_HELPER_PID}" "${wrapper_pid}" "${helper_start}" <<'PY_INSTALLER_TERM'
import os
import signal
import sys

pid, parent, start = map(int, sys.argv[1:])
try:
    if pid == os.getpid() or parent != os.getppid():
        sys.exit(3)
    descriptor = os.pidfd_open(pid)
    try:
        with open(f"/proc/{pid}/stat", "rb") as stream:
            record = stream.read()
        fields = record.rsplit(b") ", 1)[1].split()
        if not record.startswith(b"%d (" % pid) or not record.endswith(b"\n") or len(fields) < 20:
            sys.exit(2)
        if int(fields[1]) != parent or int(fields[19]) != start:
            sys.exit(3)
        signal.pidfd_send_signal(descriptor, signal.SIGTERM)
    finally:
        os.close(descriptor)
except (AttributeError, IndexError, OSError, ValueError, OverflowError):
    sys.exit(2)
PY_INSTALLER_TERM
}

set_installer_shutdown_traps() {
    trap 'request_installer_shutdown HUP 129' HUP
    trap 'request_installer_shutdown INT 130' INT
    trap 'request_installer_shutdown TERM 143' TERM
}

cancel_registered_installer_helper() {
    # The first signal already owns the status and the helper has started.
    # Ignore repeats before forking the sender so it inherits protection
    # even before Python starts. The original helper must never inherit it.
    trap '' HUP INT TERM
    # shellcheck disable=SC2310 # A failed identity check must still lead back to wait.
    terminate_installer_helper_if_child || true
    set_installer_shutdown_traps
}

request_installer_shutdown() {
    local signal_name=$1
    local exit_status=$2

    # The first request owns the conventional status. Repeated catchable
    # signals remain ignored while the Python helper completes its rollback.
    if [[ -n ${INSTALLER_REQUESTED_EXIT_STATUS} ]]; then
        return 0
    fi
    INSTALLER_REQUESTED_EXIT_STATUS=${exit_status}

    case ${INSTALLER_HELPER_PHASE} in
        starting) INSTALLER_DEFERRED_SIGNAL=${signal_name} ;;
        waiting) cancel_registered_installer_helper ;;
        *) exit "${exit_status}" ;;
    esac
}

run_private_launcher_helper() {
    local -
    local helper_status=0
    local completed_pid

    # Bash can return a monitored job's stop status even with wait -f
    # when resume and exit race. Disable job control before the fork and
    # restore the caller's options on return.
    set +m
    INSTALLER_HELPER_PHASE=starting
    python3 -I -B "${PRIVATE_LAUNCHER_HELPER}" "$@" &
    INSTALLER_HELPER_PID=$!
    INSTALLER_HELPER_PHASE=waiting

    # During the waiting phase the handler already tries cancellation.
    # Only a signal deferred during registration needs an attempt here.
    if [[ -n ${INSTALLER_DEFERRED_SIGNAL} ]]; then
        cancel_registered_installer_helper
    fi

    while true; do
        helper_status=0
        # Distinguish a collected status from a trapped signal that
        # interrupted the wait with the same code.
        # Job control is already off. With -f, Bash 5.3.15 can loop inside
        # wait after SIGKILL, reporting a missing process without returning.
        wait -p completed_pid "${INSTALLER_HELPER_PID}" || helper_status=$?
        if [[ -v completed_pid ]]; then
            break
        fi
        if ((helper_status <= 128)); then
            installer_stderr 'Error: unable to collect the launcher helper status.'
            helper_status=1
            break
        fi
    done
    INSTALLER_HELPER_PID=''
    INSTALLER_HELPER_PHASE=idle

    if [[ -n ${INSTALLER_REQUESTED_EXIT_STATUS} ]]; then
        return "${INSTALLER_REQUESTED_EXIT_STATUS}"
    fi
    case ${helper_status} in
        0) return 0 ;;
        129 | 130 | 137 | 143)
            installer_stderr "Error: launcher helper returned status ${helper_status}. Check the launcher files before retrying."
            ;;
        *) ;;
    esac
    return 1
}

is_supported_install_platform() (
    local machine='' rpm_arch=''
    grep -Eqx 'ID=(fedora|"fedora")' /etc/os-release || return 1
    grep -Eqx 'VERSION_ID=(45|"45")' /etc/os-release || return 1
    machine=$(uname -m) || return 1
    rpm_arch=$(rpm --eval '%{_arch}') || return 1
    [[ ${machine} == x86_64 && ${rpm_arch} == x86_64 ]]
)

install_launcher() {
    # shellcheck disable=SC2310 # Check before creating the launcher or its directories.
    if ! is_supported_install_platform; then
        installer_stderr 'Error: launcher installation requires Fedora 45 x86_64.'
        return 69
    fi
    validate_launcher_target
    validate_private_launcher_helper
    run_private_launcher_helper install \
        --data-home "${DATA_HOME}" \
        --launcher-target "${GUI_SCRIPT}" \
        --icon-source "${ICON_SOURCE}"
}

uninstall_launcher() {
    validate_private_launcher_helper
    run_private_launcher_helper uninstall \
        --data-home "${DATA_HOME}"
}

dispatch_install_action() {
    case $1 in
        install) install_launcher ;;
        uninstall) uninstall_launcher ;;
        *)
            usage
            exit 2
            ;;
    esac
}

main() {
    set_installer_shutdown_traps

    validate_install_environment
    require_installer_commands
    validate_install_arguments "$@"
    initialize_install_paths
    dispatch_install_action "$1"
}

main "$@"
