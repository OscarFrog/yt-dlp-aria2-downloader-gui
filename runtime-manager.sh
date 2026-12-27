#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : runtime-manager.sh
# Purpose     : Manage verified per-user yt-dlp and Deno runtimes.
# ==============================================================================

# Predicates in this script are intentionally called from if/!/&&/|| contexts.
# Do not use errexit here: Bash suppresses -e inside functions used as predicates,
# which makes behavior depend on the caller. Every fallible operation below is
# checked explicitly instead; nounset and pipefail remain enabled.
set -uo pipefail
# Write to the private files just created by mktemp. Keep large probe
# replies out of child environments even if the caller set allexport.
set +aC
# Match journal fields, link names and staging globs exactly even when
# the caller exports interactive shell options.
set +f
unset GLOBIGNORE
shopt -u nocasematch nocaseglob failglob dotglob lastpipe
umask 077

readonly APP_ID='yt-dlp-aria2-downloader'
readonly RUNTIME_OWNER_SENTINEL='.package-runtime-owner-v1'
readonly DENO_RELEASE_REPOSITORY='denoland/deno'
readonly DEFAULT_YTDLP_CHANNEL='stable'
readonly ENGINE_RUNTIME_CONTRACT_VERSION='1'
readonly RUNTIME_PROBE_MAX_BYTES=262144
readonly RUNTIME_DIAGNOSTIC_MAX_CHARS=16384
readonly RUNTIME_IDENTITY_PATTERN='^([0123456789]+:){2}[0123456789abcdef]+:([0123456789]+:){3}-?[0123456789]+\.[0123456789]{9}:-?[0123456789]+\.[0123456789]{9}$'
# Abort a stalled transfer early and let a slow but steady one finish.
readonly CURL_STALL_BYTES_PER_SECOND=1024
readonly CURL_STALL_SECONDS=30

LOCK_FD=''
VALIDATED_YTDLP_VERSION=''
VALIDATED_DENO_VERSION=''
VALIDATED_YTDLP_PATH=''
VALIDATED_DENO_PATH=''
VALIDATED_YTDLP_IDENTITY=''
VALIDATED_DENO_IDENTITY=''

# Final recovery can revisit a failed activation after probing another
# version. Allow local retries, but never fetch that version again in this run.
YTDLP_FAILED_ACTIVATION_VERSION=''
DENO_FAILED_ACTIVATION_VERSION=''

# Track only this invocation's temporary inodes; no startup scan can prove that
# another runtime probe or updater has stopped using an old-looking pathname.
RUNTIME_CLEANUP_OWNER_BASHPID=${BASHPID}
RUNTIME_TEMP_REGISTRATION_ACTIVE=false
RUNTIME_REQUESTED_EXIT_STATUS=''
declare -A RUNTIME_TEMP_PATHS=()
declare -A RUNTIME_TEMP_IDENTITIES=()
declare -A RUNTIME_TEMP_FDS=()
declare -A RUNTIME_TEMP_KINDS=()

request_runtime_shutdown() {
    local requested_status=$1

    if [[ -z ${RUNTIME_REQUESTED_EXIT_STATUS} ]]; then
        RUNTIME_REQUESTED_EXIT_STATUS=${requested_status}
    fi
    [[ ${RUNTIME_TEMP_REGISTRATION_ACTIVE} == true ]] && return 0
    # A second signal inside EXIT must not skip the three slots and unlock.
    trap '' HUP INT TERM
    exit "${RUNTIME_REQUESTED_EXIT_STATUS}"
}

finish_runtime_temp_registration() {
    RUNTIME_TEMP_REGISTRATION_ACTIVE=false
    if [[ -n ${RUNTIME_REQUESTED_EXIT_STATUS} ]]; then
        trap '' HUP INT TERM
        exit "${RUNTIME_REQUESTED_EXIT_STATUS}"
    fi
    return 0
}

register_runtime_temporary() {
    local slot=$1
    local path=$2
    local kind=$3
    local temporary_fd=''
    local fd_path=''
    local opened_identity=''
    local current_identity=''
    local owner=''

    [[ -z ${RUNTIME_TEMP_PATHS[${slot}]:-} ]] || return 70
    case ${kind} in
        directory) [[ -d ${path} && ! -L ${path} ]] ;;
        regular-file) [[ -f ${path} && ! -L ${path} ]] ;;
        *) return 70 ;;
    esac || {
        warning 'preserving an unauthenticated runtime temporary path.'
        return 73
    }
    exec {temporary_fd}<"${path}" || {
        warning 'unable to open a runtime temporary path for registration.'
        return 73
    }
    fd_path="/proc/${BASHPID}/fd/${temporary_fd}"
    opened_identity=$(LC_ALL=C exec_runtime_temporary_tool stat -Lc '%d:%i' -- "${fd_path}" 2>/dev/null) || opened_identity=''
    current_identity=$(LC_ALL=C exec_runtime_temporary_tool stat -c '%d:%i' -- "${path}" 2>/dev/null) || current_identity=''
    owner=$(LC_ALL=C exec_runtime_temporary_tool stat -Lc '%u' -- "${fd_path}" 2>/dev/null) || owner=''
    if [[ ! ${opened_identity} =~ ^[0123456789]+:[0123456789]+$ ||
        ${opened_identity} != "${current_identity}" || ${owner} != "${EUID}" ||
        -L ${path} ]]; then
        exec {temporary_fd}>&- || true
        warning 'preserving an unauthenticated runtime temporary path.'
        return 73
    fi
    RUNTIME_TEMP_PATHS[${slot}]=${path}
    RUNTIME_TEMP_IDENTITIES[${slot}]=${opened_identity}
    RUNTIME_TEMP_FDS[${slot}]=${temporary_fd}
    RUNTIME_TEMP_KINDS[${slot}]=${kind}
    return 0
}

# Negative Bash file tests also cover failed lookups. Only ENOENT from
# a successful probe permits treating a reserved name as absent.
runtime_entry_is_absent() {
    local path=$1
    local inspection=''

    inspection=$(
        run_child python3 -I -S -B - "${path}" 2>/dev/null <<'PY_RUNTIME_ABSENCE'
import os
import sys

try:
    os.lstat(sys.argv[1])
except FileNotFoundError:
    print("absent")
except OSError:
    raise SystemExit(1) from None
else:
    raise SystemExit(1)
PY_RUNTIME_ABSENCE
    ) || return 1
    [[ ${inspection} == absent ]]
}

runtime_temporary_matches() {
    local path=$1
    local expected=$2
    local current_identity=''

    if ! current_identity=$(LC_ALL=C exec_runtime_temporary_tool stat -c '%d:%i' -- "${path}" 2>/dev/null) \
        || [[ ! ${current_identity} =~ ^[0123456789]+:[0123456789]+$ ]]; then
        warning 'unable to verify runtime temporary identity; preserving the entry.'
        return 1
    fi
    if [[ -L ${path} || ${current_identity} != "${expected}" ]]; then
        warning "preserving an identity-changed runtime temporary path: ${path}"
        return 1
    fi
    return 0
}

remove_runtime_temporary() {
    local slot=$1
    local path=${RUNTIME_TEMP_PATHS[${slot}]:-}
    local temporary_fd=${RUNTIME_TEMP_FDS[${slot}]:-}
    local removal_flags=-f
    local removal_status=0

    [[ -n ${path} ]] || return 0
    # Keep EXIT from retrying a failed shutdown or removal while the slot
    # still names the temporary. Retire the descriptor and registration first.
    RUNTIME_TEMP_REGISTRATION_ACTIVE=true
    if [[ -e ${path} || -L ${path} ]]; then
        if ! runtime_temporary_matches "${path}" "${RUNTIME_TEMP_IDENTITIES[${slot}]}"; then
            removal_status=1
        elif [[ ${slot} == gpg ]] \
            && ! run_timed 5 gpgconf --homedir "${path}" --kill gpg-agent \
                >/dev/null 2>&1; then
            warning "preserving the temporary GnuPG home because agent shutdown failed: ${path}"
            removal_status=1
        # Revalidate after external commands while the descriptor prevents
        # inode reuse. A failed inspection never authorizes removal.
        elif ! runtime_temporary_matches "${path}" "${RUNTIME_TEMP_IDENTITIES[${slot}]}"; then
            removal_status=1
        else
            [[ ${RUNTIME_TEMP_KINDS[${slot}]} != directory ]] || removal_flags=-rf
            if ! retire_runtime_path "${removal_flags}" -- "${path}"; then
                warning 'unable to remove a runtime temporary path.'
                removal_status=1
            fi
        fi
    elif ! runtime_entry_is_absent "${path}"; then
        warning 'unable to confirm removal of a runtime temporary path.'
        removal_status=1
    fi
    if [[ -n ${temporary_fd} ]]; then
        exec {temporary_fd}>&- || removal_status=1
    fi
    unset 'RUNTIME_TEMP_PATHS['"${slot}"']' \
        'RUNTIME_TEMP_IDENTITIES['"${slot}"']' \
        'RUNTIME_TEMP_FDS['"${slot}"']' \
        'RUNTIME_TEMP_KINDS['"${slot}"']'
    finish_runtime_temp_registration
    return "${removal_status}"
}

cleanup_runtime_manager() {
    # Keep the trap's deferral flag local, including for external cleanup tools.
    local +x status=$? RUNTIME_TEMP_REGISTRATION_ACTIVE=true

    # Command substitutions inherit shell state, but cannot release the parent
    # manager's lock or remove its bootstrap files when their own probe exits.
    [[ ${BASHPID} == "${RUNTIME_CLEANUP_OWNER_BASHPID}" ]] || return 0
    # A late request must not interrupt temporary retirement or lock release.
    trap '' HUP INT TERM
    trap - EXIT
    # Keep the status that brought us here. A request received during
    # handoff must not be replayed between slots or before unlock.
    local RUNTIME_REQUESTED_EXIT_STATUS=''
    remove_runtime_temporary staged || true
    remove_runtime_temporary gpg || true
    remove_runtime_temporary work || true
    release_runtime_lock
    exit "${status}"
}

install_runtime_staged_file() {
    local candidate=$1
    local staged=$2
    local install_status=0

    [[ -z ${RUNTIME_TEMP_PATHS[staged]:-} ]] || return 70
    # A reused PID can name residue from an earlier manager. Even a failed
    # install must not register an existing entry as this transaction's file.
    if [[ -e ${staged} || -L ${staged} ]]; then
        error 'runtime staging path is already occupied; preserving the existing entry.'
        return 73
    fi
    # GNU install replaces its destination inode. Record only the completed or
    # interrupted install result, before replaying any deferred signal.
    RUNTIME_TEMP_REGISTRATION_ACTIVE=true
    install -m 0755 -T -- "${candidate}" "${staged}" || install_status=$?
    if [[ -e ${staged} || -L ${staged} ]]; then
        register_runtime_temporary staged "${staged}" regular-file \
            || install_status=73
    elif ((install_status == 0)); then
        install_status=73
    fi
    finish_runtime_temp_registration
    if ((install_status != 0)); then
        remove_runtime_temporary staged || true
    fi
    return "${install_status}"
}

# Isolate SIGPIPE so a diagnostic cannot interrupt cleanup or select a status.
runtime_stderr() {
    (printf '%s\n' "$@" >&2) || :
}

error() {
    runtime_stderr "Error: $*"
}

warning() {
    runtime_stderr "Warning: $*"
}

validate_bounded_uint() {
    # Numeric/version protocols admit ASCII digits, not locale collation equivalents.
    local LC_ALL=C
    local setting=$1
    local value=$2
    local minimum=$3
    local maximum=$4
    local output_variable=${5:-}
    # Preserve the diagnostic label while naming the public setting to change.
    local name=${output_variable:-${setting}}
    local normalized=''
    local numeric_value=0

    if [[ ! ${value} =~ ^0*([0-9]+)$ ]]; then
        error "${name} must be an integer between ${minimum} and ${maximum}. [RUNTIME_SETTING] Correct or unset ${setting} before retrying."
        return 1
    fi
    normalized=${BASH_REMATCH[1]}

    # All configured maxima are intentionally small. Bound digit length before
    # Bash arithmetic so a fixed-width integer overflow can never wrap into range.
    if ((${#normalized} > ${#maximum})); then
        error "${name} must be an integer between ${minimum} and ${maximum}. [RUNTIME_SETTING] Correct or unset ${setting} before retrying."
        return 1
    fi

    numeric_value=$((10#${normalized}))
    if ((numeric_value < minimum || numeric_value > maximum)); then
        error "${name} must be an integer between ${minimum} and ${maximum}. [RUNTIME_SETTING] Correct or unset ${setting} before retrying."
        return 1
    fi

    if [[ -n ${output_variable} ]]; then
        printf -v "${output_variable}" '%d' "${numeric_value}" || return 1
    fi
    return 0
}

validate_runtime_path_chain() {
    local path=$1
    local logical_path=''
    local physical_path=''
    local current_path=''
    local component=''
    local owner=''
    local root_owner=''
    local mode=''
    local mode_value=0
    local -a components=()

    if ! root_owner=$(LC_ALL=C stat -c '%u' -- / 2>/dev/null) \
        || [[ ! ${root_owner} =~ ^[0123456789]{1,10}$ ]]; then
        if [[ ${2:-required} != optional ]]; then
            error 'unable to verify filesystem root ownership for the managed runtime.'
        fi
        return 73
    fi
    if ! logical_path=$(realpath -ms -- "${path}" 2>/dev/null) \
        || ! physical_path=$(realpath -m -- "${path}" 2>/dev/null); then
        # The optional registry already reports its own warning.
        if [[ ${2:-required} != optional ]]; then
            error 'unable to verify the managed-runtime directory path.'
        fi
        return 73
    fi
    if [[ ${logical_path} != "${path}" || ${physical_path} != "${path}" ]]; then
        error "managed-runtime path is not canonical or crosses a symbolic link: ${path}"
        return 73
    fi

    IFS=/ read -r -a components <<<"${path#/}" || return 73
    for component in "${components[@]}"; do
        [[ -n ${component} ]] || continue
        current_path+="/${component}"
        [[ -e ${current_path} || -L ${current_path} ]] || continue
        if [[ -L ${current_path} || ! -d ${current_path} || ! -x ${current_path} ]]; then
            error "managed-runtime path component is not a safe directory: ${current_path}"
            return 73
        fi
        if ! owner=$(LC_ALL=C stat -c '%u' -- "${current_path}" 2>/dev/null) \
            || ! mode=$(LC_ALL=C stat -c '%a' -- "${current_path}" 2>/dev/null); then
            if [[ ${2:-required} != optional ]]; then
                error 'unable to inspect managed-runtime directory ownership or permissions.'
            fi
            return 73
        fi
        if [[ ${owner} != "${root_owner}" && ${owner} != "${EUID}" ]]; then
            error "managed-runtime path component has an unexpected owner: ${current_path}"
            return 73
        fi
        if [[ ! ${mode} =~ ^[01234567]{3,4}$ ]]; then
            error "unable to validate managed-runtime path permissions: ${current_path}"
            return 73
        fi
        mode_value=$((8#${mode}))
        if ((mode_value & 0022)); then
            if [[ ${owner} != "${root_owner}" ]] || ((! (mode_value & 01000))); then
                error "managed-runtime path component is replaceable by another user: ${current_path}"
                return 73
            fi
        fi
    done
    return 0
}

canonicalize_runtime_data_home() {
    local candidate=$1
    local output_variable=$2
    local physical_path=''

    local description=${3:-XDG_DATA_HOME}
    # Keep any trailing LF introduced by a symlink until the safety check.
    if ! physical_path=$(realpath -m -- "${candidate}" 2>/dev/null && printf '.') \
        || [[ ${physical_path} != *$'\n.' ]]; then
        if [[ ${4:-required} != optional ]]; then
            error "unable to resolve ${description}."
        fi
        return 73
    fi
    physical_path=${physical_path%$'\n.'}
    if [[ ${physical_path} != /* || ${physical_path} == / ||
        ${physical_path} == *$'\n'* || ${physical_path} == *$'\r'* ]]; then
        error "${description} did not resolve to a safe absolute non-root path."
        return 73
    fi
    # Resolve links once, validate the resulting physical chain, and use that
    # immutable spelling for every later operation. A replaced input symlink
    # therefore cannot redirect managed state after this point.
    validate_runtime_path_chain "${physical_path}" "${4:-required}" || return $?
    printf -v "${output_variable}" '%s' "${physical_path}" || return 70
    return 0
}

ensure_private_directory() {
    local path=$1
    local owner=''

    if [[ -L ${path} || (-e ${path} && ! -d ${path}) ]]; then
        error "managed-runtime path exists but is not a safe directory: ${path}"
        return 73
    fi
    if ! mkdir -p -- "${path}"; then
        error "unable to create managed-runtime directory: ${path}"
        return 73
    fi
    if [[ -L ${path} || ! -d ${path} ]]; then
        error "managed-runtime path became unsafe: ${path}"
        return 73
    fi
    owner=$(LC_ALL=C stat -c '%u' -- "${path}" 2>/dev/null) || {
        error "unable to inspect managed-runtime directory ownership: ${path}"
        return 73
    }
    if [[ ${owner} != "${EUID}" ]]; then
        error "managed-runtime directory is not owned by the current user: ${path}"
        return 73
    fi
    if ! chmod -- 00700 "${path}"; then
        error "unable to secure managed-runtime directory: ${path}"
        return 73
    fi
    return 0
}

# Defer shutdown only while this invocation owns a marker temporary. A
# completed rename transfers the file to the package cleanup protocol.
publish_runtime_marker() {
    local destination=$1
    local template=$2
    local description=$3
    local temporary=''
    local published=false
    shift 3

    RUNTIME_TEMP_REGISTRATION_ACTIVE=true
    if ! temporary=$(create_runtime_temporary --tmpdir="${destination%/*}" "${template}") \
        || [[ -z ${temporary} ]]; then
        warning "unable to create ${description}."
    else
        if [[ -n ${RUNTIME_REQUESTED_EXIT_STATUS} ]]; then
            : # Discard the unpublished file before replaying the signal.
        elif ! printf '%s\n' "$@" >"${temporary}"; then
            warning "unable to write ${description}."
        elif ! chmod -- 600 "${temporary}"; then
            warning "unable to secure ${description}."
        elif [[ -z ${RUNTIME_REQUESTED_EXIT_STATUS} ]]; then
            if mv -Tf -- "${temporary}" "${destination}"; then
                published=true
            else
                warning "unable to publish ${description}."
            fi
        fi
        if [[ ${published} != true ]]; then
            retire_runtime_path -f -- "${temporary}" || warning "unable to discard unpublished ${description}."
        fi
    fi
    finish_runtime_temp_registration
    [[ ${published} == true ]]
}

record_runtime_data_home() {
    local data_home=$1
    local registry_data_home=''
    local registry_root=''
    local managed_data_root="${data_home}/${APP_ID}"
    local marker=''
    local sentinel="${managed_data_root}/${RUNTIME_OWNER_SENTINEL}"

    # The sentinel is a non-secret ownership proof used by RPM final-removal
    # cleanup. It makes a custom marker alone insufficient to authorize deletion.
    if ! ensure_private_directory "${managed_data_root}"; then
        warning 'unable to secure managed data root; custom-XDG RPM cleanup will remain conservative.'
        return 0
    fi

    publish_runtime_marker "${sentinel}" '.runtime-owner.XXXXXXXX' \
        'runtime ownership sentinel' "app=${APP_ID}" "uid=${EUID}" \
        "home=${HOME%/}" "data=${data_home}" || return 0

    # The standard registry is a separate path when XDG_DATA_HOME is custom.
    # Anchor an initially safe symlink spelling before creating any registry
    # state, just as for the managed runtime's own data root.
    if ! canonicalize_runtime_data_home \
        "${HOME}/.local/share" registry_data_home 'runtime-location registry parent' optional; then
        warning 'unsafe runtime-location registry parent; RPM final-erase cleanup may not discover a custom XDG_DATA_HOME.'
        return 0
    fi
    registry_root="${registry_data_home}/${APP_ID}"
    marker="${registry_root}/.package-runtime-data-home-v1"
    if ! ensure_private_directory "${registry_root}"; then
        warning 'unable to create runtime-location registry; RPM final-erase cleanup may not discover a custom XDG_DATA_HOME.'
        return 0
    fi
    if ! validate_runtime_path_chain "${registry_root}" optional; then
        warning 'runtime-location registry parent changed; preserving the unverified registry.'
        return 0
    fi

    publish_runtime_marker "${marker}" '.runtime-data-home.XXXXXXXX' \
        'runtime-location marker' "${data_home}" || return 0
    return 0
}

release_runtime_lock() {
    if [[ -n ${LOCK_FD} ]]; then
        flock --unlock "${LOCK_FD}" 2>/dev/null || true
        exec {LOCK_FD}>&- || true
        LOCK_FD=''
    fi
}

runtime_lock_identity_is_safe() {
    local require_mode=$1
    local fd_path="/proc/${BASHPID}/fd/${LOCK_FD}"
    local fd_owner=''
    local fd_mode=''
    local fd_identity=''
    local path_identity=''

    [[ -n ${LOCK_FD} && -f ${fd_path} ]] || return 1
    fd_owner=$(LC_ALL=C stat -Lc '%u' -- "${fd_path}" 2>/dev/null) || return 1
    fd_mode=$(LC_ALL=C stat -Lc '%a' -- "${fd_path}" 2>/dev/null) || return 1
    fd_identity=$(LC_ALL=C stat -Lc '%d:%i' -- "${fd_path}" 2>/dev/null) || return 1
    [[ ${fd_identity} =~ ^[0123456789]+:[0123456789]+$ ]] || return 1
    [[ ${fd_owner} == "${EUID}" ]] || return 1
    [[ ${require_mode} != true || ${fd_mode} == 600 ]] || return 1

    [[ ! -L ${LOCK_FILE} && -f ${LOCK_FILE} ]] || return 1
    path_identity=$(LC_ALL=C stat -Lc '%d:%i' -- "${LOCK_FILE}" 2>/dev/null) || return 1
    [[ ${path_identity} == "${fd_identity}" ]]
}

acquire_runtime_lock() {
    local fd_path=''
    local lock_status=0

    if [[ -n ${LOCK_FD} ]]; then
        return 0
    fi
    if [[ -L ${LOCK_FILE} || (-e ${LOCK_FILE} && ! -f ${LOCK_FILE}) ]]; then
        error 'the runtime update lock exists but is not a safe regular file.'
        return 73
    fi
    # Keep open diagnostics off the caller's possibly broken stderr. Only
    # the lock descriptor, not the diagnostic redirection, must persist.
    if ! { exec {LOCK_FD}>>"${LOCK_FILE}"; } 2>/dev/null; then
        error 'unable to open the runtime update lock.'
        LOCK_FD=''
        return 73
    fi
    fd_path="/proc/${BASHPID}/fd/${LOCK_FD}"
    if ! runtime_lock_identity_is_safe false; then
        release_runtime_lock
        error 'the opened runtime update lock does not match its safe path.'
        return 73
    fi
    if ! chmod -- 600 "${fd_path}"; then
        release_runtime_lock
        error 'unable to secure the runtime update lock.'
        return 73
    fi
    if ! runtime_lock_identity_is_safe true; then
        release_runtime_lock
        error 'the runtime update lock changed while it was being secured.'
        return 73
    fi
    # flock relies on SIGALRM for its deadline. A launcher may have blocked it.
    if env --default-signal=ALRM flock --exclusive --wait "${RUNTIME_LOCK_WAIT_SECONDS}" \
        --conflict-exit-code 75 "${LOCK_FD}"; then
        lock_status=0
    else
        lock_status=$?
        release_runtime_lock
        return "${lock_status}"
    fi
    if ! runtime_lock_identity_is_safe true; then
        release_runtime_lock
        error 'unable to verify the runtime update lock after acquisition.'
        return 73
    fi
    return 0
}

# Replace the pipeline stage itself. A further waiting shell can exit on
# a group signal before the manager collects the supervised command.
exec_runtime_child() {
    [[ ${BASHPID} != "${RUNTIME_CLEANUP_OWNER_BASHPID}" ]] || return 70
    if [[ -n ${LOCK_FD:-} ]]; then
        exec {LOCK_FD}>&- || return 1
    fi
    exec "$@"
}

run_child() (
    exec_runtime_child "$@"
)

# Keep the owner responsive to shutdown while a short, single-process
# operation finishes. No extra shell should wait with a copy of the lock.
exec_runtime_temporary_tool() {
    [[ ${BASHPID} != "${RUNTIME_CLEANUP_OWNER_BASHPID}" ]] || return 70
    trap '' HUP INT TERM || return 1
    exec_runtime_child python3 -I -S -B - "$@" <<'PY_RUNTIME_TEMPORARY'
import os
import signal
import sys

# The timer survives exec. A failed operation may already have taken
# effect, so never retry or try to identify an unknown name by scanning.
signal.signal(signal.SIGALRM, signal.SIG_DFL)
signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
signal.alarm(5)
try:
    os.execvp(sys.argv[1], sys.argv[1:])
except OSError:
    raise SystemExit(73) from None
PY_RUNTIME_TEMPORARY
}

create_runtime_temporary() {
    exec_runtime_temporary_tool mktemp "$@"
}

retire_runtime_path() (
    # A recursive removal can still be making progress after five seconds.
    # Do not impose an allocation deadline on an irreversible operation.
    trap '' HUP INT TERM || return 1
    exec_runtime_child rm "$@"
)

run_timed_in_dir() (
    local seconds=$1
    local directory=$2
    shift 2

    if [[ -n ${LOCK_FD:-} ]]; then
        exec {LOCK_FD}>&- || return 1
    fi
    cd -- "${directory}" || return 1
    exec python3 -I -B "${SCRIPT_DIR}/private-process-supervisor.py" \
        --timeout "${seconds}" --grace 5 -- "$@"
)

run_curl() {
    run_child curl \
        --disable \
        --fail --location --proto '=https' --tlsv1.2 \
        --connect-timeout "${CURL_CONNECT_TIMEOUT_SECONDS}" \
        --speed-limit "${CURL_STALL_BYTES_PER_SECOND}" \
        --speed-time "${CURL_STALL_SECONDS}" \
        --max-time "${CURL_MAX_TIME_SECONDS}" \
        --retry 3 --retry-delay 1 \
        --retry-max-time "${CURL_RETRY_MAX_TIME_SECONDS}" \
        --no-progress-meter \
        "$@"
}

exec_timed() {
    local seconds=$1
    shift
    exec_runtime_child python3 -I -B "${SCRIPT_DIR}/private-process-supervisor.py" \
        --timeout "${seconds}" --grace 5 -- "$@"
}

run_timed() (
    exec_timed "$@"
)

capture_bounded_timed_output() {
    local capture_status=0
    # Replay a pending shutdown only after both children and the capture are settled.
    RUNTIME_TEMP_REGISTRATION_ACTIVE=true
    capture_bounded_timed_output_impl "$@" || capture_status=$?
    finish_runtime_temp_registration
    return "${capture_status}"
}

capture_bounded_timed_output_impl() {
    local output_variable=$1
    local probe_name=$2
    local seconds=$3
    shift 3

    local capture_file=''
    # An environment variable of the same name can still carry export.
    local +x captured_output=''
    local capture_size=''
    local LC_ALL=C read_status=0
    local producer_status=0
    local limiter_status=0
    local -a pipeline_status=()

    capture_file=$(create_runtime_temporary \
        --tmpdir="${RUNTIME_ROOT}" '.runtime-probe.XXXXXXXX' 2>/dev/null) || {
        error "unable to create a private capture for ${probe_name}."
        return 73
    }
    if [[ -n ${RUNTIME_REQUESTED_EXIT_STATUS} ]]; then
        # A fresh supervisor would have missed the cancellation during allocation.
        retire_runtime_path -f -- "${capture_file}" 2>/dev/null \
            || error "unable to remove the private capture for ${probe_name}."
        return "${RUNTIME_REQUESTED_EXIT_STATUS}"
    fi
    # A writer outside the supervised session can keep the pipe open.
    # Bound the reader itself without another waiting process. Linux keeps
    # the timer across exec. Allow the producer its five-second stop grace.
    # Bash can print the entire pipeline when the reader gets a signal.
    # Keep that diagnostic private. Producer stderr still goes to the pipe.
    {
        exec_timed "${seconds}" "$@" 2>&1 \
            | exec_runtime_child python3 -I -S -B -c '
import os
import signal
import sys

signal.signal(signal.SIGALRM, signal.SIG_DFL)
signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
signal.setitimer(signal.ITIMER_REAL, float(sys.argv[1]) + 6)
os.execlp("head", "head", "-c", sys.argv[2])
' "${seconds}" "$((RUNTIME_PROBE_MAX_BYTES + 1))" >"${capture_file}"
        pipeline_status=("${PIPESTATUS[@]}")
    } 2>/dev/null || pipeline_status=(70 70)
    producer_status=${pipeline_status[0]}
    limiter_status=${pipeline_status[1]}

    capture_size=$(run_child stat -c '%s' -- "${capture_file}" 2>/dev/null) || {
        error "unable to inspect the bounded output from ${probe_name}."
        retire_runtime_path -f -- "${capture_file}" 2>/dev/null \
            || error "unable to remove the private capture for ${probe_name}."
        return 70
    }
    if [[ ! ${capture_size} =~ ^[0-9]{1,7}$ ]]; then
        error "invalid bounded-output size from ${probe_name}."
        retire_runtime_path -f -- "${capture_file}" 2>/dev/null \
            || error "unable to remove the private capture for ${probe_name}."
        return 70
    fi
    # Read in bytes before any command substitution can join the two
    # sides of a NUL into a different version or option name.
    # Opening the file can fail with status 1, just like EOF on an empty
    # capture. Keep the redirection status separate from the read result.
    {
        IFS= read -r -d '' -n "$((RUNTIME_PROBE_MAX_BYTES + 1))" captured_output || read_status=$?
    } 2>/dev/null <"${capture_file}" || read_status=70
    retire_runtime_path -f -- "${capture_file}" 2>/dev/null || {
        error "unable to remove the private capture for ${probe_name}."
        return 70
    }
    if ((10#${capture_size} <= RUNTIME_PROBE_MAX_BYTES)); then
        if ((read_status == 0)); then
            error "invalid NUL in ${probe_name} output."
            return 65
        fi
        if ((read_status != 1 || ${#captured_output} != 10#${capture_size})); then
            error "unable to read the bounded output from ${probe_name}."
            return 70
        fi
        # The reader received SIGALRM (128 + 14) before EOF.
        if ((limiter_status == 142)); then
            error "timed out draining output from ${probe_name}."
            ((producer_status == 0)) || return "${producer_status}"
            return 124
        fi
    fi
    # Preserve the bounded text interface, including removal of trailing LF.
    captured_output=$(printf '%s' "${captured_output:0:RUNTIME_PROBE_MAX_BYTES}") || return 70
    printf -v "${output_variable}" '%s' "${captured_output}" || return 70

    if ((10#${capture_size} > RUNTIME_PROBE_MAX_BYTES)); then
        error "${probe_name} exceeded the ${RUNTIME_PROBE_MAX_BYTES}-byte output limit."
        return 65
    fi
    if ((limiter_status != 0)); then
        if [[ ${RUNTIME_REQUESTED_EXIT_STATUS} != "${limiter_status}" ]]; then
            error "unable to capture bounded output from ${probe_name}."
        fi
        return 70
    fi
    return "${producer_status}"
}

print_probe_diagnostic() {
    local +x diagnostic=$1

    [[ -n ${diagnostic} ]] || return 0
    if ((${#diagnostic} > RUNTIME_DIAGNOSTIC_MAX_CHARS)); then
        runtime_stderr "${diagnostic:0:RUNTIME_DIAGNOSTIC_MAX_CHARS}" '[diagnostic truncated]'
    else
        runtime_stderr "${diagnostic}"
    fi
}

run_ytdlp_probe() {
    local probe_dest=$1 candidate=$2
    local +x probe_output=''
    local probe_status=0
    local write_status=0
    shift 2

    if LC_ALL=C YTDLP_NO_PLUGINS=1 \
        capture_bounded_timed_output probe_output 'yt-dlp runtime probe' \
        "${RUNTIME_VALIDATE_TIMEOUT_SECONDS}" \
        "${candidate}" \
        --ignore-config \
        --no-plugin-dirs \
        --no-update \
        "$@"; then
        probe_status=0
    else
        probe_status=$?
    fi
    printf -v "${probe_dest}" '%s' "${probe_output}" || write_status=$?
    ((probe_status == 0)) || return "${probe_status}"
    return "${write_status}"
}

component_path() {
    local component=$1
    local asset=''
    local path=''
    local root=''
    local current_target=''

    case ${component} in
        yt-dlp)
            root=${YTDLP_ROOT}
            asset=${YTDLP_ASSET}
            ;;
        deno)
            root=${DENO_ROOT}
            asset='deno'
            ;;
        *) return 2 ;;
    esac

    read_runtime_link "${root}" current current_target "${2:-}" || return $?
    [[ -n ${current_target} ]] || return 1
    [[ -d ${root}/${current_target} && ! -L ${root}/${current_target} ]] \
        || return 1
    path="${root}/${current_target}/${asset}"
    [[ -f ${path} && ! -L ${path} && -x ${path} ]] || return 1
    printf '%s\n' "${path}"
}

runtime_target_is_safe() {
    local target=${1:-}
    [[ -n ${target} && ${target} != */* && ${target} != .* &&
        ${target} != *$'\n'* && ${target} != *$'\r'* ]]
}

# A failed search of the component root can hide an existing link or journal.
# Only the entries below that root may legitimately be missing.
read_runtime_link() {
    local root=$1
    local name=$2
    local output_variable=$3
    local target=''
    local path="${root}/${name}"

    [[ -d ${root} && ! -L ${root} && -x ${root} ]] || return 1
    if [[ -L ${path} ]]; then
        # The sentinel preserves trailing newlines through command substitution.
        # Before automatic rollback only, confirm a failed read once on
        # the same link name. Never combine partial bytes across attempts.
        if ! target=$(readlink -n -- "${path}" && printf '.'); then
            if [[ ${4:-} != recover || ! -L ${path} ]] \
                || ! target=$(readlink -n -- "${path}" && printf '.'); then
                error "unable to read runtime link: ${path}"
                # Only automatic recovery needs to distinguish an uncertain
                # observation from a confirmed missing or damaged runtime.
                [[ ${4:-} != recover ]] || return 3
                return 1
            fi
        fi
        target=${target%.}
        runtime_target_is_safe "${target}" || {
            # Keep a malformed target on one diagnostic line in every locale.
            local LC_ALL=C
            if [[ ${target} == *[[:cntrl:]]* ]]; then
                target=${target@Q}
            fi
            error "runtime link has an unsafe target: ${path} -> ${target}"
            return 1
        }
    elif [[ -e ${path} ]]; then
        error "runtime link path is not a symbolic link: ${path}"
        return 1
    elif ! runtime_entry_is_absent "${path}"; then
        error "unable to inspect the ${name} runtime link."
        [[ ${4:-} != recover ]] || return 3
        return 1
    fi
    printf -v "${output_variable}" '%s' "${target}" || return 1
    return 0
}

publish_runtime_link() {
    local root=$1
    local name=$2
    local target=$3
    local temporary_link="${root}/.${name}.$$.new"

    runtime_target_is_safe "${target}" || return 1
    [[ -d ${root}/${target} && ! -L ${root}/${target} ]] || return 1
    if [[ -e ${root}/${name} && ! -L ${root}/${name} ]]; then
        error "runtime link path is not replaceable: ${root}/${name}"
        return 1
    fi
    rm -f -- "${temporary_link}" || return 1
    ln -s -- "${target}" "${temporary_link}" || return 1
    if ! mv -Tf -- "${temporary_link}" "${root}/${name}"; then
        rm -f -- "${temporary_link}" || true
        return 1
    fi
    return 0
}

# An absent old version must not prevent recovery to a verified candidate.
# Keep the earlier previous directory when it is still real; never publish a
# dangling or indirect target merely to complete an activation journal.
publish_activation_previous() {
    local root=$1
    local old_target=$2
    local previous_before=$3
    local target=''
    local inspection=''

    [[ -d ${root} && ! -L ${root} && -x ${root} ]] || return 1
    for target in "${old_target}" "${previous_before}"; do
        [[ -n ${target} ]] || continue
        runtime_target_is_safe "${target}" || return 1
        if [[ ! -L ${root}/${target} && -d ${root}/${target} ]]; then
            publish_runtime_link "${root}" previous "${target}"
            return $?
        fi
        # A failed directory test can also mean the path could not be
        # inspected. Keep the existing rollback link and journal on doubt.
        inspection=$(
            run_child python3 -I -S -B - "${root}/${target}" 2>/dev/null <<'PY_ROLLBACK_ENTRY'
import os
import stat
import sys

try:
    mode = os.lstat(sys.argv[1]).st_mode
except FileNotFoundError:
    pass
except OSError:
    raise SystemExit(1) from None
else:
    if stat.S_ISDIR(mode):
        raise SystemExit(1)
print("skip")
PY_ROLLBACK_ENTRY
        ) || inspection=''
        if [[ ${inspection} != skip ]]; then
            error 'unable to confirm that the previous runtime target is unusable.'
            return 1
        fi
    done
    # Recovery can run long after the previous link was inspected. Never
    # remove a regular file that now occupies the reserved link name.
    if [[ ! -L ${root}/previous ]]; then
        runtime_entry_is_absent "${root}/previous" || return 1
        return 0
    fi
    rm -f -- "${root}/previous"
}

write_activation_journal() {
    local root=$1
    local old_target=$2
    local previous_target=$3
    local new_target=$4
    local journal="${root}/.activation-journal"
    local temporary="${root}/.activation-journal.$$.new"
    local old_key=old previous_key=previous

    [[ -z ${old_target} ]] || runtime_target_is_safe "${old_target}" || return 1
    [[ -z ${previous_target} ]] || runtime_target_is_safe "${previous_target}" || return 1
    runtime_target_is_safe "${new_target}" || return 1

    # Keep the existing missing-link marker. A damaged link can itself
    # point to a literal dash, so distinguish it before recording absence.
    [[ ${old_target} != '-' ]] || old_key=old-literal
    [[ ${previous_target} != '-' ]] || previous_key=previous-literal
    if ! printf '%s=%s\n%s=%s\nnew=%s\n' \
        "${old_key}" "${old_target:--}" "${previous_key}" "${previous_target:--}" "${new_target}" >"${temporary}"; then
        rm -f -- "${temporary}" || true
        return 1
    fi
    chmod -- 600 "${temporary}" || {
        rm -f -- "${temporary}" || true
        return 1
    }
    mv -Tf -- "${temporary}" "${journal}"
}

recover_activation_transaction() {
    local root=$1
    local journal="${root}/.activation-journal"
    local current_target=''
    local old_target=''
    local previous_before=''
    local new_target=''
    local record=''
    local seen_old=false
    local seen_previous=false
    local seen_new=false
    local LC_ALL=C payload='' size='' status=0

    [[ -d ${root} && ! -L ${root} && -x ${root} ]] || return 1
    [[ -e ${journal} || -L ${journal} ]] || {
        runtime_entry_is_absent "${journal}" || return 1
        cleanup_activation_temporaries "${root}"
        return 0
    }
    if [[ -L ${journal} || ! -f ${journal} ]]; then
        error "invalid runtime activation journal: ${journal}"
        return 1
    fi

    # Three single-component targets fit below 16 KiB even at Linux's
    # pathname limit. A NUL, a short read or a missing final LF is damage,
    # never permission to replace or remove a rollback link.
    size=$(stat -c '%s' -- "${journal}") || return 1
    IFS= read -r -d '' -n 16384 payload 2>/dev/null <"${journal}" || status=$?
    [[ ${status} == 1 && ${#payload} == "${size}" && ${payload} == *$'\n' ]] || return 1
    # Split the checked bytes in memory. A second read could shorten the
    # final target. Keep every '=' after the first one in each record.
    while [[ -n ${payload} ]]; do
        record=${payload%%$'\n'*}
        payload=${payload#*$'\n'}
        case ${record} in
            old= | previous=) return 1 ;;
            old=* | old-literal=-)
                [[ ${seen_old} == false ]] || return 1
                old_target=${record#*=}
                [[ ${record} != old=- ]] || old_target=''
                seen_old=true
                ;;
            previous=* | previous-literal=-)
                [[ ${seen_previous} == false ]] || return 1
                previous_before=${record#*=}
                [[ ${record} != previous=- ]] || previous_before=''
                seen_previous=true
                ;;
            new=*)
                [[ ${seen_new} == false ]] || return 1
                new_target=${record#*=}
                seen_new=true
                ;;
            *) return 1 ;;
        esac
    done

    [[ ${seen_old} == true && ${seen_previous} == true && ${seen_new} == true ]] || {
        error "incomplete runtime activation journal: ${journal}"
        return 1
    }
    if { [[ -n ${old_target} ]] && ! runtime_target_is_safe "${old_target}"; } \
        || { [[ -n ${previous_before} ]] && ! runtime_target_is_safe "${previous_before}"; } \
        || ! runtime_target_is_safe "${new_target}"; then
        error "invalid runtime activation journal: ${journal}"
        return 1
    fi

    read_runtime_link "${root}" current current_target || return 1
    if [[ ${current_target} == "${new_target}" ]]; then
        publish_activation_previous "${root}" "${old_target}" \
            "${previous_before}" || return 1
    elif [[ ${current_target} == "${old_target}" ]]; then
        publish_activation_previous "${root}" '' "${previous_before}" || return 1
    else
        error "runtime activation journal does not match current state below ${root}."
        return 1
    fi

    rm -f -- "${journal}" || return 1
    cleanup_activation_temporaries "${root}"
    return 0
}

cleanup_activation_temporaries() {
    local root=$1
    # Once the journal is gone, stale staging entries cannot invalidate replay.
    rm -f -- "${root}"/.current.*.new "${root}"/.previous.*.new \
        "${root}"/.rejected.*.new "${root}"/.activation-journal.*.new 2>/dev/null || true
}

recover_all_activation_transactions() {
    # A replay can change rollback ownership. Defer retirement even when
    # recovery succeeds and the current link itself has not changed.
    if [[ -n ${1:-} && (-e ${YTDLP_ROOT}/.activation-journal || -L ${YTDLP_ROOT}/.activation-journal ||
        -e ${DENO_ROOT}/.activation-journal || -L ${DENO_ROOT}/.activation-journal) ]]; then
        printf -v "$1" '%s' false || return 1
    fi
    if ! recover_activation_transaction "${YTDLP_ROOT}" \
        || ! recover_activation_transaction "${DENO_ROOT}"; then
        error 'unable to recover an interrupted runtime activation.'
        return 1
    fi
    return 0
}

activate_version() {
    local root=$1
    local version=$2
    local old_target=''
    local previous_before=''

    runtime_target_is_safe "${version}" || return 1
    [[ -d ${root}/${version} && ! -L ${root}/${version} ]] || return 1
    recover_activation_transaction "${root}" || return 1
    read_runtime_link "${root}" current old_target || return 1

    # A repair of the active version leaves both pointers untouched.
    if [[ ${old_target} == "${version}" ]]; then
        return 0
    fi
    read_runtime_link "${root}" previous previous_before || return 1

    write_activation_journal \
        "${root}" "${old_target}" "${previous_before}" "${version}" || return 1

    publish_activation_previous "${root}" "${old_target}" \
        "${previous_before}" || return 1
    publish_runtime_link "${root}" current "${version}" || return 1
    rm -f -- "${root}/.activation-journal" || return 1
    return 0
}

is_valid_ytdlp_version() {
    local LC_ALL=C
    [[ ${1:-} =~ ^[0-9]{4}\.[0-9]{2}\.[0-9]{2}([.][0-9]{6})?$ ]]
}

is_valid_deno_version() {
    local LC_ALL=C
    [[ ${1:-} =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
}

# Status 0 means older, 1 means equal or newer, and 2 means indeterminate.
version_is_older() {
    local candidate=$1
    local current=$2
    local candidate_component=''
    local current_component=''
    local index=0
    local LC_ALL=C
    local -a candidate_components=()
    local -a current_components=()

    IFS=. read -r -a candidate_components <<<"${candidate}" || return 2
    IFS=. read -r -a current_components <<<"${current}" || return 2
    ((${#candidate_components[@]} == ${#current_components[@]})) || return 2

    for ((index = 0; index < ${#candidate_components[@]}; index++)); do
        candidate_component=${candidate_components[index]}
        current_component=${current_components[index]}
        [[ ${candidate_component} =~ ^0*([0-9]+)$ ]] || return 2
        candidate_component=${BASH_REMATCH[1]}
        [[ ${current_component} =~ ^0*([0-9]+)$ ]] || return 2
        current_component=${BASH_REMATCH[1]}

        if ((${#candidate_component} < ${#current_component})); then
            return 0
        fi
        if ((${#candidate_component} > ${#current_component})); then
            return 1
        fi
        if [[ ${candidate_component} < ${current_component} ]]; then
            return 0
        fi
        if [[ ${candidate_component} > ${current_component} ]]; then
            return 1
        fi
    done
    return 1
}

validate_ytdlp() {
    local LC_ALL=C
    local candidate=$1
    local +x help='' impersonation=''
    local client='[[:alpha:]][[:alnum:]_.-]*-[0-9][[:alnum:]_.-]*'
    local platform='(-|[[:alnum:]][[:alnum:]_.-]*)'
    local +x option line
    local column=-1 help_bytes=0
    local help_status=0
    local -A available=()
    local +x version_output='' identity=''

    VALIDATED_YTDLP_VERSION=''
    VALIDATED_YTDLP_PATH=''
    VALIDATED_YTDLP_IDENTITY=''

    if [[ ! -x ${candidate} ]]; then
        error "yt-dlp runtime validation failed: candidate is not executable: ${candidate}"
        return 1
    fi

    # Read the identity first so a change during the probes prevents reuse.
    identity=$(runtime_file_identity "${candidate}" 2>/dev/null) || identity=''

    run_ytdlp_probe version_output "${candidate}" --version || {
        error "yt-dlp runtime validation failed: --version probe returned status $?."
        print_probe_diagnostic "${version_output}"
        return 1
    }
    version_output=${version_output%%$'\n'*}
    if ! is_valid_ytdlp_version "${version_output}"; then
        error 'yt-dlp runtime validation failed: invalid version.'
        print_probe_diagnostic "${version_output}"
        return 1
    fi

    run_ytdlp_probe help "${candidate}" --help || {
        error "yt-dlp runtime validation failed: --help probe returned status $?."
        print_probe_diagnostic "${help}"
        return 1
    }

    # Only the leftmost option column declares switches. Wrapped examples
    # can begin with an exact option name much farther to the right.
    while :; do
        IFS= read -r line || {
            help_status=$?
            break
        }
        help_bytes=$((help_bytes + ${#line} + 1))
        if [[ ${line} == *--* && ${line} =~ ^([[:blank:]]*)(-[^,[:space:]]+,[[:blank:]]+)?(--[a-z0-9-]+)([=[:space:]]|$) ]]; then
            if ((column < 0 || ${#BASH_REMATCH[1]} < column)); then
                column=${#BASH_REMATCH[1]}
                available=()
            fi
            if ((${#BASH_REMATCH[1]} == column)); then
                available[${BASH_REMATCH[3]}]=1
            fi
        fi
    done <<<"${help}" || return 1
    # The here-string appends one LF. A short scan can hide a later option
    # column and make indented examples look like supported switches.
    if ((help_status != 1 || help_bytes != ${#help} + 1)); then
        error 'yt-dlp runtime validation failed: incomplete capability listing.'
        return 1
    fi

    # A managed pair is shared by every profile. Include the fragment
    # refusal and private subtitle stages without a second executable probe.
    for option in \
        --batch-file \
        --break-match-filters \
        --color \
        --concurrent-fragments \
        --continue \
        --cookies \
        --cookies-from-browser \
        --downloader \
        --dump-single-json \
        --embed-metadata \
        --extract-audio \
        --extractor-args \
        --extractor-retries \
        --audio-format \
        --audio-quality \
        --ffmpeg-location \
        --fixup \
        --format \
        --fragment-retries \
        --ignore-config \
        --js-runtimes \
        --list-impersonate-targets \
        --load-info-json \
        --merge-output-format \
        --no-clean-info-json \
        --no-overwrites \
        --no-playlist \
        --no-plugin-dirs \
        --no-post-overwrites \
        --no-update \
        --no-warnings \
        --newline \
        --output \
        --parse-metadata \
        --print \
        --print-to-file \
        --progress \
        --progress-delta \
        --progress-template \
        --remux-video \
        --retries \
        --retry-sleep \
        --skip-download \
        --socket-timeout \
        --abort-on-unavailable-fragments \
        --audio-multistreams \
        --write-subs \
        --no-write-subs \
        --no-write-auto-subs \
        --keep-fragments \
        --sub-format \
        --sub-langs \
        --convert-subs \
        --postprocessor-args \
        --no-embed-metadata \
        --no-embed-subs \
        --keep-video; do
        if [[ -z ${available[${option}]+present} ]]; then
            error "yt-dlp runtime validation failed: required option is absent: ${option}"
            return 1
        fi
    done

    run_ytdlp_probe impersonation "${candidate}" --list-impersonate-targets || {
        error "yt-dlp runtime validation failed: --list-impersonate-targets probe returned status $?."
        print_probe_diagnostic "${impersonation}"
        return 1
    }

    # The bounded probe includes diagnostics. Require a versioned client
    # and the available handler itself, never a dependency suggestion.
    if ! LC_ALL=C grep -Ex \
        "[[:blank:]]*${client}[[:blank:]]+${platform}[[:blank:]]+curl_cffi[[:blank:]]*" \
        <<<"${impersonation}" >/dev/null; then
        error 'yt-dlp runtime validation failed: no usable curl_cffi impersonation target.'
        print_probe_diagnostic "${impersonation}"
        return 1
    fi

    VALIDATED_YTDLP_VERSION=${version_output}
    VALIDATED_YTDLP_PATH=${candidate}
    VALIDATED_YTDLP_IDENTITY=${identity}
    return 0
}

parse_deno_version() {
    local LC_ALL=C
    local candidate=$1
    local output_variable=$2
    local +x output='' first_line=''
    local parsed_version=''
    local probe_status=0

    if [[ ! -x ${candidate} ]]; then
        error "Deno runtime validation failed: candidate is not executable: ${candidate}"
        return 1
    fi
    if LC_ALL=C capture_bounded_timed_output output 'Deno runtime probe' \
        "${RUNTIME_VALIDATE_TIMEOUT_SECONDS}" "${candidate}" --version; then
        probe_status=0
    else
        probe_status=$?
        error "Deno runtime validation failed: --version probe returned status ${probe_status}."
        print_probe_diagnostic "${output}"
        return 1
    fi
    first_line=${output%%$'\n'*}

    if [[ ! ${first_line} =~ ^deno[[:space:]]+([0-9]+\.[0-9]+\.[0-9]+)([[:space:]]|$) ]]; then
        error 'Deno runtime validation failed: --version did not report a stable X.Y.Z version.'
        print_probe_diagnostic "${output}"
        return 1
    fi
    parsed_version=${BASH_REMATCH[1]}

    printf -v "${output_variable}" '%s' "${parsed_version}" || return 1
    return 0
}

validate_deno() {
    local candidate=$1
    local version=''
    local major=''
    local minor=''
    local supported=false
    local identity=''

    VALIDATED_DENO_VERSION=''
    VALIDATED_DENO_PATH=''
    VALIDATED_DENO_IDENTITY=''

    identity=$(runtime_file_identity "${candidate}" 2>/dev/null) || identity=''
    if ! parse_deno_version "${candidate}" version; then
        return 1
    fi

    if [[ ! ${version} =~ ^([0-9]+)\.([0-9]+)\.[0-9]+ ]]; then
        return 1
    fi
    major=${BASH_REMATCH[1]}
    minor=${BASH_REMATCH[2]}

    [[ ${major} =~ ^0*([0-9]+)$ ]] || return 1
    major=${BASH_REMATCH[1]}
    [[ ${minor} =~ ^0*([0-9]+)$ ]] || return 1
    minor=${BASH_REMATCH[1]}

    # The minimum is Deno 2.3.0. Compare normalized decimal components
    # without Bash arithmetic so arbitrarily long version components cannot
    # overflow fixed-width shell integers.
    if ((${#major} > 1)); then
        supported=true
    else
        case ${major} in
            [3-9])
                supported=true
                ;;
            2)
                if ((${#minor} > 1)); then
                    supported=true
                else
                    case ${minor} in
                        [3-9]) supported=true ;;
                        *) ;;
                    esac
                fi
                ;;
            *) ;;
        esac
    fi

    if [[ ${supported} != true ]]; then
        error 'Deno runtime validation failed: Deno 2.3.0 or later is required.'
        return 1
    fi
    VALIDATED_DENO_VERSION=${version}
    VALIDATED_DENO_PATH=${candidate}
    VALIDATED_DENO_IDENTITY=${identity}
    return 0
}

# Return 0 for an existing file to compare, 1 for a replaceable name,
# and 2 for an unsupported or unobservable entry.
inspect_installed_runtime_file() {
    local installed=$1
    local inspection=''

    # Inspect the final name without opening a FIFO or following a link.
    # Require an explicit verdict and a successful child before proceeding.
    inspection=$(
        run_child python3 -I -S -B - "${installed}" 2>/dev/null <<'PY_RUNTIME_ENTRY'
import os
import stat
import sys

try:
    mode = os.lstat(sys.argv[1]).st_mode
except FileNotFoundError:
    print("replace")
except OSError:
    raise SystemExit(1) from None
else:
    if stat.S_ISREG(mode):
        print("compare")
    elif stat.S_ISLNK(mode) or stat.S_ISFIFO(mode):
        print("replace")
    else:
        print("unsupported")
PY_RUNTIME_ENTRY
    ) || inspection=''
    case ${inspection} in
        compare) return 0 ;;
        replace) return 1 ;;
        unsupported)
            error 'refusing to replace an unsupported installed runtime entry.'
            return 2
            ;;
        *)
            error 'unable to inspect the installed runtime entry.'
            return 2
            ;;
    esac
}

# A failed executable probe does not prove that installed bytes are damaged.
# Compare against the authenticated, validated candidate before replacing a
# version path that an earlier engine may still hold. Only status 1 permits
# staging a replacement. A failed lookup must never count as absence.
retain_identical_runtime_file() {
    local candidate=$1
    local installed=$2
    local comparison_status=0

    inspect_installed_runtime_file "${installed}" || return $?
    if cmp -s -- "${candidate}" "${installed}"; then
        if ! chmod -- 0755 "${installed}"; then
            error 'unable to restore installed runtime executable permissions.'
            return 2
        fi
        return 0
    else
        comparison_status=$?
    fi
    if ((comparison_status == 1)); then
        return 1
    fi
    error 'unable to compare the installed runtime with its verified candidate; preserving the installed file.'
    return 2
}

install_ytdlp_candidate() {
    local candidate=$1
    local expected_version=$2
    local version=''
    local version_dir=''
    local staged=''
    local retention_status=0

    validate_ytdlp "${candidate}" || return 1
    version=${VALIDATED_YTDLP_VERSION}
    if [[ ${version} != "${expected_version}" ]]; then
        error "yt-dlp candidate version ${version} does not match resolved release ${expected_version}."
        return 1
    fi
    [[ ${version} =~ ${YTDLP_CHANNEL_VERSION_PATTERN} ]] || {
        error "yt-dlp candidate version does not match selected ${YTDLP_CHANNEL} channel: ${version}"
        return 1
    }

    version_dir="${YTDLP_ROOT}/${version}"
    if [[ -L ${version_dir} || (-e ${version_dir} && ! -d ${version_dir}) ]]; then
        error "unsafe yt-dlp version directory: ${version_dir}"
        return 1
    fi
    mkdir -p -- "${version_dir}" || return 1
    chmod -- 00700 "${version_dir}" || return 1
    if retain_identical_runtime_file "${candidate}" "${version_dir}/${YTDLP_ASSET}"; then
        retention_status=0
    else
        retention_status=$?
    fi
    if ((retention_status == 1)); then
        staged="${version_dir}/.${YTDLP_ASSET}.$$.new"
        install_runtime_staged_file "${candidate}" "${staged}" || return 1
        validate_ytdlp "${staged}" || {
            remove_runtime_temporary staged || true
            return 1
        }
        if [[ ${VALIDATED_YTDLP_VERSION} != "${expected_version}" ]]; then
            remove_runtime_temporary staged || true
            error 'staged yt-dlp runtime changed version during installation.'
            return 1
        fi
        mv -Tf -- "${staged}" "${version_dir}/${YTDLP_ASSET}" || {
            remove_runtime_temporary staged || true
            return 1
        }
        remove_runtime_temporary staged || return 1
    elif ((retention_status != 0)); then
        return 1
    fi
    validate_ytdlp "${version_dir}/${YTDLP_ASSET}" || return 1
    if [[ ${VALIDATED_YTDLP_VERSION} != "${expected_version}" ]]; then
        error 'installed yt-dlp runtime does not match its immutable version directory.'
        return 1
    fi
    activate_version "${YTDLP_ROOT}" "${version}" || {
        YTDLP_FAILED_ACTIVATION_VERSION=${version}
        return 1
    }
}

install_deno_candidate() {
    local candidate=$1
    local expected_version=$2
    local version=''
    local version_dir=''
    local staged=''
    local retention_status=0

    validate_deno "${candidate}" || return 1
    version=${VALIDATED_DENO_VERSION}
    if [[ ${version} != "${expected_version}" ]]; then
        error "Deno candidate version ${version} does not match resolved release ${expected_version}."
        return 1
    fi

    version_dir="${DENO_ROOT}/${version}"
    if [[ -L ${version_dir} || (-e ${version_dir} && ! -d ${version_dir}) ]]; then
        error "unsafe Deno version directory: ${version_dir}"
        return 1
    fi
    mkdir -p -- "${version_dir}" || return 1
    chmod -- 00700 "${version_dir}" || return 1
    if retain_identical_runtime_file "${candidate}" "${version_dir}/deno"; then
        retention_status=0
    else
        retention_status=$?
    fi
    if ((retention_status == 1)); then
        staged="${version_dir}/.deno.$$.new"
        install_runtime_staged_file "${candidate}" "${staged}" || return 1
        validate_deno "${staged}" || {
            remove_runtime_temporary staged || true
            return 1
        }
        if [[ ${VALIDATED_DENO_VERSION} != "${expected_version}" ]]; then
            remove_runtime_temporary staged || true
            error 'staged Deno runtime changed version during installation.'
            return 1
        fi
        mv -Tf -- "${staged}" "${version_dir}/deno" || {
            remove_runtime_temporary staged || true
            return 1
        }
        remove_runtime_temporary staged || return 1
    elif ((retention_status != 0)); then
        return 1
    fi
    validate_deno "${version_dir}/deno" || return 1
    if [[ ${VALIDATED_DENO_VERSION} != "${expected_version}" ]]; then
        error 'installed Deno runtime does not match its immutable version directory.'
        return 1
    fi
    activate_version "${DENO_ROOT}" "${version}" || {
        DENO_FAILED_ACTIVATION_VERSION=${version}
        return 1
    }
}

# Both reuse helpers return 1 only when no installed candidate passes
# admission. After validation, an activation failure (2) must stop bootstrap.
reuse_installed_ytdlp_version() {
    local version=$1
    local candidate="${YTDLP_ROOT}/${version}/${YTDLP_ASSET}"

    [[ -d ${YTDLP_ROOT}/${version} && ! -L ${YTDLP_ROOT}/${version} ]] \
        || return 1
    [[ -f ${candidate} && ! -L ${candidate} && -x ${candidate} ]] || return 1
    validate_installed_runtime yt-dlp "${candidate}" >/dev/null 2>&1 || return 1
    activate_version "${YTDLP_ROOT}" "${version}" || return 2
}

reuse_installed_deno_version() {
    local version=$1
    local candidate="${DENO_ROOT}/${version}/deno"

    [[ -d ${DENO_ROOT}/${version} && ! -L ${DENO_ROOT}/${version} ]] \
        || return 1
    [[ -f ${candidate} && ! -L ${candidate} && -x ${candidate} ]] || return 1
    validate_installed_runtime deno "${candidate}" >/dev/null 2>&1 || return 1
    activate_version "${DENO_ROOT}" "${version}" || return 2
}

latest_ytdlp_version() {
    local output_variable=$1
    local effective_url=''
    local repository_url="https://github.com/${YTDLP_RELEASE_REPOSITORY}"
    local expected_prefix="${repository_url}/releases/tag/"
    local resolved_version=''

    if ! effective_url=$(run_curl --silent --show-error \
        --output /dev/null --write-out '%{url_effective}' \
        "${repository_url}/releases/latest"); then
        return 1
    fi
    if [[ ${effective_url} != "${repository_url}" && ${effective_url} != "${repository_url}"[/?#]* ]]; then
        error 'yt-dlp latest-release lookup escaped the expected GitHub repository.'
        return 1
    fi
    resolved_version=${effective_url#"${expected_prefix}"}
    if [[ ${effective_url} != "${expected_prefix}"* || -z ${resolved_version} || ${resolved_version} == */* ||
        ${resolved_version} == *\?* || ${resolved_version} == *\#* ]]; then
        error 'yt-dlp latest-release lookup returned an invalid tag URL.'
        return 1
    fi
    local LC_ALL=C
    [[ ${resolved_version} =~ ${YTDLP_CHANNEL_VERSION_PATTERN} ]] || {
        error "yt-dlp latest-release lookup returned an invalid ${YTDLP_CHANNEL} version tag."
        return 1
    }
    printf -v "${output_variable}" '%s' "${resolved_version}" || return 1
    return 0
}

latest_deno_version() {
    local output_variable=$1
    local effective_url=''
    local repository_url="https://github.com/${DENO_RELEASE_REPOSITORY}"
    local expected_prefix="${repository_url}/releases/tag/v"
    local resolved_version=''

    if ! effective_url=$(run_curl --silent --show-error \
        --output /dev/null --write-out '%{url_effective}' \
        "${repository_url}/releases/latest"); then
        return 1
    fi
    if [[ ${effective_url} != "${repository_url}" && ${effective_url} != "${repository_url}"[/?#]* ]]; then
        error 'Deno latest-release lookup escaped the expected GitHub repository.'
        return 1
    fi
    resolved_version=${effective_url#"${expected_prefix}"}
    if [[ ${effective_url} != "${expected_prefix}"* ]] || ! is_valid_deno_version "${resolved_version}"; then
        error 'Deno latest-release lookup returned an invalid stable tag URL.'
        return 1
    fi
    printf -v "${output_variable}" '%s' "${resolved_version}" || return 1
    return 0
}

# The two fixed asset names use only ASCII letters, digits, dots, - and _.
# Match dots literally. A second entry makes even identical sums ambiguous.
select_runtime_checksum() {
    local manifest=$1 asset=$2 output_variable=$3 component=$4
    local entry='' search_status=0 write_status=0

    entry=$(LC_ALL=C grep -I -m 2 -Ex -- \
        "[[:xdigit:]]{64}[[:blank:]]+\\*?${asset//./[.]}" "${manifest}") || search_status=$?
    # A failed search can leave a complete-looking line on stdout.
    if ((search_status > 1)); then
        error "${component} bootstrap failed: checksum manifest search failed with status ${search_status}."
        return 1
    fi
    if ((search_status != 0)) || [[ -z ${entry} || ${entry} == *$'\n'* ]]; then
        error "${component} bootstrap failed: cannot select a unique checksum entry."
        return 1
    fi
    printf -v "${output_variable}" '%s' "${entry}" || {
        write_status=$?
        error "${component} bootstrap failed: cannot store the selected checksum entry."
        return "${write_status}"
    }
}

cleanup_ytdlp_bootstrap_work() {
    local cleanup_status=0

    # Both slots return 0 or 1. Always release the second after a failure.
    remove_runtime_temporary gpg || cleanup_status=1
    remove_runtime_temporary work || cleanup_status=1
    return "${cleanup_status}"
}

# Avoid fetching assets that cannot be published now. Repeat every admission
# check before changing names, including the last component of the path.
check_runtime_download_paths() {
    local root=$1
    local version=$2
    local component=$3
    local destination="${root}/${version}"
    local existing=''
    local asset=deno
    [[ ${component} != yt-dlp ]] || asset=${YTDLP_ASSET}

    if [[ -L ${destination} || (-e ${destination} && ! -d ${destination}) ]]; then
        error "unsafe ${component} version directory: ${destination}"
        return 1
    fi
    if [[ -d ${destination} ]]; then
        if inspect_installed_runtime_file "${destination}/${asset}"; then
            # A regular file must be comparable before its mode can be restored.
            if [[ ! -r ${destination}/${asset} ]]; then
                error "cannot read the installed ${component} runtime for comparison. Preserving the installed file."
                return 1
            fi
        else
            (($? == 1)) || return 1
        fi
    fi
    read_runtime_link "${root}" current existing || return 1
    [[ ${existing} == "${version}" ]] && return 0
    read_runtime_link "${root}" previous existing || return 1
    return 0
}

bootstrap_ytdlp_version() {
    local version=$1
    local work=''
    local gpg_home=''
    local sums_line=''
    local +x gpg_output=''
    local base_url=''

    [[ ${version} =~ ${YTDLP_CHANNEL_VERSION_PATTERN} ]] || return 1
    # Version directories are immutable once validated. Reactivating a prior
    # stable/nightly runtime must not replace bytes used by an existing engine.
    if reuse_installed_ytdlp_version "${version}"; then
        return 0
    elif (($? != 1)) || [[ ${YTDLP_FAILED_ACTIVATION_VERSION} == "${version}" ]]; then
        YTDLP_FAILED_ACTIVATION_VERSION=${version}
        error "could not complete activation of installed yt-dlp ${version}."
        return 1
    fi
    check_runtime_download_paths "${YTDLP_ROOT}" "${version}" yt-dlp || return 1
    base_url="https://github.com/${YTDLP_RELEASE_REPOSITORY}/releases/download/${version}"
    RUNTIME_TEMP_REGISTRATION_ACTIVE=true
    work=$(create_runtime_temporary -d --tmpdir="${RUNTIME_ROOT}" '.yt-dlp-bootstrap.XXXXXXXX') || {
        finish_runtime_temp_registration
        return 1
    }
    if ! register_runtime_temporary work "${work}" directory; then
        finish_runtime_temp_registration
        return 1
    fi
    finish_runtime_temp_registration
    RUNTIME_TEMP_REGISTRATION_ACTIVE=true
    gpg_home=$(create_runtime_temporary -d --tmpdir=/tmp '.yt-dlp-gpg.XXXXXXXX') || {
        finish_runtime_temp_registration
        remove_runtime_temporary work || true
        return 1
    }
    if ! register_runtime_temporary gpg "${gpg_home}" directory; then
        finish_runtime_temp_registration
        remove_runtime_temporary work || true
        return 1
    fi
    finish_runtime_temp_registration
    if ! chmod -- 700 "${gpg_home}"; then
        cleanup_ytdlp_bootstrap_work
        return 1
    fi

    if ! run_curl -o "${work}/${YTDLP_ASSET}" "${base_url}/${YTDLP_ASSET}" \
        || ! run_curl -o "${work}/SHA2-256SUMS" "${base_url}/SHA2-256SUMS" \
        || ! run_curl -o "${work}/SHA2-256SUMS.sig" "${base_url}/SHA2-256SUMS.sig"; then
        cleanup_ytdlp_bootstrap_work
        return 1
    fi

    if ! capture_bounded_timed_output gpg_output 'GnuPG key import' \
        "${RUNTIME_VALIDATE_TIMEOUT_SECONDS}" \
        gpg --batch --homedir "${gpg_home}" --import "${YTDLP_PUBLIC_KEY}"; then
        error 'yt-dlp bootstrap failed: unable to import the signing key.'
        print_probe_diagnostic "${gpg_output}"
        cleanup_ytdlp_bootstrap_work
        return 1
    fi
    # A rejected capture can leave its destination unchanged.
    gpg_output=''
    if ! capture_bounded_timed_output gpg_output 'GnuPG signature verification' \
        "${RUNTIME_VALIDATE_TIMEOUT_SECONDS}" \
        gpg --batch --homedir "${gpg_home}" \
        --verify "${work}/SHA2-256SUMS.sig" "${work}/SHA2-256SUMS"; then
        error 'yt-dlp bootstrap failed: SHA-256 manifest signature verification failed.'
        print_probe_diagnostic "${gpg_output}"
        cleanup_ytdlp_bootstrap_work
        return 1
    fi

    if ! select_runtime_checksum "${work}/SHA2-256SUMS" "${YTDLP_ASSET}" sums_line yt-dlp; then
        cleanup_ytdlp_bootstrap_work
        return 1
    fi
    if ! printf '%s\n' "${sums_line}" >"${work}/CHECKSUM"; then
        cleanup_ytdlp_bootstrap_work
        return 1
    fi
    if ! run_timed_in_dir "${RUNTIME_VALIDATE_TIMEOUT_SECONDS}" "${work}" \
        sha256sum --check CHECKSUM >/dev/null; then
        error "yt-dlp bootstrap failed: SHA-256 verification failed for ${YTDLP_ASSET}."
        cleanup_ytdlp_bootstrap_work
        return 1
    fi

    if ! chmod -- 0755 "${work}/${YTDLP_ASSET}"; then
        cleanup_ytdlp_bootstrap_work
        return 1
    fi
    if ! install_ytdlp_candidate "${work}/${YTDLP_ASSET}" "${version}"; then
        error 'yt-dlp bootstrap failed: downloaded runtime failed validation or activation.'
        cleanup_ytdlp_bootstrap_work
        return 1
    fi
    if ! cleanup_ytdlp_bootstrap_work; then
        error 'yt-dlp installation completed but temporary cleanup failed.'
        return 1
    fi
    return 0
}

bootstrap_ytdlp() {
    local latest_version=''
    latest_ytdlp_version latest_version || return 1
    bootstrap_ytdlp_version "${latest_version}"
}

bootstrap_deno_version() {
    local version=$1
    local work=''
    local checksum_file=''
    local checksum_line=''
    local base_url=''

    is_valid_deno_version "${version}" || return 1
    if reuse_installed_deno_version "${version}"; then
        return 0
    elif (($? != 1)) || [[ ${DENO_FAILED_ACTIVATION_VERSION} == "${version}" ]]; then
        DENO_FAILED_ACTIVATION_VERSION=${version}
        error "could not complete activation of installed Deno ${version}."
        return 1
    fi
    check_runtime_download_paths "${DENO_ROOT}" "${version}" Deno || return 1
    base_url="https://github.com/${DENO_RELEASE_REPOSITORY}/releases/download/v${version}"
    RUNTIME_TEMP_REGISTRATION_ACTIVE=true
    work=$(create_runtime_temporary -d --tmpdir="${RUNTIME_ROOT}" '.deno-bootstrap.XXXXXXXX') || {
        finish_runtime_temp_registration
        return 1
    }
    if ! register_runtime_temporary work "${work}" directory; then
        finish_runtime_temp_registration
        return 1
    fi
    finish_runtime_temp_registration
    checksum_file="${DENO_ASSET}.sha256sum"

    if ! run_curl -o "${work}/${DENO_ASSET}" "${base_url}/${DENO_ASSET}" \
        || ! run_curl -o "${work}/${checksum_file}" "${base_url}/${checksum_file}"; then
        remove_runtime_temporary work || true
        return 1
    fi
    if ! select_runtime_checksum "${work}/${checksum_file}" "${DENO_ASSET}" checksum_line Deno; then
        remove_runtime_temporary work || true
        return 1
    fi
    printf '%s\n' "${checksum_line}" >"${work}/CHECKSUM" || {
        remove_runtime_temporary work || true
        return 1
    }
    if ! run_timed_in_dir "${RUNTIME_VALIDATE_TIMEOUT_SECONDS}" "${work}" \
        sha256sum --check CHECKSUM >/dev/null \
        || ! run_timed_in_dir "${RUNTIME_VALIDATE_TIMEOUT_SECONDS}" "${work}" \
            unzip -q -- "${DENO_ASSET}" deno </dev/null; then
        error 'Deno bootstrap failed: checksum verification or extraction failed.'
        remove_runtime_temporary work || true
        return 1
    fi
    if [[ ! -f ${work}/deno || -L ${work}/deno ]]; then
        error 'Deno bootstrap failed: the extracted deno member is not a regular file.'
        remove_runtime_temporary work || true
        return 1
    fi
    chmod -- 0755 "${work}/deno" || {
        remove_runtime_temporary work || true
        return 1
    }
    if ! install_deno_candidate "${work}/deno" "${version}"; then
        error 'Deno bootstrap failed: downloaded runtime failed validation or activation.'
        remove_runtime_temporary work || true
        return 1
    fi
    if ! remove_runtime_temporary work; then
        error 'Deno installation completed but temporary cleanup failed.'
        return 1
    fi
    return 0
}

bootstrap_deno() {
    local latest_version=''
    latest_deno_version latest_version || return 1
    bootstrap_deno_version "${latest_version}"
}

# Only a newer offer on the rejected channel can pass its rollback threshold.
# A rollback can also leave a non-version name or a build from another channel.
release_was_rejected() {
    local component=$1 root=$2 current_version=$3 latest_version=$4
    local rejected_version=''

    read_runtime_link "${root}" rejected rejected_version || return 2
    [[ -n ${rejected_version} ]] || return 1
    case ${component} in
        yt-dlp) [[ ${rejected_version} =~ ${YTDLP_CHANNEL_VERSION_PATTERN} ]] || return 1 ;;
        deno) is_valid_deno_version "${rejected_version}" || return 1 ;;
        *) return 2 ;;
    esac
    if version_is_older "${rejected_version}" "${latest_version}"; then
        return 1
    elif (($? != 1)); then
        return 2
    fi
    warning "keeping ${component} ${current_version}. Release ${latest_version} is not newer than the rollback threshold ${rejected_version}."
    return 0
}

# Only an unchanged file that this process validated can authorize an update.
# The final check validates a changed file again and can recover locally.
update_ytdlp() {
    local current=''
    local current_version=''
    local latest_version=''

    current=$(component_path yt-dlp) || return 1
    runtime_validation_is_current "${current}" "${VALIDATED_YTDLP_PATH}" \
        "${VALIDATED_YTDLP_IDENTITY}" || return 1
    current_version=${VALIDATED_YTDLP_VERSION}
    latest_ytdlp_version latest_version || return 1
    [[ ${current_version} != "${latest_version}" ]] || return 0
    if release_was_rejected yt-dlp "${YTDLP_ROOT}" "${current_version}" "${latest_version}"; then
        return 0
    elif (($? != 1)); then
        return 1
    fi
    if [[ ${current_version} =~ ${YTDLP_CHANNEL_VERSION_PATTERN} ]]; then
        if version_is_older "${latest_version}" "${current_version}"; then
            warning "refusing to downgrade the active ${YTDLP_CHANNEL} yt-dlp runtime from ${current_version} to ${latest_version}."
            return 0
        elif (($? != 1)); then
            return 1
        fi
    fi
    bootstrap_ytdlp_version "${latest_version}"
}

update_deno() {
    local current=''
    local current_version=''
    local latest_version=''

    current=$(component_path deno) || return 1
    runtime_validation_is_current "${current}" "${VALIDATED_DENO_PATH}" \
        "${VALIDATED_DENO_IDENTITY}" || return 1
    current_version=${VALIDATED_DENO_VERSION}
    latest_deno_version latest_version || return 1
    [[ ${current_version} != "${latest_version}" ]] || return 0
    if release_was_rejected deno "${DENO_ROOT}" "${current_version}" "${latest_version}"; then
        return 0
    elif (($? != 1)); then
        return 1
    fi
    if version_is_older "${latest_version}" "${current_version}"; then
        warning "refusing to downgrade the active Deno runtime from ${current_version} to ${latest_version}."
        return 0
    elif (($? != 1)); then
        return 1
    fi
    bootstrap_deno_version "${latest_version}"
}

# Content, permissions, links and replacement all change at least one field.
# Two equal but incomplete records would not prove that the file is unchanged.
runtime_file_identity() {
    local identity=''

    identity=$(LC_ALL=C stat -c '%d:%i:%f:%u:%h:%s:%.9Y:%.9Z' -- "$1") || return 1
    [[ ${identity} =~ ${RUNTIME_IDENTITY_PATTERN} ]] || return 1
    printf '%s\n' "${identity}"
}

# A complete validation in this process still covers the same unchanged file.
# Any doubt selects a new validation, never an earlier result.
runtime_validation_is_current() {
    local candidate=$1 validated_path=$2 validated_identity=$3
    local identity=''

    [[ -n ${validated_identity} && ${candidate} == "${validated_path}" ]] || return 1
    identity=$(runtime_file_identity "${candidate}" 2>/dev/null) || return 1
    [[ ${identity} == "${validated_identity}" ]]
}

# Admission of a persisted runtime is stricter than validation of a freshly
# downloaded candidate: the immutable directory must name its exact version.
validate_installed_runtime() {
    local component=$1 candidate=$2 version_dir expected_version
    version_dir=${candidate%/*}
    expected_version=${version_dir##*/}
    [[ -d ${version_dir} && ! -L ${version_dir} &&
        -f ${candidate} && ! -L ${candidate} && -x ${candidate} ]] || return 1
    case ${component} in
        yt-dlp)
            [[ ${candidate} == "${YTDLP_ROOT}/${expected_version}/${YTDLP_ASSET}" ]] || return 1
            is_valid_ytdlp_version "${expected_version}" || return 1
            runtime_validation_is_current "${candidate}" "${VALIDATED_YTDLP_PATH}" \
                "${VALIDATED_YTDLP_IDENTITY}" || validate_ytdlp "${candidate}" || return 1
            [[ ${VALIDATED_YTDLP_VERSION} == "${expected_version}" ]] || return 1
            ;;
        deno)
            [[ ${candidate} == "${DENO_ROOT}/${expected_version}/deno" ]] || return 1
            is_valid_deno_version "${expected_version}" || return 1
            runtime_validation_is_current "${candidate}" "${VALIDATED_DENO_PATH}" \
                "${VALIDATED_DENO_IDENTITY}" || validate_deno "${candidate}" || return 1
            [[ ${VALIDATED_DENO_VERSION} == "${expected_version}" ]] || return 1
            ;;
        *) return 2 ;;
    esac
}

ensure_runtime() {
    recover_invalid_active_runtimes "$@"
}

validate_active_runtimes() {
    local active_ytdlp='' active_deno=''

    active_ytdlp=$(component_path yt-dlp) || return 1
    active_deno=$(component_path deno) || return 1
    validate_installed_runtime yt-dlp "${active_ytdlp}" || return 1
    validate_installed_runtime deno "${active_deno}" || return 1
    return 0
}

require_runtime() {
    if ! validate_active_runtimes; then
        error 'verified managed yt-dlp and Deno runtimes are required but are missing or invalid.'
        return 69
    fi
    return 0
}

# Pass remember only for a rollback requested by the user. Automatic recovery
# leaves the damaged version eligible for a later repair.
rollback_component() {
    local component=$1
    local rejection=${2:-}
    local root=''
    local previous_target='' replaced_target=''
    local reuse_status=0

    case ${component} in
        yt-dlp)
            root=${YTDLP_ROOT}
            ;;
        deno)
            root=${DENO_ROOT}
            ;;
        *)
            error "unknown runtime component for rollback: ${component}"
            return 2
            ;;
    esac

    read_runtime_link "${root}" previous previous_target "${rejection:-recover}" || {
        (($? != 3)) || return 3
        error "invalid previous ${component} runtime target."
        return 1
    }
    # Only a confirmed absence permits first-install recovery.
    if [[ -z ${previous_target} ]]; then
        if [[ ${rejection} == remember ]]; then
            error "no previous ${component} runtime is available."
        fi
        return 1
    fi
    if [[ ${rejection} == remember ]]; then
        read_runtime_link "${root}" current replaced_target || return 1
    fi
    # Reuse the same structure, exact-version and activation contract as a
    # previously downloaded release; a functional probe alone is insufficient.
    case ${component} in
        yt-dlp) reuse_installed_ytdlp_version "${previous_target}" ;;
        deno) reuse_installed_deno_version "${previous_target}" ;;
        *) return 2 ;;
    esac || {
        reuse_status=$?
        # Automatic recovery can still install a fresh version on status 1.
        if [[ ${rejection} == remember ]] || ((reuse_status != 1)); then
            error "could not complete ${component} rollback. Run 'runtime-manager.sh versions' before retrying."
        fi
        return "${reuse_status}"
    }
    if [[ -n ${replaced_target} && ${replaced_target} != "${previous_target}" &&
        -d ${root}/${replaced_target} && ! -L ${root}/${replaced_target} ]] \
        && ! publish_runtime_link "${root}" rejected "${replaced_target}"; then
        error "${component} ${previous_target} is active, but could not confirm the rollback record for ${replaced_target}. An update may install it again."
        return 1
    fi
    # Recovery can leave current and previous pointing to the same version.
    runtime_stderr "${component} rollback target is active: ${previous_target}."
    return 0
}

recover_invalid_active_runtime() {
    local component=$1
    local update_permission=${2:-}
    local active=''

    if active=$(component_path "${component}" recover); then
        case ${component} in
            yt-dlp) validate_installed_runtime yt-dlp "${active}" && return 0 ;;
            deno) validate_installed_runtime deno "${active}" && return 0 ;;
            *) return 2 ;;
        esac
    elif (($? == 3)); then
        return 1
    fi

    # A probe can fail after initial admission. Revoke the caller's update
    # or retention permission even when recovery reuses the same path.
    if [[ -n ${update_permission} ]]; then
        printf -v "${update_permission}" '%s' false || return 1
    fi
    warning "no usable active ${component} runtime was found. Checking for a previous version."
    if rollback_component "${component}"; then
        return 0
    elif (($? != 1)); then
        # A previous link could not be read reliably, or a verified
        # version may already be active. Leave recovery to the next lock.
        return 1
    fi

    warning "no verified previous ${component} runtime is usable; installing a fresh verified runtime."
    case ${component} in
        yt-dlp) bootstrap_ytdlp || return 1 ;;
        deno) bootstrap_deno || return 1 ;;
        *) return 2 ;;
    esac

    active=$(component_path "${component}") || return 1
    case ${component} in
        yt-dlp) validate_installed_runtime yt-dlp "${active}" ;;
        deno) validate_installed_runtime deno "${active}" ;;
        *) return 2 ;;
    esac
}

recover_invalid_active_runtimes() {
    # Update supplies independent flags. Ensure can revoke a shared flag.
    # Recovery can fail during cleanup after activating a verified runtime.
    recover_invalid_active_runtime yt-dlp "${1:-}" || {
        error 'could not complete yt-dlp runtime recovery.'
        return 1
    }
    recover_invalid_active_runtime deno "${2:-}" || {
        error 'could not complete Deno runtime recovery.'
        return 1
    }
}

acquire_runtime_lock_or_use_active() {
    local output_variable=$1
    local acquisition_error=$2
    local lock_status=0

    printf -v "${output_variable}" '%s' false
    if acquire_runtime_lock; then
        printf -v "${output_variable}" '%s' true
        return 0
    else
        lock_status=$?
    fi

    if ((lock_status == 75)) && validate_active_runtimes; then
        warning 'another runtime update is in progress; using the active verified runtimes.'
        return 0
    fi
    if ((lock_status == 75)); then
        error 'runtime update lock timed out and no valid active runtimes are available.'
    else
        error "${acquisition_error}"
    fi
    return "${lock_status}"
}

# Only an already validated pair under the manager's update lock can earn
# receipts. A previous boot with the same current links excludes readers
# still holding other attested paths on this local host. Never probe orphans.
maintain_runtime_versions() {
    local action=$1

    [[ ${BASHPID} == "${RUNTIME_CLEANUP_OWNER_BASHPID}" &&
        ${VALIDATED_YTDLP_PATH} == "${YTDLP_ROOT}/${VALIDATED_YTDLP_VERSION}/${YTDLP_ASSET}" &&
        ${VALIDATED_DENO_PATH} == "${DENO_ROOT}/${VALIDATED_DENO_VERSION}/deno" ]] || return 0
    # shellcheck disable=SC2310 # Lock inspection is an explicit predicate.
    runtime_lock_identity_is_safe true || return 0
    if ! run_child python3 -I -B - "${action}" "${RUNTIME_ROOT}" "${BASHPID}" "${LOCK_FD}" \
        "${VALIDATED_YTDLP_VERSION}" "${VALIDATED_DENO_VERSION}" >/dev/null 2>&1 <<'PY_RUNTIME_RETENTION'
import errno
import hashlib
import os
from pathlib import Path
import re
import stat
import sys
from contextlib import ExitStack

ATTR = "user.yt-dlp-aria2-downloader.runtime-v1"
UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
action, path, owner, lock_fd, yt_version, deno_version = sys.argv[1:]
try:
    boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    machine = Path("/etc/machine-id").read_text(encoding="ascii").strip()
except (OSError, UnicodeError):
    sys.exit(0)
if (not re.fullmatch(UUID, boot) or not re.fullmatch("[0-9a-f]{32}", machine)
        or machine == "0" * 32 or boot.replace("-", "") == "0" * 32):
    sys.exit(0)
components = {
    "yt-dlp": (yt_version, "yt-dlp_linux", r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}(?:\.[0-9]{6})?"),
    "deno": (deno_version, "deno", r"[0-9]+\.[0-9]+\.[0-9]+"),
}


def digest(*fields):
    return hashlib.sha256(ascii(fields).encode("ascii")).hexdigest()


def mount_id(fd):
    # A matching prefix cannot authorize collection without a complete record.
    mount_id_bytes = None
    with open(f"/proc/self/fdinfo/{fd}", "rb") as info:
        for line in info:
            if not line.endswith(b"\n") or b"\r" in line:
                raise ValueError
            if line.startswith(b"mnt_id:"):
                field = re.fullmatch(rb"mnt_id:[ \t]*([0-9]+)\n", line)
                if field is None or mount_id_bytes is not None:
                    raise ValueError
                mount_id_bytes = field[1]
    if mount_id_bytes is None:
        raise ValueError
    return mount_id_bytes


def private_directory_info(fd):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError
    return info


def same_directory(fd, name, parent=None):
    # A descriptor pins the directory, but its owner and mode can change.
    return os.path.samestat(private_directory_info(fd), os.stat(name, dir_fd=parent, follow_symlinks=False))


def directory(stack, name, parent=None):
    fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    stack.callback(os.close, fd)
    private_directory_info(fd)
    if parent is not None and mount_id(fd) != mount:
        raise ValueError
    return fd


def identity(info):
    # Device numbers can change across boots. Check the live mount and
    # device separately, including samestat immediately before removal.
    return (info.st_ino, info.st_uid, info.st_gid, info.st_mode,
            info.st_nlink, info.st_size, info.st_ctime_ns)


def link(fd, name, pattern, *, optional=False):
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        if optional:
            return "", ""
        raise
    # Once observed, even an optional link must remain readable.
    target = os.readlink(name, dir_fd=fd)
    if info.st_uid != os.geteuid() or info.st_nlink != 1 or not re.fullmatch(pattern, target):
        raise ValueError
    return target, digest(target, identity(info))


def protected():
    # The helper closes its copy of the lock. Check the original manager's
    # still-open descriptor against the named inode before each mutation.
    lock = os.stat("update.lock", dir_fd=root, follow_symlinks=False)
    if (str(os.getppid()) != owner or lock.st_mode != (stat.S_IFREG | 0o600)
            or lock.st_uid != os.geteuid() or lock.st_nlink != 1
            or not os.path.samestat(lock, os.stat(f"/proc/{owner}/fd/{lock_fd}"))
            or not same_directory(root, path)):
        raise ValueError
    result = {}
    for component, fd in roots.items():
        version, _, pattern = components[component]
        if not same_directory(fd, component, root):
            raise ValueError
        try:
            os.stat(".activation-journal", dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError
        current = link(fd, "current", pattern)
        if current[0] != version:
            raise ValueError
        previous = link(fd, "previous", pattern, optional=True)
        result[component] = current, previous
    return result


def inspect_version(fd, binary):
    with os.scandir(fd) as entries:
        if getattr(next(entries, None), "name", None) != binary or next(entries, None) is not None:
            raise ValueError
    item = os.open(binary, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
    try:
        info = os.fstat(item)
        if (mount_id(item) != mount or info.st_mode != (stat.S_IFREG | 0o755)
                or info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_size == 0):
            raise ValueError
    finally:
        os.close(item)
    # Writing a directory xattr changes its ctime, but not its mtime.
    folder = private_directory_info(fd)
    return folder.st_ino, folder.st_mtime_ns, identity(info)


def receipt(fd, component, name, evidence, current_hash=None):
    def encode(epoch, link_hash):
        seal = digest(ATTR, machine, path, component, name, epoch, link_hash, evidence)
        return f"{epoch}:{link_hash}:{seal}".encode("ascii")

    prior = None
    try:
        prior = os.getxattr(fd, ATTR)
    except OSError as error:
        if error.errno in (errno.ENOTSUP, errno.EPERM, errno.EACCES):
            sys.exit(0)
        if error.errno != errno.ENODATA:
            raise
    old_boot = None
    if prior is not None:
        text = prior.decode("ascii")
        if not re.fullmatch(fr"{UUID}:[0-9a-f]{{64}}:[0-9a-f]{{64}}", text):
            raise ValueError
        epoch, old_hash, _ = text.split(":")
        # A repaired active binary has a new inode. Only its fresh validation
        # authorizes a new receipt. An obsolete seal never permits collection.
        if prior == encode(epoch, old_hash) and (current_hash is None or old_hash == current_hash):
            old_boot = epoch
    if current_hash is not None:
        fresh = encode(boot, current_hash)
        if fresh != prior:
            if protected() != links or not same_directory(fd, name, roots[component]):
                raise ValueError
            try:
                os.setxattr(fd, ATTR, fresh, os.XATTR_CREATE if prior is None else os.XATTR_REPLACE)
            except OSError as error:
                if error.errno in (errno.ENOTSUP, errno.EPERM, errno.EACCES, errno.EROFS):
                    sys.exit(0)
                raise
    return old_boot


with ExitStack() as stack:
    root = directory(stack, path)
    mount = mount_id(root)
    with open("/proc/self/mountinfo", "rb") as mounts:
        source = next(row for row in mounts if row.startswith(mount + b" "))
    if source.split(b" - ", 1)[1].split()[0] not in {b"ext2", b"ext3", b"ext4", b"xfs", b"btrfs", b"tmpfs"}:
        sys.exit(0)
    roots = {key: directory(stack, key, root) for key in components}
    links = protected()
    epochs = set()
    for key, base in roots.items():
        active, asset, _ = components[key]
        active_fd = directory(stack, active, base)
        proof = inspect_version(active_fd, asset)
        epochs.add(receipt(active_fd, key, active, proof, links[key][0][1]))
    # Refresh the pair first. A partial write or interrupted collection must
    # not let another invocation repeat or widen this boot's deletion window.
    if action != "collect" or len(epochs) != 1 or None in epochs or boot in epochs:
        sys.exit(0)
    removal_refused = False
    for key, base in roots.items():
        active, asset, syntax = components[key]
        with os.scandir(base) as versions:
            for entry in versions:
                name = entry.name
                if name in (active, links[key][1][0]) or not re.fullmatch(syntax, name):
                    continue
                with ExitStack() as candidate:
                    try:
                        fd = directory(candidate, name, base)
                        proof = inspect_version(fd, asset)
                        if receipt(fd, key, name, proof) in (None, boot):
                            continue
                    except (OSError, ValueError):
                        continue
                    if protected() != links:
                        raise ValueError
                    if not same_directory(fd, name, base) or inspect_version(fd, asset) != proof:
                        continue
                    # Only a local refusal to remove this entry is recoverable.
                    # Keep identity checks and unexpected I/O failures fatal.
                    try:
                        os.unlink(asset, dir_fd=fd)
                    except PermissionError:
                        removal_refused = True
                        continue
                    if same_directory(fd, name, base):
                        try:
                            os.rmdir(name, dir_fd=base)
                        except PermissionError:
                            removal_refused = True
    if removal_refused:
        sys.exit(1)
PY_RUNTIME_RETENTION
    then
        warning 'runtime retention could not be completed safely.'
    fi
    return 0
}

update_runtime() {
    local lock_acquired=false
    local update_ytdlp_allowed=true update_deno_allowed=true
    local collect_allowed=true recorded_pair=''

    acquire_runtime_lock_or_use_active lock_acquired \
        'unable to acquire the runtime update lock safely.' || return $?
    [[ ${lock_acquired} == true ]] || return 0

    recover_all_activation_transactions collect_allowed || return 1
    # Recovery is local when a healthy previous exists. Do not immediately
    # replace that recovered component with an unrelated network update.
    recover_invalid_active_runtimes update_ytdlp_allowed update_deno_allowed || return 1
    if [[ ${collect_allowed} == true && ${update_ytdlp_allowed} == true && ${update_deno_allowed} == true ]]; then
        maintain_runtime_versions collect
        recorded_pair="${VALIDATED_YTDLP_VERSION}:${VALIDATED_DENO_VERSION}"
    fi

    if [[ ${update_ytdlp_allowed} == true ]] && ! update_ytdlp; then
        warning 'yt-dlp update check failed. Rechecking the active runtime.'
    fi
    if [[ ${update_deno_allowed} == true ]] && ! update_deno; then
        warning 'Deno update check failed. Rechecking the active runtime.'
    fi

    recover_invalid_active_runtimes || return 1
    if [[ ${recorded_pair} != "${VALIDATED_YTDLP_VERSION}:${VALIDATED_DENO_VERSION}" ]]; then
        maintain_runtime_versions record
    fi
}

ensure_runtime_locked() {
    local lock_acquired=false
    local collect_allowed=true

    acquire_runtime_lock_or_use_active lock_acquired \
        'unable to acquire the runtime update lock.' || return $?
    [[ ${lock_acquired} == true ]] || return 0

    recover_all_activation_transactions collect_allowed || return 1
    ensure_runtime collect_allowed collect_allowed || return 1

    recover_invalid_active_runtimes collect_allowed collect_allowed || return 1
    if [[ ${collect_allowed} == true ]]; then
        maintain_runtime_versions collect
    else
        maintain_runtime_versions record
    fi
}

rollback_runtime_locked() {
    local component=$1
    local lock_status=0
    if acquire_runtime_lock; then
        lock_status=0
    else
        lock_status=$?
        error 'unable to acquire the runtime update lock.'
        return "${lock_status}"
    fi
    recover_all_activation_transactions || return 1
    rollback_component "${component}" remember || return 1
}

initialize_runtime_layout() {
    local output_variable=$1
    local data_home=''
    local canonical_data_home=''
    local data_home_description='XDG_DATA_HOME'

    if [[ -z ${HOME:-} || ${HOME} != /* || ${HOME} == / ||
        ${HOME} == *$'\n'* || ${HOME} == *$'\r'* ]]; then
        error 'HOME must be a safe absolute non-root path.'
        return 64
    fi

    data_home=${XDG_DATA_HOME:-}
    if [[ ${data_home} != /* || ${data_home} == / ||
        ${data_home} == *$'\n'* || ${data_home} == *$'\r'* ]]; then
        data_home="${HOME}/.local/share"
        data_home_description='the default data directory (~/.local/share)'
    fi
    canonicalize_runtime_data_home "${data_home}" canonical_data_home "${data_home_description}" || return $?
    data_home=${canonical_data_home}
    readonly RUNTIME_ROOT="${data_home}/${APP_ID}/runtime"
    readonly YTDLP_ROOT="${RUNTIME_ROOT}/yt-dlp"
    readonly DENO_ROOT="${RUNTIME_ROOT}/deno"
    readonly LOCK_FILE="${RUNTIME_ROOT}/update.lock"
    printf -v "${output_variable}" '%s' "${data_home}"
}

initialize_runtime_policy() {
    YTDLP_CHANNEL=${YTDLP_ARIA2_YTDLP_CHANNEL:-${DEFAULT_YTDLP_CHANNEL}}
    case ${YTDLP_CHANNEL} in
        stable)
            YTDLP_RELEASE_REPOSITORY='yt-dlp/yt-dlp'
            YTDLP_CHANNEL_VERSION_PATTERN='^[0-9]{4}\.[0-9]{2}\.[0-9]{2}$'
            ;;
        nightly)
            YTDLP_RELEASE_REPOSITORY='yt-dlp/yt-dlp-nightly-builds'
            YTDLP_CHANNEL_VERSION_PATTERN='^[0-9]{4}\.[0-9]{2}\.[0-9]{2}\.[0-9]{6}$'
            ;;
        *)
            error 'unsupported yt-dlp channel; expected stable or nightly. [RUNTIME_CHANNEL] Set YTDLP_ARIA2_YTDLP_CHANNEL to stable or nightly before retrying.'
            return 64
            ;;
    esac
    readonly YTDLP_CHANNEL YTDLP_RELEASE_REPOSITORY YTDLP_CHANNEL_VERSION_PATTERN

    RUNTIME_LOCK_WAIT_SECONDS=${YTDLP_ARIA2_RUNTIME_LOCK_WAIT_SECONDS:-15}
    CURL_CONNECT_TIMEOUT_SECONDS=${YTDLP_ARIA2_RUNTIME_CONNECT_TIMEOUT_SECONDS:-15}
    CURL_MAX_TIME_SECONDS=${YTDLP_ARIA2_RUNTIME_MAX_TIME_SECONDS:-1800}
    CURL_RETRY_MAX_TIME_SECONDS=${YTDLP_ARIA2_RUNTIME_RETRY_MAX_TIME_SECONDS:-300}
    RUNTIME_VALIDATE_TIMEOUT_SECONDS=${YTDLP_ARIA2_RUNTIME_VALIDATE_TIMEOUT_SECONDS:-30}
    # Keep untrusted values separate from the fixed validation bounds.
    validate_bounded_uint YTDLP_ARIA2_RUNTIME_LOCK_WAIT_SECONDS "${RUNTIME_LOCK_WAIT_SECONDS}" \
        1 300 RUNTIME_LOCK_WAIT_SECONDS || return 64
    validate_bounded_uint YTDLP_ARIA2_RUNTIME_CONNECT_TIMEOUT_SECONDS "${CURL_CONNECT_TIMEOUT_SECONDS}" \
        1 300 CURL_CONNECT_TIMEOUT_SECONDS || return 64
    validate_bounded_uint YTDLP_ARIA2_RUNTIME_MAX_TIME_SECONDS "${CURL_MAX_TIME_SECONDS}" \
        10 1800 CURL_MAX_TIME_SECONDS || return 64
    validate_bounded_uint YTDLP_ARIA2_RUNTIME_RETRY_MAX_TIME_SECONDS "${CURL_RETRY_MAX_TIME_SECONDS}" \
        10 3600 CURL_RETRY_MAX_TIME_SECONDS || return 64
    validate_bounded_uint YTDLP_ARIA2_RUNTIME_VALIDATE_TIMEOUT_SECONDS "${RUNTIME_VALIDATE_TIMEOUT_SECONDS}" \
        5 120 RUNTIME_VALIDATE_TIMEOUT_SECONDS || return 64
    readonly RUNTIME_LOCK_WAIT_SECONDS CURL_CONNECT_TIMEOUT_SECONDS
    readonly CURL_MAX_TIME_SECONDS CURL_RETRY_MAX_TIME_SECONDS
    readonly RUNTIME_VALIDATE_TIMEOUT_SECONDS
}

is_supported_runtime_platform() (
    local machine='' rpm_arch=''
    grep -Eqx 'ID=(fedora|"fedora")' /etc/os-release || return 1
    grep -Eqx 'VERSION_ID=(45|"45")' /etc/os-release || return 1
    machine=$(uname -m) || return 1
    rpm_arch=$(rpm --eval '%{_arch}') || return 1
    [[ ${machine} == x86_64 && ${rpm_arch} == x86_64 ]]
)

initialize_runtime_platform() {
    local script_path=''
    local command_name=''

    # shellcheck disable=SC2310 # Platform admission is a read-only predicate.
    if ! is_supported_runtime_platform; then
        error 'managed runtimes require Fedora 45 x86_64.'
        return 69
    fi
    script_path=$(realpath -e -- "${BASH_SOURCE[0]}") || {
        error 'unable to resolve runtime manager path.'
        return 66
    }
    readonly SCRIPT_DIR=${script_path%/*}
    if [[ ! -f ${SCRIPT_DIR}/private-process-supervisor.py ||
        -L ${SCRIPT_DIR}/private-process-supervisor.py ||
        ! -r ${SCRIPT_DIR}/private-process-supervisor.py ]]; then
        error 'the timed-command supervisor is missing or unsafe.'
        return 66
    fi
    if ! python3 -I -B "${SCRIPT_DIR}/private-process-supervisor.py" --check-capabilities; then
        error 'Linux process supervision is unavailable; refusing runtime preparation.'
        return 69
    fi

    if [[ -f ${SCRIPT_DIR}/keys/yt-dlp-public.key ]]; then
        YTDLP_PUBLIC_KEY=${SCRIPT_DIR}/keys/yt-dlp-public.key
    elif [[ -f ${SCRIPT_DIR}/packaging/keys/yt-dlp-public.key ]]; then
        YTDLP_PUBLIC_KEY=${SCRIPT_DIR}/packaging/keys/yt-dlp-public.key
    else
        error 'yt-dlp signing key is missing.'
        return 66
    fi
    readonly YTDLP_PUBLIC_KEY

    readonly YTDLP_ASSET='yt-dlp_linux'
    readonly DENO_ASSET='deno-x86_64-unknown-linux-gnu.zip'

    for command_name in \
        bash chmod cmp curl env flock gpg gpgconf grep head install ln mkdir mktemp mv readlink realpath rm \
        python3 sha256sum stat uname unzip; do
        command -v "${command_name}" >/dev/null 2>&1 || {
            error "required runtime-manager command is absent: ${command_name}"
            return 127
        }
    done
}

prepare_runtime_storage() {
    local data_home=$1
    local managed_data_root="${data_home}/${APP_ID}"

    ensure_private_directory "${managed_data_root}" || return $?
    ensure_private_directory "${RUNTIME_ROOT}" || return $?
    ensure_private_directory "${YTDLP_ROOT}" || return $?
    ensure_private_directory "${DENO_ROOT}" || return $?
    validate_runtime_path_chain "${RUNTIME_ROOT}" || return $?
    record_runtime_data_home "${data_home}"
}

print_runtime_versions() {
    local installed_channel=stable
    require_runtime || return $?
    # A rollback or a change of update policy can leave the other channel active.
    [[ ${VALIDATED_YTDLP_VERSION} != *.*.*.* ]] || installed_channel=nightly
    printf 'yt-dlp %s (%s)\n' "${VALIDATED_YTDLP_VERSION}" "${installed_channel}" || return $?
    printf 'Deno %s\n' "${VALIDATED_DENO_VERSION}"
}

# Prepare both managed runtimes and emit the exact validation result consumed
# by download-video.sh. Values are line-safe because runtime layout validation
# rejects line breaks before any managed path is constructed.
print_engine_runtime_attestation() {
    local action=$1

    case ${action} in
        require)
            require_runtime || return $?
            ;;
        update)
            update_runtime || return $?
            ;;
        *)
            error 'prepare requires an action: update or require.'
            return 2
            ;;
    esac

    if [[ -z ${VALIDATED_YTDLP_VERSION} || -z ${VALIDATED_DENO_VERSION} ]] \
        || [[ ${VALIDATED_YTDLP_PATH} != "${YTDLP_ROOT}/${VALIDATED_YTDLP_VERSION}/${YTDLP_ASSET}" ]] \
        || [[ ${VALIDATED_DENO_PATH} != "${DENO_ROOT}/${VALIDATED_DENO_VERSION}/deno" ]]; then
        error 'managed runtime validation did not produce a complete engine attestation.'
        return 69
    fi

    printf 'runtime-contract=%s\n' "${ENGINE_RUNTIME_CONTRACT_VERSION}" || return $?
    printf 'yt-dlp-path=%s\n' "${VALIDATED_YTDLP_PATH}" || return $?
    printf 'yt-dlp-version=%s\n' "${VALIDATED_YTDLP_VERSION}" || return $?
    printf 'deno-path=%s\n' "${VALIDATED_DENO_PATH}" || return $?
    printf 'deno-version=%s\n' "${VALIDATED_DENO_VERSION}"
}

validate_runtime_command() {
    local command=${1:-}

    case ${command} in
        require | ensure | update | versions)
            (($# == 1)) || {
                error "${command} takes no arguments."
                return 2
            }
            ;;
        prepare)
            (($# == 2)) || {
                error 'prepare requires exactly one action: update or require.'
                return 2
            }
            [[ $2 == update || $2 == require ]] || {
                error 'prepare requires an action: update or require.'
                return 2
            }
            ;;
        path | rollback)
            (($# == 2)) || {
                error "${command} requires exactly one component: yt-dlp or deno."
                return 2
            }
            [[ $2 == yt-dlp || $2 == deno ]] || {
                error "unknown runtime component for ${command}: $2"
                return 2
            }
            ;;
        *)
            runtime_stderr "Usage: ${0##*/} {require|ensure|update|prepare update|prepare require|path yt-dlp|path deno|rollback yt-dlp|rollback deno|versions}"
            return 2
            ;;
    esac
}

dispatch_runtime_command() {
    case $1 in
        require) require_runtime ;;
        ensure) ensure_runtime_locked ;;
        update) update_runtime ;;
        prepare) print_engine_runtime_attestation "$2" ;;
        path) component_path "$2" ;;
        rollback) rollback_runtime_locked "$2" ;;
        versions) print_runtime_versions ;;
        *) return 2 ;;
    esac
}

main() {
    local runtime_data_home=''

    # Defer requests on function entry, before the first cleanup command.
    trap 'RUNTIME_TEMP_REGISTRATION_ACTIVE=true cleanup_runtime_manager' EXIT
    trap 'request_runtime_shutdown 129' HUP
    trap 'request_runtime_shutdown 130' INT
    trap 'request_runtime_shutdown 143' TERM
    # Reject malformed requests before creating managed directories or taking a lock.
    validate_runtime_command "$@" || exit $?
    initialize_runtime_layout runtime_data_home || exit $?
    initialize_runtime_policy || exit $?
    initialize_runtime_platform || exit $?
    prepare_runtime_storage "${runtime_data_home}" || exit $?
    dispatch_runtime_command "$@"
}

main "$@"
