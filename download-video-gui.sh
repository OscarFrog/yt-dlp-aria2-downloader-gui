#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : download-video-gui.sh
# Purpose     : Provide the Zenity interface and supervise one download session.
# ==============================================================================

set -euo pipefail
# Keep children in our group until setsid and expand /proc inventories even
# when the caller exports monitor or noglob through SHELLOPTS.
# Reopen our private log even with inherited noclobber.
# An inherited export attribute survives assignment, even after set +a.
# Keep the request and dialog diagnostics local to this shell.
# Turn off shell tracing before reading the private request.
set +amfCx
# An active ignore list can hide even our own procfs entry.
[[ -z ${GLOBIGNORE-} ]] || unset GLOBIGNORE
export -n URL ZENITY_ERROR
umask 077

readonly APP_NAME='yt-dlp aria2 downloader'
readonly PROFILE_LABEL_VIDEO='Complete video (MKV)'
readonly PROFILE_LABEL_YOUTUBE_HLS='YouTube video - Firefox cookies (HLS/MKV)'
readonly PROFILE_LABEL_AUDIO='Audio track (native format)'
readonly PROGRESS_DIALOG_WIDTH=700
readonly LOG_RETENTION_DAYS=15
readonly LOG_MAX_BYTES=8388608
# Both redactors need a fixed pattern even when output fails during EXIT.
readonly DIAGNOSTIC_SOURCE_PATTERN=$'\170\150\141\155\163\164\145\162'
readonly LOG_IDENTITY_SEPARATOR='============================================================'
readonly LOG_IDENTITY_TITLE='Diagnostic log information'
readonly ZENITY_CAPTURE_MAX_BYTES=65536
readonly GUI_CHILD_TERM_ATTEMPTS=10
readonly GUI_CHILD_KILL_ATTEMPTS=10
readonly CONFIG_MAX_BYTES=65536
readonly CONFIG_MAX_LINES=128
readonly PGID_WAIT_ATTEMPTS=50
readonly WORKER_TERM_ATTEMPTS=30
readonly WORKER_KILL_ATTEMPTS=20

APP_DIALOG_TITLE=${APP_NAME}
CONFIG_DIR=''
STATE_DIR=''
CONFIG_FILE=''
WORKER_PID=''
WORKER_PID_START_TIME=''
WORKER_PGID=''
WORKER_PGID_START_TIME=''
WORKER_IDENTITY_TOKEN=''
WORKER_ENGINE_SUPERVISION=false
TEMP_DIR=''
CLEANUP_DONE=false
DEFERRED_SIGNAL_STATUS=''
SIGNAL_REGISTRATION_ACTIVE=false
ZENITY_COMMAND=(zenity)
ZENITY_STATUS=0
ZENITY_ERROR=''
ZENITY_PID=''
ZENITY_START_TIME=''
ZENITY_CAPTURE_DIR=''
ZENITY_CAPTURE_IDENTITY=''
ZENITY_DIAGNOSTIC_DIR=''
ZENITY_DIAGNOSTIC_DIR_IDENTITY=''
ZENITY_DIAGNOSTIC_FILE_IDENTITY=''
PROGRESS_MONITOR_PID=''
PROGRESS_MONITOR_START_TIME=''
PROGRESS_PIPE=''
PROGRESS_MONITOR_ERROR_FILE=''
PROGRESS_DIALOG_ERROR_FILE=''
RUNTIME_TMPDIR=''
SCRIPT_DIR=''
SCRIPT_PATH=''
WAITED_WORKER_STATUS=''
WORKER_STATUS=''
# The session-private live path never becomes a retained snapshot path.
LOG_FILE=''
RETAINED_LOG_FILE=''
LOG_RETAINED=false
LOG_RETENTION_ATTEMPTED=false
LOG_TIMESTAMP=''
ARTE_VIDEO=false
ARTE_CATALOG_FILE=''
ARTE_SELECTION_FILE=''
PROGRESS_CHANNEL_FD=''

# Accept shared physical ancestors only when sticky-bit ownership rules keep a
# different UID from replacing private application paths below them.
private_directory_chain_is_safe() {
    local candidate=$1
    local component=''
    local current_path=/
    local metadata=''
    local mode=''
    local mode_value=0
    local owner=''
    local remainder=${candidate#/}
    local root_owner=''

    [[ ${candidate} == /* && -d ${candidate} ]] || return 1
    root_owner=$(stat -c '%u' -- / 2>/dev/null) || return 1
    [[ ${root_owner} =~ ^[0-9]+$ ]] || return 1

    while true; do
        [[ -d ${current_path} && ! -L ${current_path} ]] || return 1
        metadata=$(stat -c '%u:%a' -- "${current_path}" 2>/dev/null) \
            || return 1
        # A failed read can leave the preceding component's values intact.
        IFS=: read -r owner mode <<<"${metadata}" || return 1
        [[ ${metadata} == "${owner}:${mode}" && ${owner} =~ ^[0123456789]+$ &&
            ${mode} =~ ^[01234567]{3,4}$ ]] || return 1
        [[ ${owner} == 0 || ${owner} == "${root_owner}" ||
            ${owner} == "${EUID}" ]] || return 1
        mode_value=$((8#${mode}))
        if ((mode_value & 0022)) && ! ((mode_value & 01000)); then
            return 1
        fi

        [[ -n ${remainder} ]] || break
        if [[ ${remainder} == */* ]]; then
            component=${remainder%%/*}
            remainder=${remainder#*/}
        else
            component=${remainder}
            remainder=''
        fi
        [[ -n ${component} ]] || return 1
        current_path="${current_path%/}/${component}"
    done

    return 0
}

# Match ASCII controls and the UTF-8 encoding of C1 controls independently
# of the dialog locale. Raw continuation bytes can also belong to valid names.
gui_private_root_name_is_safe() {
    (($# == 1)) || return 2
    local LC_ALL=C
    local c1=$'\xc2[\x80-\x9f]'

    [[ $1 == /* && ! $1 =~ [[:cntrl:]] && ! $1 =~ ${c1} ]]
}

# Canonicalize an intended private root and authenticate the complete existing
# prefix. A later creator must revalidate the full chain after mkdir wins any
# race for the missing suffix.
resolve_private_directory_target() {
    local output_variable=$1
    local candidate=$2
    local existing_ancestor=''
    local resolved_candidate=''

    # shellcheck disable=SC2310 # Reject the input before canonicalization.
    gui_private_root_name_is_safe "${candidate}" || return 1
    # Keep a final LF in the target name distinct from realpath's newline.
    resolved_candidate=$(realpath -m -- "${candidate}" 2>/dev/null && printf '.') || return 1
    [[ ${resolved_candidate} == *$'\n.' ]] || return 1
    resolved_candidate=${resolved_candidate%$'\n.'}
    # shellcheck disable=SC2310 # A symlink may introduce a control character.
    gui_private_root_name_is_safe "${resolved_candidate}" || return 1
    printf -v "${output_variable}" '%s' "${resolved_candidate}" || return 1

    existing_ancestor=${resolved_candidate}
    while [[ ! -e ${existing_ancestor} && ! -L ${existing_ancestor} ]]; do
        [[ ${existing_ancestor} != / ]] || return 1
        existing_ancestor=${existing_ancestor%/*}
        [[ -n ${existing_ancestor} ]] || existing_ancestor=/
    done
    if [[ ! -d ${existing_ancestor} || -L ${existing_ancestor} ]]; then
        return 2
    fi
    # shellcheck disable=SC2310 # Failure rejects this candidate root.
    private_directory_chain_is_safe "${existing_ancestor}" || return 1

    return 0
}

initialize_gui_paths() {
    local config_home=''
    local config_home_candidate=''
    local config_home_status=0
    local fallback_config_home=''
    local fallback_state_home=''
    local state_home=''
    local state_home_candidate=''
    local state_home_status=0

    if [[ -z ${HOME:-} ]]; then
        show_error 'The HOME environment variable is not defined.'
        exit 1
    fi
    if [[ ${HOME} != /* ]]; then
        show_error 'The HOME environment variable must be an absolute path.'
        exit 1
    fi

    fallback_config_home="${HOME}/.config"
    fallback_state_home="${HOME}/.local/state"
    config_home_candidate=${XDG_CONFIG_HOME:-${fallback_config_home}}
    state_home_candidate=${XDG_STATE_HOME:-${fallback_state_home}}

    # shellcheck disable=SC2310 # Status 2 preserves an existing non-directory so the established save path can reject it.
    resolve_private_directory_target \
        config_home "${config_home_candidate}" || config_home_status=$?
    if ((config_home_status != 0 && config_home_status != 2)); then
        # shellcheck disable=SC2310 # The HOME fallback must independently validate.
        if ! resolve_private_directory_target \
            config_home "${fallback_config_home}"; then
            show_error 'No safe application configuration directory is available.'
            exit 1
        fi
    fi
    # shellcheck disable=SC2310 # Status 2 preserves an existing non-directory so session setup reports it.
    resolve_private_directory_target \
        state_home "${state_home_candidate}" || state_home_status=$?
    if ((state_home_status != 0 && state_home_status != 2)); then
        # shellcheck disable=SC2310 # The HOME fallback must independently validate.
        if ! resolve_private_directory_target \
            state_home "${fallback_state_home}"; then
            show_error 'No safe application state directory is available.'
            exit 1
        fi
    fi

    CONFIG_DIR="${config_home}/yt-dlp-aria2-downloader"
    STATE_DIR="${state_home}/yt-dlp-aria2-downloader"
    CONFIG_FILE="${CONFIG_DIR}/gui.conf"
    readonly CONFIG_DIR STATE_DIR CONFIG_FILE
}

# These lines are supplemental. Keep the status selected by startup or by
# the dialog's caller even when the diagnostic pipe has lost its reader.
gui_stderr() {
    (printf '%s\n' "$@" >&2) || :
}

# Accept exactly one nonempty LF-terminated record before substitution can
# discard a NUL or trailing empty lines. The producer's locale is independent
# of this byte count. All callers require pipefail.
read_gui_record() {
    local record=''

    if IFS= LC_ALL=C read -r -d '' -n 65536 record; then
        return 1
    elif (($? != 1)); then
        return 1
    fi
    [[ ${record} == *$'\n' ]] || return 1
    record=${record%$'\n'}
    [[ -n ${record} && ${record} != *$'\n'* ]] || return 1
    printf '%s' "${record}"
}

resolve_runtime_tmpdir() {
    local output_variable=$1
    local helper_path="${SCRIPT_DIR}/private-aria2-plan.py"
    local resolved_candidate=''

    if [[ -L ${helper_path} || ! -f ${helper_path} || ! -r ${helper_path} ]]; then
        gui_stderr 'Error: the private storage helper is missing or unsafe.'
        return 1
    fi
    # GUI URL input and live diagnostics need the same local-filesystem and
    # private-permission guarantees as the engine's authentication metadata.
    # shellcheck disable=SC2310 # Check the whole allocator pipeline explicitly.
    resolved_candidate=$(python3 -I -B "${helper_path}" private-root | read_gui_record) || return 1
    # shellcheck disable=SC2310 # Reject the entire path before exporting it.
    gui_private_root_name_is_safe "${resolved_candidate}" || return 1

    printf -v "${output_variable}" '%s' "${resolved_candidate}" || return 1
    return 0
}

handle_gui_signal() {
    local status=$1

    if [[ ${SIGNAL_REGISTRATION_ACTIVE} == true ||
        -n ${DEFERRED_SIGNAL_STATUS} ]]; then
        if [[ -z ${DEFERRED_SIGNAL_STATUS} ]]; then
            DEFERRED_SIGNAL_STATUS=${status}
        fi
        return 0
    fi

    exit "${status}"
}

begin_signal_registration() {
    SIGNAL_REGISTRATION_ACTIVE=true
}

finish_signal_registration() {
    SIGNAL_REGISTRATION_ACTIVE=false
    if [[ -n ${DEFERRED_SIGNAL_STATUS} ]]; then
        exit "${DEFERRED_SIGNAL_STATUS}"
    fi
}

show_error() {
    local ignored_output=''
    local message=$1

    run_zenity_capture ignored_output --error \
        --title="${APP_DIALOG_TITLE}" \
        --text="${message}" \
        --no-markup \
        --ok-label='Close' \
        --width=520
    if ((ZENITY_STATUS != 0)); then
        gui_stderr "Error: ${message}"
    fi

    return 0
}

# The private directory and its one payload have independent lifetimes.
# Compare birth time too where available, since a deleted inode can be reused.
read_zenity_diagnostic_identity() {
    (($# == 3)) || return 2
    local output_variable=$1
    local directory=$2
    local kind=$3
    local LC_ALL=C
    local path=''
    local metadata=''
    local expected=''

    [[ ${RUNTIME_TMPDIR} == /* &&
        ${directory} == "${RUNTIME_TMPDIR%/}"/zenity-diagnostic.???????? &&
        ${directory##*.} =~ ^[[:alnum:]]{8}$ &&
        -d ${directory} && ! -L ${directory} ]] || return 1
    case ${kind} in
        directory)
            path=${directory}
            expected="${EUID}:700:"
            ;;
        file)
            path="${directory}/diagnostic.txt"
            [[ -f ${path} && ! -L ${path} ]] || return 1
            expected="${EUID}:600:1:"
            ;;
        *) return 2 ;;
    esac
    metadata=$(LC_ALL=C TZ=UTC0 stat -c '%u:%a:%h:%d:%i:%w' -- "${path}" 2>/dev/null) || return 1
    [[ ${metadata} == "${expected}"* &&
        ${metadata} =~ ^[0-9]+:[0-9]+:[0-9]+:[0-9]+:[0-9]+:.+$ ]] || return 1
    printf -v "${output_variable}" '%s' "${metadata}"
}

zenity_diagnostic_matches_registration() {
    local identity=''
    local directory=${ZENITY_DIAGNOSTIC_DIR}

    # shellcheck disable=SC2310 # The directory must be confirmed before checking its payload.
    read_zenity_diagnostic_identity identity "${directory}" directory || return 1
    [[ ${identity} == "${ZENITY_DIAGNOSTIC_DIR_IDENTITY}" ]] || return 1
    if [[ -z ${ZENITY_DIAGNOSTIC_FILE_IDENTITY} ]]; then
        [[ ! -e ${directory}/diagnostic.txt && ! -L ${directory}/diagnostic.txt ]]
        return
    fi
    # shellcheck disable=SC2310 # Treat a failed inspection as lost ownership.
    read_zenity_diagnostic_identity identity "${directory}" file || return 1
    [[ ${identity} == "${ZENITY_DIAGNOSTIC_FILE_IDENTITY}" ]]
}

# Keep the creation descriptor until the filter finishes. Never reopen a
# name that could now refer to a different file. Scope noclobber locally.
write_zenity_diagnostic() {
    (($# == 2)) || return 2
    local -
    local directory=$1
    local diagnostic_text=$2
    local file="${directory}/diagnostic.txt"
    local identity=''

    [[ ! -e ${file} && ! -L ${file} ]] || return 1
    set -C
    {
        # shellcheck disable=SC2310 # Confirm the path and its open file before assigning ownership.
        read_zenity_diagnostic_identity identity "${directory}" file || return 1
        [[ ! -L ${file} && ${file} -ef /proc/${BASHPID}/fd/1 ]] || return 1
        ZENITY_DIAGNOSTIC_FILE_IDENTITY=${identity}
        printf '%s\n' "${diagnostic_text}" \
            | LC_ALL=C sed -E \
                -e 's#https?://[^[:space:]]+#[REDACTED_URL]#gI' \
                -e "s/${DIAGNOSTIC_SOURCE_PATTERN}/[REDACTED_SOURCE]/gI" \
            | tail -c "${ZENITY_CAPTURE_MAX_BYTES}"
    } >"${file}"
}

show_zenity_error() {
    local message=$1
    local diagnostic_dir=''
    local diagnostic_file=''
    local diagnostic_text=${ZENITY_ERROR}

    if [[ -z ${diagnostic_text} ]]; then
        show_error "${message}"
        return 0
    fi

    # shellcheck disable=SC2310 # Do not overwrite an unresolved registration.
    if ! remove_temporary_zenity_diagnostic; then
        show_error "${message}"$'\n\n''A safe diagnostic could not be prepared.'
        return 0
    fi
    begin_signal_registration
    # shellcheck disable=SC2310 # Reject failed allocation and malformed output before registration.
    if ! diagnostic_dir=$(mktemp -d \
        --tmpdir="${RUNTIME_TMPDIR}" zenity-diagnostic.XXXXXXXX && printf '.') \
        || [[ ${diagnostic_dir} != *$'\n.' ]] \
        || ! read_zenity_diagnostic_identity ZENITY_DIAGNOSTIC_DIR_IDENTITY \
            "${diagnostic_dir%$'\n.'}" directory; then
        finish_signal_registration
        show_error "${message}"$'\n\n''A safe diagnostic could not be prepared.'
        return 0
    fi
    diagnostic_dir=${diagnostic_dir%$'\n.'}
    ZENITY_DIAGNOSTIC_DIR=${diagnostic_dir}
    diagnostic_file="${diagnostic_dir}/diagnostic.txt"
    # shellcheck disable=SC2310 # A failed write must never offer a partial diagnostic.
    if ! write_zenity_diagnostic "${diagnostic_dir}" "${diagnostic_text}"; then
        finish_signal_registration
        # shellcheck disable=SC2310 # Never unlink an unregistered file.
        remove_temporary_zenity_diagnostic || true
        show_error "${message}"$'\n\n''A safe diagnostic could not be prepared.'
        return 0
    fi
    finish_signal_registration

    show_diagnostic_dialog \
        "${APP_DIALOG_TITLE}" \
        "${message}" \
        temporary \
        "${diagnostic_dir}" \
        "${diagnostic_file}"
    # shellcheck disable=SC2310 # Removal failure is reported internally; preserve the original Zenity error flow.
    remove_temporary_zenity_diagnostic || true
    return 0
}

# GLib decodes dialog arguments using LC_CTYPE, including Unicode media paths.
# Keep an existing UTF-8 environment intact; otherwise adapt only Zenity's
# character encoding without changing the GUI shell, worker or message locale.
# A locale diagnostic must veto the probe even when the exit status is
# zero. Forward only stdout to the record reader and reject any stderr byte.
gui_locale_charmap() {
    {
        locale charmap 2>&1 >&3 3>&- | {
            if IFS= LC_ALL=C read -r -d '' -n1 _; then
                return 1
            else
                [[ $? == 1 ]]
            fi
        }
    } 3>&1 | read_gui_record
}

zenity_locale_is_utf8() {
    local candidate=$1
    local charmap=''

    # shellcheck disable=SC2310 # A failed probe rejects only this candidate.
    charmap=$(LC_ALL="${candidate}" gui_locale_charmap) || return 1
    [[ ${charmap} == UTF-8 || ${charmap} == UTF8 ]]
}

initialize_zenity_command() {
    local charmap=''
    local candidate=''
    local selected=''
    local available=''
    local category=''

    ZENITY_COMMAND=(zenity)
    # locale may return zero while reporting invalid categories on stderr.
    # Its successful charmap protocol is exactly one nonempty line.
    # shellcheck disable=SC2310 # The probe explicitly propagates its pipeline status.
    if ! charmap=$(gui_locale_charmap); then
        gui_stderr 'Error: unable to inspect the character encoding for Zenity.'
        return 69
    fi
    if [[ ${charmap} == UTF-8 || ${charmap} == UTF8 ]]; then
        return 0
    fi
    # Names are candidates, never availability assumptions. Prefer neutral
    # UTF-8 categories, then accept any installed locale proven by libc.
    for candidate in C.UTF-8 C.utf8; do
        # shellcheck disable=SC2310 # Locale availability is a checked predicate.
        if zenity_locale_is_utf8 "${candidate}"; then
            selected=${candidate}
            break
        fi
    done
    if [[ -z ${selected} ]]; then
        if ! available=$(LC_ALL=C locale -a 2>/dev/null); then
            gui_stderr 'Error: unable to enumerate installed locales for Zenity.'
            return 69
        fi
        while IFS= read -r candidate; do
            [[ -n ${candidate} ]] || continue
            # shellcheck disable=SC2310 # Locale availability is a checked predicate.
            if zenity_locale_is_utf8 "${candidate}"; then
                selected=${candidate}
                break
            fi
        done <<<"${available}"
    fi
    if [[ -z ${selected} ]]; then
        gui_stderr 'Error: Zenity requires an installed UTF-8 locale to preserve Unicode text and paths.'
        return 69
    fi
    ZENITY_COMMAND=(env -u LC_ALL "LC_CTYPE=${selected}")
    if [[ -n ${LC_ALL:-} ]]; then
        # Removing LC_ALL must not expose previously shadowed category values.
        # Include GNU categories because the supported hosts are GNU/Linux.
        for category in LC_COLLATE LC_MESSAGES LC_MONETARY LC_NUMERIC LC_TIME \
            LC_ADDRESS LC_IDENTIFICATION LC_MEASUREMENT LC_NAME LC_PAPER LC_TELEPHONE; do
            ZENITY_COMMAND+=("${category}=${LC_ALL}")
        done
    fi
    ZENITY_COMMAND+=(zenity)
}

read_zenity_capture_identity() {
    local output_variable=$1
    local directory=${ZENITY_CAPTURE_DIR}
    local metadata=''

    [[ ${RUNTIME_TMPDIR} == /* &&
        ${directory} == "${RUNTIME_TMPDIR%/}"/zenity-capture.???????? &&
        -d ${directory} && ! -L ${directory} ]] || return 1
    metadata=$(LC_ALL=C stat -c '%d:%i' -- "${directory}" 2>/dev/null) || return 1
    [[ ${metadata} =~ ^[0-9]+:[0-9]+$ ]] || return 1
    printf -v "${output_variable}" '%s' "${metadata}"
}

# Keep ownership across an unsuccessful removal. A later dialog or EXIT
# may retry only the same directory, never a replacement at that name.
remove_zenity_capture() {
    local identity=''
    local removed=false

    [[ -n ${ZENITY_CAPTURE_DIR} ]] || return 0
    if [[ ${CLEANUP_DONE} != true ]]; then
        begin_signal_registration
    fi
    # shellcheck disable=SC2310 # An unconfirmed directory must be preserved.
    if ! read_zenity_capture_identity identity \
        || [[ ${identity} != "${ZENITY_CAPTURE_IDENTITY}" ]]; then
        gui_cleanup_warning 'unable to confirm the private Zenity capture identity.'
    elif rm -rf -- "${ZENITY_CAPTURE_DIR}" 2>/dev/null; then
        ZENITY_CAPTURE_DIR=''
        ZENITY_CAPTURE_IDENTITY=''
        removed=true
    else
        gui_cleanup_warning 'unable to remove the private Zenity capture.'
    fi
    if [[ ${CLEANUP_DONE} != true ]]; then
        finish_signal_registration
    fi
    [[ ${removed} == true ]]
}

# Count bytes, not characters, and never admit a partial or NUL-delimited reply.
read_zenity_output() {
    (($# == 4)) || return 2
    local LC_ALL=C
    local record=''
    local read_status=0

    [[ -f $2 && ! -L $2 ]] || return 1
    {
        IFS= read -r -d '' -n "$((ZENITY_CAPTURE_MAX_BYTES + 1))" record \
            || read_status=$?
    } 2>/dev/null <"$2" || return 1
    [[ ${read_status} == 1 && ${#record} == "$3" ]] || return 1
    case $4 in
        folder)
            # Remove only Zenity's LF. Preserve any other LF for the path validator.
            [[ ${record} == *$'\n' ]] || return 1
            record=${record%$'\n'}
            ;;
        entry)
            # Keep any extra line break for validation before trimming the URL.
            record=${record%$'\n'}
            ;;
        text)
            # Match command substitution's trailing LF removal on validated data.
            record=$(printf '%s' "${record}") || return 1
            ;;
        *) return 2 ;;
    esac
    printf -v "$1" '%s' "${record}"
}

# Only enter from a registered child. Replace it so the PID observed by
# the parent belongs to the dialog for its entire lifetime.
exec_zenity() {
    ((BASH_SUBSHELL > 0)) || return 70
    # Responses use Zenity's default statuses, even when an override is empty.
    export -n ZENITY_OK ZENITY_CANCEL ZENITY_ESC ZENITY_ERROR ZENITY_TIMEOUT ZENITY_EXTRA \
        DIALOG_OK DIALOG_CANCEL DIALOG_ESC DIALOG_ERROR DIALOG_TIMEOUT DIALOG_EXTRA || exit 70
    exec "${ZENITY_COMMAND[@]}" "$@"
}

run_zenity_capture() {
    local output_variable=$1
    shift
    local capture_size=''
    local error_file=''
    local error_snapshot=''
    local output_file=''
    local output=''
    local text_kind=text
    local restore_errexit=false
    local status=0

    if [[ ${1-} == --entry ]]; then
        text_kind=entry
    fi
    ZENITY_ERROR=''

    # shellcheck disable=SC2310 # Do not lose a pending capture to a new dialog.
    if ! remove_zenity_capture; then
        ZENITY_STATUS=70
        ZENITY_ERROR='A previous Zenity capture could not be removed.'
        printf -v "${output_variable}" '%s' ''
        return 0
    fi
    begin_signal_registration
    ZENITY_CAPTURE_DIR=$(mktemp -d \
        --tmpdir="${RUNTIME_TMPDIR}" zenity-capture.XXXXXXXX) || {
        ZENITY_CAPTURE_DIR=''
        finish_signal_registration
        ZENITY_STATUS=70
        ZENITY_ERROR='Unable to create the temporary Zenity capture directory.'
        printf -v "${output_variable}" '%s' ''
        return 0
    }
    # shellcheck disable=SC2310 # Withhold writes and deletion on failed admission.
    if ! read_zenity_capture_identity ZENITY_CAPTURE_IDENTITY; then
        ZENITY_CAPTURE_IDENTITY=''
        finish_signal_registration
        ZENITY_STATUS=70
        ZENITY_ERROR='Unable to identify the temporary Zenity capture directory.'
        printf -v "${output_variable}" '%s' ''
        return 0
    fi
    finish_signal_registration
    output_file="${ZENITY_CAPTURE_DIR}/stdout"
    error_file="${ZENITY_CAPTURE_DIR}/stderr"
    error_snapshot="${ZENITY_CAPTURE_DIR}/stderr-snapshot"
    # Redirect diagnostics before either open. A broken stderr must not
    # interrupt cleanup or turn a capture failure into a cancellation.
    if ! { : >"${output_file}" && : >"${error_file}"; } 2>/dev/null; then
        # shellcheck disable=SC2310 # Keep the original creation error.
        remove_zenity_capture || true
        ZENITY_STATUS=70
        ZENITY_ERROR='Unable to create the temporary Zenity capture files.'
        printf -v "${output_variable}" '%s' ''
        return 0
    fi

    begin_signal_registration
    # Bash can return 1 for a redirection failure before Zenity runs.
    # Reserve 1 for the dialog and keep private open diagnostics local.
    (
        exec 2>/dev/null || exit 70
        exec >"${output_file}" 2>"${error_file}" || exit 70
        exec_zenity "$@"
    ) &
    ZENITY_PID=$!
    # shellcheck disable=SC2310 # Missing launch identity revokes delivery only.
    gui_child_is_running "${ZENITY_PID}" ZENITY_START_TIME || ZENITY_START_TIME=''
    finish_signal_registration

    if [[ $- == *e* ]]; then
        restore_errexit=true
    fi
    set +e
    wait "${ZENITY_PID}"
    status=$?
    if [[ ${restore_errexit} == true ]]; then
        set -e
    fi
    ZENITY_PID=''
    ZENITY_START_TIME=''

    if [[ -s ${error_file} ]]; then
        # Inspect the bounded snapshot, not a size read before a producer may
        # append more bytes. No partial first line reaches the URL redactor.
        if ! tail -c "$((ZENITY_CAPTURE_MAX_BYTES + 1))" \
            -- "${error_file}" >"${error_snapshot}" 2>/dev/null \
            || ! capture_size=$(stat -c '%s' -- "${error_snapshot}" 2>/dev/null) \
            || [[ ! ${capture_size} =~ ^[0-9]{1,16}$ ]]; then
            ZENITY_ERROR='Unable to capture Zenity diagnostics safely.'
        elif ((10#${capture_size} > ZENITY_CAPTURE_MAX_BYTES)); then
            # Keep complete tail lines only: cutting a URL before its scheme
            # would prevent the later diagnostic redactor from recognizing it.
            if ! ZENITY_ERROR=$(sed '1d' -- "${error_snapshot}"); then
                ZENITY_ERROR='Unable to read Zenity diagnostics safely.'
            fi
        elif ! ZENITY_ERROR=$(<"${error_snapshot}"); then
            ZENITY_ERROR='Unable to read Zenity diagnostics safely.'
        fi
    fi
    # shellcheck disable=SC2310 # Both reader paths explicitly check status and byte count.
    if ! capture_size=$(stat -c '%s' -- "${output_file}" 2>/dev/null) \
        || [[ ! ${capture_size} =~ ^[0-9]{1,16}$ ]]; then
        status=70
        ZENITY_ERROR='Unable to inspect Zenity output.'
    elif ((10#${capture_size} > ZENITY_CAPTURE_MAX_BYTES)); then
        status=70
        ZENITY_ERROR='Zenity output exceeded the 64 KiB capture limit.'
    elif [[ ${1-} == --file-selection && ${status} == 0 ]]; then
        if ! read_zenity_output output "${output_file}" "${capture_size}" folder; then
            status=70
            ZENITY_ERROR='Unable to read the selected folder safely.'
        fi
    elif ! read_zenity_output output "${output_file}" "${capture_size}" "${text_kind}"; then
        status=70
        ZENITY_ERROR='Unable to read Zenity output safely.'
    fi
    # shellcheck disable=SC2310 # Preserve the collected dialog status.
    remove_zenity_capture || true

    case ${status} in
        0 | 1 | 5)
            ZENITY_STATUS=${status}
            ;;
        *)
            ZENITY_STATUS=70
            if [[ -z ${ZENITY_ERROR} ]]; then
                ZENITY_ERROR="Zenity exited with status ${status}."
            fi
            ;;
    esac

    printf -v "${output_variable}" '%s' "${output}"
    return 0
}

resolve_script_dir() {
    (($# == 2)) || return 2
    local directory_output_variable=$1
    local path_output_variable=$2
    local script_source=${BASH_SOURCE[0]}
    local script_path
    local script_dir

    if [[ ${script_source} != */* ]]; then
        if [[ -e ./${script_source} ]]; then
            script_source="./${script_source}"
        else
            script_source=$(type -P -- "${script_source}" && printf '.') || return 1
            [[ ${script_source} == *$'\n.' ]] || return 1
            script_source=${script_source%$'\n.'}
        fi
    fi

    # Keep terminal newlines in both the resolved filename and its parent.
    script_path=$(realpath -e -- "${script_source}" && printf '.') || return 1
    [[ ${script_path} == *$'\n.' ]] || return 1
    script_path=${script_path%$'\n.'}
    [[ ${script_path} == /* ]] || return 1
    script_dir=${script_path%/*}
    script_dir=${script_dir:-/}
    printf -v "${directory_output_variable}" '%s' "${script_dir}" || return 1
    printf -v "${path_output_variable}" '%s' "${script_path}" || return 1
    return 0
}

recover_worker_pgid() {
    local worker_pid=$1
    local children_file="/proc/${worker_pid}/task/${worker_pid}/children"
    local candidate
    local candidate_start_time=''
    local -a child_pids=()

    # With monitor mode disabled, the direct worker becomes the new session
    # leader without an intermediate setsid supervisor.
    # shellcheck disable=SC2310 # Bind both discovery routes to the captured direct child.
    worker_pid_is_current false || return 1
    [[ ${worker_pid} == "${WORKER_PID}" ]] || return 1
    # shellcheck disable=SC2310 # This predicate authenticates the recovered group.
    if process_is_session_group_leader \
        "${worker_pid}" "${BASHPID}" candidate_start_time false \
        && [[ ${candidate_start_time} == "${WORKER_PID_START_TIME}" ]]; then
        WORKER_PGID=${worker_pid} WORKER_PGID_START_TIME=${candidate_start_time}
        return 0
    fi

    [[ -r ${children_file} ]] || return 1
    # Keep the trailing space on every procfs PID so a truncated prefix cannot match.
    if ! { mapfile -d ' ' child_pids <"${children_file}"; } 2>/dev/null; then
        return 1
    fi

    for candidate in "${child_pids[@]}"; do
        [[ ${candidate} == *' ' ]] || continue
        candidate=${candidate% }
        [[ ${candidate} =~ ^[1-9][0-9]*$ ]] || continue
        candidate_start_time=''
        # shellcheck disable=SC2310 # This predicate authenticates the recovered group.
        if process_is_session_group_leader \
            "${candidate}" "${worker_pid}" candidate_start_time false \
            && worker_pid_is_current false; then
            WORKER_PGID=${candidate} WORKER_PGID_START_TIME=${candidate_start_time}
            return 0
        fi
    done

    return 1
}

process_is_session_group_leader() {
    (($# == 4)) || return 2
    local pid=$1
    local expected_parent=$2
    local output_variable=$3
    local allow_zombie=$4
    local -a stat_record=()
    local process_state=''
    local process_parent=''
    local process_group=''
    local process_session=''
    local process_start_time=''
    local -a process_fields=()

    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 1
    [[ -r /proc/${pid}/stat ]] || return 1
    # Linux comm may contain LF. Read the entire NUL-free stat record before splitting.
    if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${stat_record[0]-} != *$'\n' ]]; then
        return 1
    fi
    # A token-only group recheck must still refuse an ambiguous renamed leader.
    [[ -n ${expected_parent} || ${stat_record[0]%$'\n'} != *$'\n'* ]] || return 1
    IFS=' ' read -r -a process_fields <<<"${stat_record[0]##*) }" || return 1
    ((${#process_fields[@]} > 19)) || return 1
    process_state=${process_fields[0]}
    process_parent=${process_fields[1]}
    process_group=${process_fields[2]}
    process_session=${process_fields[3]}
    process_start_time=${process_fields[19]}

    [[ ${process_state} != X ]] || return 1
    if [[ ${allow_zombie} != true && ${process_state} == Z ]]; then
        return 1
    fi
    [[ ${process_group} == "${pid}" && ${process_session} == "${pid}" ]] \
        || return 1
    [[ -z ${expected_parent} || ${process_parent} == "${expected_parent}" ]] \
        || return 1
    [[ ${process_start_time} =~ ^[1-9][0-9]*$ ]] || return 1
    kill -0 -- "-${pid}" 2>/dev/null || return 1
    printf -v "${output_variable}" '%s' "${process_start_time}" || return 1
    return 0
}

worker_group_is_current() {
    local current_start_time=''
    local expected_parent=''

    [[ -n ${WORKER_PGID} && -n ${WORKER_PGID_START_TIME} &&
        -n ${WORKER_IDENTITY_TOKEN} ]] || return 1
    if [[ ${WORKER_PGID} == "${WORKER_PID}" ]]; then
        expected_parent=${BASHPID}
    else
        expected_parent=${WORKER_PID}
    fi

    # The registered leader is the strongest authority while it remains
    # visible. After Bash has reaped it asynchronously, an inherited private
    # token authenticates a same-session descendant instead of trusting a
    # potentially recycled numeric process-group identifier.
    # shellcheck disable=SC2310 # Both branches are identity predicates.
    if process_is_session_group_leader \
        "${WORKER_PGID}" "${expected_parent}" current_start_time true; then
        [[ ${current_start_time} == "${WORKER_PGID_START_TIME}" ]] \
            || return 1
        return 0
    fi
    [[ ${1:-} != leader-only ]] || return 1
    worker_group_has_identity_token
}

# Direct delivery also needs the SID from this same stat record.
process_is_direct_child_of() {
    (($# == 4 || $# == 5)) || return 2
    local pid=$1
    local expected_parent=$2
    local output_variable=$3
    local allow_zombie=$4
    local process_parent=''
    local -a stat_record=()
    local process_state=''
    local process_start_time=''
    local -a process_fields=()

    [[ ${pid} =~ ^[1-9][0-9]*$ && ${expected_parent} =~ ^[1-9][0-9]*$ ]] \
        || return 1
    [[ -r /proc/${pid}/stat ]] || return 1
    if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${stat_record[0]-} != *$'\n' ]]; then
        return 1
    fi
    IFS=' ' read -r -a process_fields <<<"${stat_record[0]##*) }" || return 1
    ((${#process_fields[@]} > 19)) || return 1
    process_state=${process_fields[0]}
    process_parent=${process_fields[1]}
    process_start_time=${process_fields[19]}

    [[ ${process_parent} == "${expected_parent}" &&
        ${process_state} != X ]] || return 1
    if [[ ${allow_zombie} != true && ${process_state} == Z ]]; then
        return 1
    fi
    [[ ${process_start_time} =~ ^[1-9][0-9]*$ ]] || return 1
    kill -0 -- "${pid}" 2>/dev/null || return 1
    if (($# == 5)); then
        [[ ${process_fields[3]} =~ ^[1-9][0-9]*$ ]] || return 1
        printf -v "$5" '%s' "${process_fields[3]}" || return 1
    fi
    printf -v "${output_variable}" '%s' "${process_start_time}" || return 1
    return 0
}

worker_pid_is_current() {
    (($# == 1 || $# == 2)) || return 2
    local allow_zombie=$1
    local current_start_time='' current_sid=''
    local -a session_output=()

    [[ -n ${WORKER_PID} && -n ${WORKER_PID_START_TIME} ]] || return 1
    if (($# == 2)); then
        session_output=(current_sid)
    fi
    # shellcheck disable=SC2310 # Failure is this identity predicate's result.
    process_is_direct_child_of \
        "${WORKER_PID}" "${BASHPID}" current_start_time "${allow_zombie}" "${session_output[@]}" \
        || return 1
    [[ ${current_start_time} == "${WORKER_PID_START_TIME}" ]] || return 1
    if (($# == 2)); then
        printf -v "$2" '%s' "${current_sid}" || return 1
    fi
}

process_has_worker_identity_token() {
    (($# == 1)) || return 2
    local pid=$1
    local environment_entry=''
    local environment_path="/proc/${pid}/environ"
    local expected_entry="YTDLP_ARIA2_GUI_WORKER_TOKEN=${WORKER_IDENTITY_TOKEN}"

    [[ ${pid} =~ ^[1-9][0-9]*$ && -n ${WORKER_IDENTITY_TOKEN} ]] || return 1
    # A terminated main thread can leave siblings with the inherited marker.
    # Only threads of this already observed TGID are eligible for this proof.
    # A missing task listing must not abort the independent leader read.
    local -a task_environments=()
    compgen -V task_environments -G "/proc/${pid}/task/[0-9]*/environ" || task_environments=()
    for environment_path in "/proc/${pid}/environ" "${task_environments[@]}"; do
        [[ -r ${environment_path} ]] || continue
        while IFS= read -r -d '' environment_entry; do
            if test "${environment_entry}" = "${expected_entry}"; then
                return 0
            fi
        done 2>/dev/null <"${environment_path}"
    done
    return 1
}

process_has_worker_group_identity() {
    (($# == 2 || $# == 3)) || return 2
    local pid=$1
    local expected_start_time=$2
    # Only a token check can return a newly authenticated start time.
    [[ $# == 2 || (-z ${expected_start_time} && $3 == member_start) ]] || return 2
    local observed_start_time=''
    local process_session=''
    local -a process_stat=()
    local process_state=''
    local -a process_fields=()

    [[ ${pid} =~ ^[1-9][0-9]*$ &&
        ${WORKER_PGID} =~ ^[1-9][0-9]*$ ]] || return 1
    [[ -r /proc/${pid}/stat ]] || return 1
    if ! { mapfile -d '' -n 1 process_stat <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${process_stat[0]-} != *$'\n' ]]; then
        return 1
    fi
    # A member's comm can span lines. Keep the stricter token-only
    # leader check from process_is_session_group_leader.
    [[ ${pid} != "${WORKER_PGID}" || ${process_stat[0]%$'\n'} != *$'\n'* ]] || return 1
    # stop_worker runs as a predicate. A failed split can still assign fields.
    IFS=' ' read -r -a process_fields <<<"${process_stat[0]##*) }" || return 1
    ((${#process_fields[@]} > 19)) || return 1
    process_state=${process_fields[0]}
    process_session=${process_fields[3]}
    observed_start_time=${process_fields[19]}
    [[ ${process_session} == "${WORKER_PGID}" &&
        ${observed_start_time} =~ ^[1-9][0-9]*$ ]] || return 1
    # shellcheck disable=SC2310 # A zombie main thread alone cannot revoke live-task identity.
    if [[ ${process_state} == Z || ${process_state} == X ]] \
        && process_threads_are_quiescent "${pid}" "${observed_start_time}"; then
        return 1
    fi

    if [[ -n ${expected_start_time} ]]; then
        [[ ${observed_start_time} == "${expected_start_time}" ]] \
            || return 1
        return 0
    fi

    # shellcheck disable=SC2310 # Failure is this identity predicate's result.
    process_has_worker_identity_token "${pid}" || return 1
    # Recheck the same PID and its group fields after reading /proc/PID/environ
    # so an exiting token-bearing process cannot authenticate a replacement.
    # shellcheck disable=SC2310 # A failed identity predicate must leave the output untouched.
    process_has_worker_group_identity "${pid}" "${observed_start_time}" || return 1
    if (($# == 3)); then
        printf -v "$3" '%s' "${observed_start_time}" || return 1
    fi
}

worker_group_has_identity_token() {
    local process_dir=''
    local process_pid=''

    [[ ${WORKER_PGID} =~ ^[1-9][0-9]*$ &&
        -n ${WORKER_IDENTITY_TOKEN} ]] || return 1
    for process_dir in /proc/[0-9]*; do
        [[ -d ${process_dir} ]] || continue
        process_pid=${process_dir##*/}
        # shellcheck disable=SC2310 # Every candidate must prove group and token identity.
        if process_has_worker_group_identity "${process_pid}" ''; then
            return 0
        fi
    done
    return 1
}

# A zombie leader can retain live sibling threads and their shared FDs.
process_threads_are_quiescent() {
    local pid=$1 expected_start=$2 task_path task_observation
    local tasks="" previous_tasks=""
    local -a fields=() task_stat=() task_paths=()

    for task_observation in 1 2; do
        tasks=""
        # A disappearing task list must veto cleanup even under failglob.
        compgen -V task_paths -G "/proc/${pid}/task/[0-9]*" || return 1
        for task_path in "${task_paths[@]}"; do
            task_path+=/stat
            if ! { mapfile -d '' -n 1 task_stat <"${task_path}"; } 2>/dev/null \
                || [[ ${task_stat[0]-} != *$'\n' ]]; then
                return 1
            fi
            IFS=' ' read -r -a fields <<<"${task_stat[0]##*) }" || return 1
            ((${#fields[@]} > 19)) || return 1
            [[ ${fields[19]} =~ ^[0123456789]+$ ]] || return 1
            [[ ${fields[0]} == Z || ${fields[0]} == X ]] || return 1
            tasks+="${task_path}:${fields[19]} "
        done
        [[ -n ${tasks} ]] || return 1
        [[ ${task_observation} != 2 || ${tasks} == "${previous_tasks}" ]] || return 1
        previous_tasks=${tasks}
    done
    if ! { mapfile -d '' -n 1 task_stat <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${task_stat[0]-} != *$'\n' ]]; then
        return 1
    fi
    IFS=' ' read -r -a fields <<<"${task_stat[0]##*) }" || return 1
    [[ ${fields[19]:-} == "${expected_start}" ]]
}

worker_group_has_live_member() {
    local process_dir=''
    local -a process_stat=()
    local observation members='' previous_members='' inventory_self_seen=false
    local -a process_fields=()

    [[ ${WORKER_PGID} =~ ^[1-9][0-9]*$ ]] || return 1
    # The second complete inventory catches a child forked after the first
    # glob expansion, even when its parent has already become a zombie.
    for observation in 1 2; do
        members=''
        inventory_self_seen=false
        for process_dir in /proc/[0-9]*; do
            if [[ ${process_dir} == /proc/"${BASHPID}" ]]; then
                inventory_self_seen=true
                continue
            fi
            if ! { mapfile -d '' -n 1 process_stat <"${process_dir}/stat"; } 2>/dev/null \
                || [[ ${process_stat[0]-} != *$'\n' ]]; then
                [[ ! -d ${process_dir} ]] || return 0
                # shellcheck disable=SC2310 # An uncertain lookup vetoes cleanup.
                process_directory_is_absent "${process_dir}" || return 0
                continue
            fi
            IFS=' ' read -r -a process_fields <<<"${process_stat[0]##*) }" || return 0
            ((${#process_fields[@]} > 19)) || return 0
            [[ ${process_fields[3]} =~ ^(0|[123456789][0123456789]*)$ ]] || return 0
            [[ ${process_fields[3]} == "${WORKER_PGID}" ]] || continue
            [[ ${process_fields[19]} =~ ^[0123456789]+$ ]] || return 0
            [[ ${process_fields[0]} == Z || ${process_fields[0]} == X ]] || return 0
            # shellcheck disable=SC2310 # A zombie main thread can have living siblings.
            process_threads_are_quiescent "${process_dir##*/}" "${process_fields[19]}" || return 0
            members+="${process_dir}:${process_fields[19]} "
        done
        [[ ${inventory_self_seen} == true ]] || return 0
        if [[ ${observation} == 2 && ${members} != "${previous_members}" ]]; then
            return 0
        fi
        previous_members=${members}
    done
    return 1
}

worker_group_is_absent() {
    [[ ${WORKER_PGID} =~ ^[1-9][0-9]*$ ]] || return 1

    # Losing the token revokes signaling authority, not cleanup ownership.
    # ESRCH allows empty inventories but does not prove session exit. An incomplete
    # observation never authorizes cleanup or a real termination signal.
    python3 -I -B - "${WORKER_PGID}" <<'PY_GUI_GROUP_ABSENT'
import os
from pathlib import Path
import sys

def process_paths():
    """An explicit directory scan must fail, rather than silently match nothing."""
    paths = [entry / 'stat' for entry in Path('/proc').iterdir()
             if entry.name.isdecimal()]
    if Path(f'/proc/{os.getpid()}/stat') not in paths:
        raise OSError('incomplete process inventory')
    return paths


def process_stat(path):
    record = path.read_text(encoding='ascii', errors='surrogateescape', newline='')
    if not record.startswith(f'{path.parent.name} (') or not record.endswith('\n'):
        raise OSError('incomplete process identity')
    return record.rsplit(') ', 1)[1].split()


def process_quiescent(pid, start):
    """A zombie thread-group leader can still have running sibling threads."""
    previous = None
    for attempt in (0, 1):
        fields = process_stat(Path(f'/proc/{pid}/stat'))
        if not fields[19].isdecimal() or fields[19] != str(start) or fields[0] not in ('Z', 'X'):
            return False
        tasks = set()
        for task in Path(f'/proc/{pid}/task').iterdir():
            row = process_stat(task / 'stat')
            if row[0] not in ('Z', 'X') or not row[19].isdecimal():
                return False
            tasks.add((task.name, row[19]))
        if not tasks or (attempt and tasks != previous):
            return False
        previous = tasks
    return True


def group_member(fields, number):
    # Check both identities before matching either. A short row or an
    # ambiguous foreign group cannot establish that cleanup is safe.
    if len(fields) <= 19:
        raise ValueError('incomplete process identity')
    for identity in fields[2:4]:
        if not identity.isdecimal() or (identity != '0' and identity.startswith('0')):
            raise ValueError('invalid process group or session')
    return str(number) in fields[2:4]


number = int(sys.argv[1])
# A missing process group can still have live members in other groups of this session.
group_missing = False
try:
    os.kill(-number, 0)
except ProcessLookupError:
    group_missing = True
except OSError:
    sys.exit(1)
# An orphaned zombie still makes kill(0) succeed, but owns no live descriptor
# and cannot create a new child. Require a complete observation and revalidate
# the positive zombie witnesses instead of waiting for an external reaper.
zombies = []
try:
    for path in process_paths():
        try:
            fields = process_stat(path)
        except FileNotFoundError:
            continue
        if group_member(fields, number):
            if not process_quiescent(path.parent.name, fields[19]):
                sys.exit(1)
            zombies.append((path, fields[19]))
    if not zombies and not group_missing:
        sys.exit(1)
    # A member can fork after the first /proc enumeration and then become a
    # zombie. A second complete inventory must match before witnesses grant
    # quiescence; checking only the previously enumerated PIDs misses that child.
    repeated = []
    for path in process_paths():
        try:
            fields = process_stat(path)
        except FileNotFoundError:
            continue
        if group_member(fields, number):
            if not process_quiescent(path.parent.name, fields[19]):
                sys.exit(1)
            repeated.append((path, fields[19]))
    if set(repeated) != set(zombies):
        sys.exit(1)
    for path, start in zombies:
        try:
            fields = process_stat(path)
        except FileNotFoundError:
            continue
        if not group_member(fields, number) or fields[19] != start or not process_quiescent(path.parent.name, start):
            sys.exit(1)
except (OSError, ValueError, IndexError):
    sys.exit(1)
sys.exit(0)
PY_GUI_GROUP_ABSENT
}

worker_group_may_be_alive() {
    [[ -n ${WORKER_PGID} ]] || return 1
    # A visible member vetoes cleanup even without a readable inherited token.
    # With authenticated authority, a zombie-only group is already quiescent.
    # Without it, an incomplete process-table snapshot cannot prove absence.
    # shellcheck disable=SC2310 # These predicates distinguish presence from authority.
    if worker_group_has_live_member; then
        return 0
    elif worker_group_is_current leader-only; then
        return 1
    # A surviving token holder is fresh evidence against cleanup.
    elif worker_group_has_identity_token; then
        return 0
    fi
    # shellcheck disable=SC2310 # This checked predicate reports only confirmed absence.
    ! worker_group_is_absent
}

process_is_running() {
    local pid=$1
    local expected_start=${2-}
    local -a stat_record=() fields=()

    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 1
    if ! kill -0 -- "${pid}" 2>/dev/null && [[ ! -d /proc/${pid} ]]; then
        # A refused probe can precede setsid while the child is still live.
        # Only confirmed absence permits the caller to consider waiting.
        # shellcheck disable=SC2310 # Uncertainty must retain the worker.
        process_directory_is_absent "/proc/${pid}" || return 0
        return 1
    fi

    # Do not let an unrelated replacement keep the GUI waiting. A different
    # direct child could own this number in Bash too, so never wait for it.
    if [[ -r /proc/${pid}/stat ]]; then
        if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
            || [[ ${stat_record[0]-} != "${pid} ("*") "*$'\n' ]]; then
            return 0
        fi
        IFS=' ' read -r -a fields <<<"${stat_record[0]##*) }" || return 0
        [[ ${fields[19]-} =~ ^[1-9][0-9]*$ ]] || return 0
        if [[ -n ${expected_start} && ${fields[19]} != "${expected_start}" ]]; then
            [[ ${expected_start} =~ ^[1-9][0-9]*$ &&
                ${fields[1]} =~ ^(0|[1-9][0-9]*)$ && ${fields[1]} != "${BASHPID}" ]] || return 0
            return 2
        fi
        [[ ${fields[0]} != Z && ${fields[0]} != X ]] || return 1
    fi

    return 0
}

# Optional outputs capture the launch generation or bind a later delivery.
gui_child_is_running() {
    (($# >= 1 && $# <= 3)) || return 2
    local pid=$1
    local -a stat_record=()
    local -a process_fields=()

    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 1
    if [[ ! -r /proc/${pid}/stat ]]; then
        return 1
    fi
    if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${stat_record[0]-} != "${pid} ("*$'\n' ]]; then
        return 1
    fi
    IFS=' ' read -r -a process_fields <<<"${stat_record[0]##*) }" || return 1
    ((${#process_fields[@]} >= 20)) || return 1
    [[ ${process_fields[1]} == "${BASHPID}" &&
        ${process_fields[0]} != Z && ${process_fields[0]} != X &&
        ${process_fields[19]} =~ ^[1-9][0-9]*$ ]] || return 1

    if (($# == 3)); then
        [[ ${process_fields[3]} =~ ^[1-9][0-9]*$ ]] || return 1
        printf -v "$3" '%s' "${process_fields[3]}" || return 1
    fi
    if (($# >= 2)); then
        printf -v "$2" '%s' "${process_fields[19]}" || return 1
    fi
}

signal_gui_children() {
    local signal_name=$1 slot
    local current_start='' session_id=''
    local -a pids=("${ZENITY_PID}" "${PROGRESS_MONITOR_PID}")
    local -a starts=("${ZENITY_START_TIME}" "${PROGRESS_MONITOR_START_TIME}")

    for slot in 0 1; do
        [[ -n ${pids[slot]} && -n ${starts[slot]} ]] || continue
        # The pidfd helper rechecks start and session after opening the PID.
        # A refusal leaves the shutdown veto intact without a numeric retry.
        # shellcheck disable=SC2310 # Identity predicates may revoke delivery.
        if gui_child_is_running "${pids[slot]}" current_start session_id \
            && [[ ${current_start} == "${starts[slot]}" ]]; then
            signal_owned_process "${pids[slot]}" "${current_start}" "${session_id}" "${signal_name}" || true
        fi
    done
}

gui_children_are_running() {
    local child_pid=''
    local -a stat_record=() fields=()

    # A blocking wait needs proof that every thread has stopped. A refused
    # signal probe or the state of the main thread alone cannot supply it.
    for child_pid in "${ZENITY_PID}" "${PROGRESS_MONITOR_PID}"; do
        [[ -n ${child_pid} ]] || continue
        [[ ${child_pid} =~ ^[1-9][0-9]*$ ]] || return 0
        if ! kill -0 -- "${child_pid}" 2>/dev/null; then
            # shellcheck disable=SC2310 # Only confirmed absence permits collection.
            process_directory_is_absent "/proc/${child_pid}" || return 0
            continue
        fi
        if ! { mapfile -d '' -n 1 stat_record <"/proc/${child_pid}/stat"; } 2>/dev/null \
            || [[ ${stat_record[0]-} != "${child_pid} ("*") "*$'\n' ]]; then
            return 0
        fi
        IFS=' ' read -r -a fields <<<"${stat_record[0]##*) }" || return 0
        [[ ${fields[0]-} == Z || ${fields[0]-} == X ]] || return 0
        [[ ${fields[19]-} =~ ^[1-9][0-9]*$ ]] || return 0
        # shellcheck disable=SC2310 # Live siblings and uncertain inventories veto wait.
        process_threads_are_quiescent "${child_pid}" "${fields[19]}" || return 0
    done
    return 1
}

reap_gui_children() {
    local child_pid=''

    for child_pid in "${ZENITY_PID}" "${PROGRESS_MONITOR_PID}"; do
        [[ -n ${child_pid} ]] || continue
        set +e
        wait "${child_pid}" 2>/dev/null
        set -e
    done
    ZENITY_PID=''
    ZENITY_START_TIME=''
    PROGRESS_MONITOR_PID=''
    PROGRESS_MONITOR_START_TIME=''
}

stop_gui_children() {
    local attempt

    # Keep both grace periods when sleep fails inside a conditional caller.
    # Only the liveness checks can authorize a wait, even if both timers fail.
    signal_gui_children TERM
    for ((attempt = 0; attempt < GUI_CHILD_TERM_ATTEMPTS; attempt++)); do
        # shellcheck disable=SC2310 # This is the bounded shutdown predicate.
        if ! gui_children_are_running; then
            reap_gui_children
            return 0
        fi
        sleep 0.1 || python3 -I -S -B -c "import time; time.sleep(0.1)" || :
    done

    signal_gui_children KILL
    for ((attempt = 0; attempt < GUI_CHILD_KILL_ATTEMPTS; attempt++)); do
        # shellcheck disable=SC2310 # This is the bounded shutdown predicate.
        if ! gui_children_are_running; then
            reap_gui_children
            return 0
        fi
        sleep 0.1 || python3 -I -S -B -c "import time; time.sleep(0.1)" || :
    done

    return 1
}

worker_tree_alive() {
    if [[ -n ${WORKER_PGID} ]]; then
        # shellcheck disable=SC2310 # Unauthenticated presence still vetoes cleanup.
        if worker_group_may_be_alive; then
            return 0
        fi
    fi
    if [[ -n ${WORKER_PID} ]]; then
        # shellcheck disable=SC2310 # Expected failure means the worker exited or lost identity.
        if worker_pid_is_current false; then
            return 0
        fi
        return 1
    fi
    return 1
}

signal_worker_tree() {
    local signal_name=$1
    local children_file
    local candidate
    local signaled_target=false
    local group_status=75 child_status wrapper_status
    local -A attempted=()
    local candidate_start_time='' candidate_sid='' wrapper_sid=''
    local -a child_pids=()

    if [[ -z ${WORKER_PGID} && -n ${WORKER_PID} ]]; then
        # A missing PGID is expected while the setsid child is not yet visible.
        # shellcheck disable=SC2310 # Failed recovery leaves only authenticated direct-child fallback authority.
        if ! recover_worker_pgid "${WORKER_PID}"; then
            :
        fi
    fi

    if [[ ${signal_name} == KILL ]]; then
        # A current engine exclusively owns escalation within its session.
        # Concurrent STOP/CONT decisions by two supervisors would reopen the
        # fork window that the engine's frozen-child inspection closes.
        # shellcheck disable=SC2310 # Only the authenticated engine receives control.
        if [[ ${WORKER_ENGINE_SUPERVISION} == true && -n ${WORKER_PGID} ]] \
            && process_has_worker_group_identity "${WORKER_PGID}" "${WORKER_PGID_START_TIME}"; then
            signal_owned_process "${WORKER_PGID}" "${WORKER_PGID_START_TIME}" "${WORKER_PGID}" CONT || true
            return 0
        fi
        # Stop consumers first. Killing their engine would release its legacy
        # reservation even when a consumer closed all inherited lock FDs.
        signal_worker_consumers_kill
        return 0
    fi

    # Snapshot direct children before signaling anything. If the session leader
    # exits during shutdown, its /proc children entry disappears.
    # shellcheck disable=SC2310 # A current direct-child identity gates the snapshot.
    if [[ -n ${WORKER_PID} ]] && worker_pid_is_current false; then
        children_file="/proc/${WORKER_PID}/task/${WORKER_PID}/children"
        if [[ -r ${children_file} ]]; then
            { mapfile -d ' ' child_pids <"${children_file}"; } 2>/dev/null || child_pids=()
        fi
    fi

    # A successful existence probe cannot establish delivery.
    if [[ -n ${WORKER_PGID} ]]; then
        # shellcheck disable=SC2310 # Only an authenticated leader can receive a group request.
        if worker_group_is_current && worker_group_has_live_member; then
            group_status=0
            # shellcheck disable=SC2310 # A refusal allows only independently authenticated fallback.
            signal_owned_process "${WORKER_PGID}" "${WORKER_PGID_START_TIME}" \
                "${WORKER_PGID}" "${signal_name}" group || group_status=$?
        fi
    fi

    # timeout and timed probes can own another group in this session. A
    # successful main-group signal does not cover them. Each extra target
    # must independently prove the inherited token and unchanged identity.
    local process_dir process_pid member_start=''
    local -a process_fields=() process_stat=()
    for process_dir in /proc/[0-9]*; do
        process_pid=${process_dir##*/}
        # shellcheck disable=SC2310 # Token plus revalidated session identity grants authority.
        if process_has_worker_group_identity "${process_pid}" '' member_start; then
            if ! { mapfile -d '' -n 1 process_stat <"${process_dir}/stat"; } 2>/dev/null \
                || [[ ${process_stat[0]-} != *$'\n' ]]; then
                continue
            fi
            IFS=' ' read -r -a process_fields <<<"${process_stat[0]##*) }" || continue
            # A second stat may be short or describe a replacement without the token.
            [[ ${process_fields[19]:-} == "${member_start}" ]] || continue
            [[ ${group_status} == 75 || ${process_fields[2]} != "${WORKER_PGID}" ]] || continue
            # shellcheck disable=SC2310 # Recheck immediately before individual delivery.
            if process_has_worker_group_identity "${process_pid}" "${member_start}"; then
                attempted[${process_pid}]=${member_start}
                signal_owned_process "${process_pid}" "${member_start}" "${WORKER_PGID}" "${signal_name}" || true
            fi
        fi
    done

    # Revalidate every snapshotted direct child
    # immediately before using it as either a group or direct-process target.
    if [[ ${group_status} == 75 ]]; then
        for candidate in "${child_pids[@]}"; do
            [[ ${candidate} == *' ' ]] || continue
            candidate=${candidate% }
            [[ ${candidate} =~ ^[1-9][0-9]*$ ]] || continue

            candidate_start_time=''
            # shellcheck disable=SC2310 # Each branch authenticates the current child before signaling.
            if process_is_session_group_leader \
                "${candidate}" "${WORKER_PID}" candidate_start_time false; then
                candidate_sid=${candidate}
                # A second group send could hit members already handled
                # by token. Only a previously unknown leader is eligible.
                if [[ ${candidate} != "${WORKER_PGID}" ]]; then
                    # shellcheck disable=SC2310 # Revalidate the launcher after the child probe.
                    worker_pid_is_current false || continue
                    child_status=0
                    # shellcheck disable=SC2310 # Refusal permits direct delivery to this child.
                    signal_owned_process "${candidate}" "${candidate_start_time}" \
                        "${candidate_sid}" "${signal_name}" group || child_status=$?
                    if [[ ${child_status} != 75 ]]; then
                        [[ ${child_status} != 0 ]] || signaled_target=true
                        continue
                    fi
                fi
            elif ! process_is_direct_child_of \
                "${candidate}" "${WORKER_PID}" candidate_start_time false candidate_sid; then
                continue
            fi
            # shellcheck disable=SC2310 # Recheck the launcher before direct fallback.
            if [[ ${attempted[${candidate}]-} != "${candidate_start_time}" ]] \
                && worker_pid_is_current false \
                && signal_owned_process "${candidate}" "${candidate_start_time}" "${candidate_sid}" "${signal_name}"; then
                signaled_target=true
            fi
        done
    fi

    # Avoid a redundant direct graceful signal after a group member was reached.
    # KILL always uses frozen inspection above, including before PGID discovery.
    # shellcheck disable=SC2310 # The launch identity gates direct-PID fallback delivery.
    if [[ ${group_status} == 75 && ${signaled_target} == false && -n ${WORKER_PID} ]] \
        && [[ ${attempted[${WORKER_PID}]-} != "${WORKER_PID_START_TIME}" ]] \
        && worker_pid_is_current false wrapper_sid; then
        wrapper_status=0
        # shellcheck disable=SC2310 # Only a refusal permits renewed discovery.
        signal_owned_process "${WORKER_PID}" "${WORKER_PID_START_TIME}" \
            "${wrapper_sid}" "${signal_name}" || wrapper_status=$?
        # shellcheck disable=SC2310 # Failed recovery ends this request.
        if [[ ${wrapper_status} == 75 && -z ${WORKER_PGID} && ${wrapper_sid} != "${WORKER_PID}" ]] \
            && recover_worker_pgid "${WORKER_PID}"; then
            # The launch child can call setsid after the SID read above. That
            # refusal must not lose the only graceful request. Authenticate
            # the new session and repeat once, now with a registered group.
            # A refusal in an unchanged session never permits a second send.
            signal_worker_tree "${signal_name}"
        fi
    fi
}

signal_worker_consumers_kill() {
    local process_dir process_pid leader_start='' member_start=''
    local consumers_alive=false
    local -a fields=() process_stat=()

    for process_dir in /proc/[0-9]*; do
        process_pid=${process_dir##*/}
        [[ ${process_pid} != "${WORKER_PGID}" && ${process_pid} != "${WORKER_PID}" ]] || continue
        # shellcheck disable=SC2310 # Token and start identity authenticate each target.
        if process_has_worker_group_identity "${process_pid}" '' member_start \
            && process_has_worker_group_identity "${process_pid}" "${member_start}"; then
            escalate_owned_process "${process_pid}" "${member_start}" "${WORKER_PGID}" || true
        fi
    done
    # Presence is a separate veto, including members without a readable token.
    for process_dir in /proc/[0-9]*; do
        process_pid=${process_dir##*/}
        [[ ${process_pid} != "${WORKER_PGID}" && ${process_pid} != "${WORKER_PID}" ]] || continue
        if ! { mapfile -d '' -n 1 process_stat <"${process_dir}/stat"; } 2>/dev/null \
            || [[ ${process_stat[0]-} != *$'\n' ]]; then
            # shellcheck disable=SC2310 # Do not retire a leader while lookup is uncertain.
            if [[ -d ${process_dir} ]] || ! process_directory_is_absent "${process_dir}"; then
                consumers_alive=true
            fi
            continue
        fi
        if ! IFS=' ' read -r -a fields <<<"${process_stat[0]##*) }" \
            || ((${#fields[@]} < 20)) \
            || [[ ! ${fields[3]} =~ ^(0|[123456789][0123456789]*)$ ]]; then
            consumers_alive=true
        elif [[ ${fields[3]} == "${WORKER_PGID}" ]]; then
            # A terminal thread-group leader can still share open files
            # with a live sibling. Missing proof keeps the retirement veto.
            # shellcheck disable=SC2310 # Quiescence requires two complete task inventories.
            if [[ ${fields[0]} != Z && ${fields[0]} != X ]] \
                || [[ ! ${fields[19]} =~ ^[1-9][0-9]*$ ]] \
                || ! process_threads_are_quiescent "${process_pid}" "${fields[19]}"; then
                consumers_alive=true
            fi
        fi
    done
    [[ ${consumers_alive} == false ]] || return 0
    # shellcheck disable=SC2310 # The launch identity still gates leader delivery.
    if process_has_worker_group_identity "${WORKER_PGID}" '' member_start \
        && process_is_session_group_leader "${WORKER_PGID}" '' leader_start false \
        && [[ ${leader_start} == "${member_start}" ]]; then
        escalate_owned_process "${WORKER_PGID}" "${leader_start}" "${WORKER_PGID}" || true
    fi
    # shellcheck disable=SC2310 # Covers the older forked setsid wrapper too.
    if [[ -n ${WORKER_PID} ]] && worker_pid_is_current false; then
        if { mapfile -d '' -n 1 process_stat <"/proc/${WORKER_PID}/stat"; } 2>/dev/null \
            && [[ ${process_stat[0]-} == *$'\n' ]]; then
            IFS=' ' read -r -a fields <<<"${process_stat[0]##*) }" || return 0
            [[ ${fields[19]-} == "${WORKER_PID_START_TIME}" && ${fields[3]-} =~ ^[1-9][0-9]*$ ]] || return 0
            escalate_owned_process "${WORKER_PID}" "${WORKER_PID_START_TIME}" "${fields[3]}" || true
        fi
    fi
}

wait_for_worker_exit() {
    local attempts=$1
    local attempt
    local status=0
    local completed_pid=''
    local replaced=false
    local worker_alive=false
    local group_alive=false

    for ((attempt = 0; attempt < attempts; attempt++)); do
        worker_alive=false
        group_alive=false
        replaced=false

        # Group presence remains a cleanup veto after signaling authority is
        # lost. A readable token can restore authority, but its absence cannot
        # establish that descendants have stopped using private resources.
        if [[ -n ${WORKER_PGID} ]]; then
            # shellcheck disable=SC2310 # Observation is deliberately independent of authority.
            if worker_group_may_be_alive; then
                group_alive=true
            fi
        fi

        if [[ -n ${WORKER_PID} ]]; then
            # A missing start time or unreadable stat revokes signal authority,
            # but a live child can still block wait. Only probe liveness here.
            # shellcheck disable=SC2310 # Lack of group presence alone is insufficient.
            if process_is_running "${WORKER_PID}" "${WORKER_PID_START_TIME}"; then
                worker_alive=true
            elif (($? == 2)); then
                replaced=true
            fi
            # shellcheck disable=SC2310 # Check the possible session even after PID reuse.
            if [[ ${worker_alive} == false && -z ${WORKER_PGID} ]] \
                && WORKER_PGID=${WORKER_PID} WORKER_PGID_START_TIME='' worker_group_may_be_alive; then
                # The no-fork leader can exit before publishing its PGID.
                # Its possible session vetoes cleanup only for this probe.
                group_alive=true
            elif [[ ${worker_alive} == false && ${group_alive} == false ]]; then
                status=0
                wait -p completed_pid "${WORKER_PID}" 2>/dev/null || status=$?
                if [[ ${completed_pid:-} == "${WORKER_PID}" ]]; then
                    if [[ -z ${WAITED_WORKER_STATUS} ]]; then
                        WAITED_WORKER_STATUS=${status}
                    fi
                elif [[ -v completed_pid ]] || ((status != 127)); then
                    worker_alive=true
                elif [[ ${replaced} == false ]]; then
                    # A missing result is not an exit code. Keep the PID
                    # unless the original worker is independently gone.
                    # shellcheck disable=SC2310 # An uncertain lookup vetoes cleanup.
                    process_directory_is_absent "/proc/${WORKER_PID}" || worker_alive=true
                fi
                if [[ ${worker_alive} == false ]]; then
                    WORKER_PID=''
                    WORKER_PID_START_TIME=''
                fi
            fi
        fi

        if [[ ${worker_alive} == false && ${group_alive} == false ]]; then
            WORKER_PGID=''
            WORKER_PGID_START_TIME=''
            return 0
        fi
        sleep 0.1 || python3 -I -S -B -c "import time; time.sleep(0.1)" || :
    done

    return 1
}

stop_worker() {
    local attempt
    local startup_status=${1:-}
    local exit_checks=1
    # Missing identity can also give status 1. Probe liveness before waiting.
    # shellcheck disable=SC2310
    if ! worker_tree_alive; then
        # Only the early-exit verdict allows a fresh observation before
        # giving up on the child's status. Both attempts require quiescence.
        if [[ ${startup_status} == 1 ]]; then
            exit_checks=2
        fi
        # shellcheck disable=SC2310
        wait_for_worker_exit "${exit_checks}"
        return "$?"
    fi

    signal_worker_tree TERM
    # wait_for_worker_exit is a bounded predicate with explicit status handling.
    # shellcheck disable=SC2310
    if wait_for_worker_exit "${WORKER_TERM_ATTEMPTS}"; then
        return 0
    fi

    for ((attempt = 0; attempt < WORKER_KILL_ATTEMPTS; attempt++)); do
        signal_worker_tree KILL
        # shellcheck disable=SC2310 # Retry leader escalation only after consumers stop.
        if wait_for_worker_exit 1; then
            return 0
        fi
    done
    return 1
}

write_retained_log_identity() {
    (($# == 2)) || return 2
    local LC_ALL=C
    local output_file=$1
    local final_log_path=$2
    local final_log_name=${final_log_path##*/}

    [[ ${final_log_path} == /* &&
        ! ${final_log_path} =~ [[:cntrl:]] &&
        ${final_log_name} == download-*.log ]] || return 1
    [[ -f ${output_file} && ! -L ${output_file} ]] || return 1

    printf '\n%s\n%s\n%s\nLog file name: %s\nLog full path: %s\n%s\n' \
        "${LOG_IDENTITY_SEPARATOR}" \
        "${LOG_IDENTITY_TITLE}" \
        "${LOG_IDENTITY_SEPARATOR}" \
        "${final_log_name}" \
        "${final_log_path}" \
        "${LOG_IDENTITY_SEPARATOR}" 2>/dev/null >"${output_file}"
}

validate_private_state_directory() {
    (($# == 1)) || return 2
    local LC_ALL=C
    local output_variable=$1
    local canonical_metadata=''
    local canonical_state=''
    local state_device=''
    local state_inode=''
    local state_metadata=''
    local state_mode=''
    local state_owner=''

    [[ -d ${STATE_DIR} && ! -L ${STATE_DIR} &&
        -r ${STATE_DIR} && -w ${STATE_DIR} && -x ${STATE_DIR} ]] || return 1
    [[ ! ${STATE_DIR} =~ [[:cntrl:]] ]] || return 1
    state_metadata=$(stat -c '%d:%i:%u:%a' \
        -- "${STATE_DIR}" 2>/dev/null) || return 1
    IFS=: read -r state_device state_inode state_owner state_mode \
        <<<"${state_metadata}" || return 1
    [[ ${state_metadata} == "${state_device}:${state_inode}:${state_owner}:${state_mode}" &&
        ${state_device} =~ ^[0-9]+$ && ${state_inode} =~ ^[0-9]+$ ]] || return 1
    [[ ${state_owner} == "${EUID}" && ${state_mode} == 700 ]] || return 1
    canonical_state=$(realpath -e -- "${STATE_DIR}" 2>/dev/null) || return 1
    [[ ${canonical_state} == /* && ! ${canonical_state} =~ [[:cntrl:]] &&
        -d ${canonical_state} && ! -L ${canonical_state} ]] || return 1
    canonical_metadata=$(stat -c '%d:%i:%u:%a' \
        -- "${canonical_state}" 2>/dev/null) || return 1
    [[ ${canonical_metadata} == "${state_metadata}" ]] || return 1
    # shellcheck disable=SC2310 # An unsafe ancestor rejects retained-log access.
    private_directory_chain_is_safe "${canonical_state}" || return 1

    printf -v "${output_variable}" '%s' "${canonical_state}" || return 1
    return 0
}

retained_log_identity_matches() {
    (($# == 2)) || return 2
    local candidate_file=$1
    local final_log_path=$2
    local expected_identity=''
    local identities_match=false

    [[ -n ${TEMP_DIR} && -d ${TEMP_DIR} && ! -L ${TEMP_DIR} ]] || return 1
    expected_identity=$(mktemp \
        --tmpdir="${TEMP_DIR}" log-identity-expected.XXXXXX) || return 1
    # shellcheck disable=SC2310 # Failure is converted to a false predicate.
    if write_retained_log_identity \
        "${expected_identity}" "${final_log_path}" \
        && python3 -I -S - "${expected_identity}" "${candidate_file}" "${LOG_MAX_BYTES}" <<'PY_LOG_IDENTITY_COMPARE'
import os
import stat
import sys

limit = int(sys.argv[3])
try:
    with open(sys.argv[1], "rb") as expected_file:
        expected = expected_file.read(limit)
    if not 0 < len(expected) < limit:
        raise SystemExit(1)
    # Compare exactly the expected suffix on one regular file descriptor.
    fd = os.open(sys.argv[2], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as candidate:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode) or not len(expected) <= metadata.st_size <= limit:
            raise SystemExit(1)
        candidate.seek(-len(expected), os.SEEK_END)
        actual = candidate.read(len(expected) + 1)
except OSError:
    raise SystemExit(1) from None
raise SystemExit(0 if expected == actual else 1)
PY_LOG_IDENTITY_COMPARE
    then
        identities_match=true
    fi
    rm -f -- "${expected_identity}" || true
    [[ ${identities_match} == true ]]
}

validate_retained_log_candidate() {
    (($# == 2)) || return 2
    local output_variable=$1
    local candidate_file=$2
    local log_metadata=''
    local log_size=''
    local resolved_log=''
    local resolved_log_name=''
    local resolved_log_parent=''
    local resolved_state=''

    # shellcheck disable=SC2310 # Failure is the candidate rejection path.
    validate_private_state_directory resolved_state || return 1
    [[ -s ${candidate_file} && -f ${candidate_file} &&
        ! -L ${candidate_file} && -r ${candidate_file} ]] || return 1
    # Read these fields from the same observation on each validation.
    log_metadata=$(LC_ALL=C stat -c '%u:%a:%s' -- "${candidate_file}" 2>/dev/null) || return 1
    log_size=${log_metadata##*:}
    [[ ${log_metadata} == "${EUID}:600:${log_size}" ]] || return 1
    [[ ${log_size} =~ ^[0-9]{1,10}$ ]] || return 1
    ((10#${log_size} <= LOG_MAX_BYTES)) || return 1

    resolved_log=$(realpath -e -- "${candidate_file}" 2>/dev/null) || return 1
    resolved_log_parent=${resolved_log%/*}
    resolved_log_name=${resolved_log##*/}
    [[ ${resolved_log_parent} == "${resolved_state}" &&
        ${resolved_log_name} == download-*.log ]] || return 1
    # shellcheck disable=SC2310 # Failure is the candidate rejection path.
    retained_log_identity_matches "${resolved_log}" "${resolved_log}" \
        || return 1

    printf -v "${output_variable}" '%s' "${resolved_log}" || return 1
    return 0
}

validate_temporary_diagnostic_candidate() {
    (($# == 3)) || return 2
    local output_variable=$1
    local diagnostic_dir=$2
    local candidate_file=$3
    local candidate_size=''
    local resolved_candidate=''
    local resolved_directory=''

    [[ ${diagnostic_dir} == "${ZENITY_DIAGNOSTIC_DIR}" &&
        ${candidate_file} == "${diagnostic_dir}/diagnostic.txt" &&
        -n ${ZENITY_DIAGNOSTIC_FILE_IDENTITY} ]] || return 1
    # shellcheck disable=SC2310 # A failed check withholds the viewer.
    zenity_diagnostic_matches_registration || return 1
    resolved_directory=$(realpath -e -- "${diagnostic_dir}" 2>/dev/null) \
        || return 1

    [[ -s ${candidate_file} && -f ${candidate_file} &&
        ! -L ${candidate_file} && -r ${candidate_file} ]] || return 1
    candidate_size=$(LC_ALL=C stat -c '%s' -- "${candidate_file}" 2>/dev/null) \
        || return 1
    [[ ${candidate_size} =~ ^[0-9]{1,8}$ ]] || return 1
    ((10#${candidate_size} <= ZENITY_CAPTURE_MAX_BYTES)) || return 1
    resolved_candidate=$(realpath -e -- "${candidate_file}" 2>/dev/null) \
        || return 1
    [[ ${resolved_candidate%/*} == "${resolved_directory}" ]] || return 1

    printf -v "${output_variable}" '%s' "${resolved_candidate}" || return 1
    return 0
}

resolve_viewable_diagnostic() {
    (($# == 4)) || return 2
    local output_variable=$1
    local diagnostic_kind=$2
    local diagnostic_dir=$3
    local candidate_file=$4

    case ${diagnostic_kind} in
        retained)
            validate_retained_log_candidate \
                "${output_variable}" "${candidate_file}"
            ;;
        temporary)
            validate_temporary_diagnostic_candidate \
                "${output_variable}" "${diagnostic_dir}" "${candidate_file}"
            ;;
        *) return 2 ;;
    esac
}

view_diagnostic_file() {
    (($# == 4)) || return 2
    local diagnostic_kind=$1
    local diagnostic_dir=$2
    local candidate_file=$3
    local viewer_title=$4
    local ignored_output=''
    local viewable_file=''

    # Revalidate immediately before every viewer invocation. A private live log
    # is never an acceptable fallback when sanitization or retention failed.
    # shellcheck disable=SC2310 # Failure selects the safe user-facing fallback.
    if ! resolve_viewable_diagnostic \
        viewable_file "${diagnostic_kind}" \
        "${diagnostic_dir}" "${candidate_file}" \
        || [[ -z ${viewable_file} ]]; then
        show_error 'The diagnostic is no longer available.'
        return 0
    fi

    run_zenity_capture ignored_output --text-info \
        --title="${viewer_title}" \
        --filename="${viewable_file}" \
        --ok-label='Close' \
        --width=950 \
        --height=650
    case ${ZENITY_STATUS} in
        0 | 1) ;;
        5) show_error 'The diagnostic viewer timed out.' ;;
        *) show_error 'The diagnostic viewer could not be opened.' ;;
    esac
    return 0
}

show_diagnostic_dialog() {
    (($# == 5)) || return 2
    local title=$1
    local message=$2
    local diagnostic_kind=$3
    local diagnostic_dir=$4
    local candidate_file=$5
    local ignored_output=''
    local notice='Select View log to inspect the private interface diagnostic.'
    local viewable_file=''

    if [[ ${diagnostic_kind} == retained ]]; then
        notice='Select View log to inspect the sanitized diagnostic.'
    fi
    # shellcheck disable=SC2310 # Failure must never expose an unsafe file.
    if ! resolve_viewable_diagnostic \
        viewable_file "${diagnostic_kind}" \
        "${diagnostic_dir}" "${candidate_file}" \
        || [[ -z ${viewable_file} ]]; then
        show_error "${message}"$'\n\n''A safe diagnostic could not be prepared.'
        return 0
    fi

    run_zenity_capture ignored_output --question \
        --title="${title}" \
        --text="${message}

${notice}" \
        --no-markup \
        --ok-label='View log' \
        --cancel-label='Close' \
        --width=560
    case ${ZENITY_STATUS} in
        0)
            # Recheck the registered spelling before resolving it for Zenity.
            if [[ ${diagnostic_kind} == temporary ]]; then
                viewable_file=${candidate_file}
            fi
            view_diagnostic_file \
                "${diagnostic_kind}" "${diagnostic_dir}" \
                "${viewable_file}" \
                "Diagnostic - ${APP_NAME}"
            ;;
        1) ;;
        *)
            gui_stderr "Error: ${message}" \
                'Warning: the diagnostic dialog could not be displayed.'
            ;;
    esac
    return 0
}

# A failed write or SIGPIPE must not interrupt shutdown, log retention or
# private session cleanup. Only the warning writer runs in a subshell.
gui_cleanup_warning() {
    (printf 'Warning: %s\n' "$@" >&2) || :
}

# A pathname alone is never authority to move, advertise or remove a log.
# The caller holds the original regular file open throughout this decision.
# Cleanup checks ownership even when the expected byte count was not met.
retained_log_matches_pin() {
    (($# == 3 || $# == 4)) || return 2
    local candidate_file=$1
    local pinned_log=$2
    local state_identity=$3
    local expected_bytes=${4-}
    local parent=${candidate_file%/*}
    local metadata=''

    [[ -d ${parent} && ! -L ${parent} ]] || return 1
    metadata=$(stat -c '%d:%i:%u:%a' -- "${parent}" 2>/dev/null) || return 1
    [[ ${metadata} == "${state_identity}:${EUID}:700" ]] || return 1
    metadata=$(stat -Lc '%u:%a:%h:%s' -- "${pinned_log}" 2>/dev/null) || return 1
    [[ ${metadata%:*} == "${EUID}:600:1" &&
        ($# == 3 || ${metadata##*:} == "${expected_bytes}") &&
        -f ${candidate_file} && ! -L ${candidate_file} &&
        ${candidate_file} -ef ${pinned_log} ]]
}

# Only for failed copies and filters before any staging file exists.
# A pending signal sends us straight to EXIT. Cleanup may retry once
# after confirming shutdown. Never infer a signal from a command status.
discard_failed_log_snapshot() {
    local warning=$1
    shift
    rm -f -- "$@" || true
    gui_cleanup_warning "${warning}"
    if [[ ${CLEANUP_DONE} == false && -n ${DEFERRED_SIGNAL_STATUS} ]]; then
        LOG_RETENTION_ATTEMPTED=false
    fi
}

retain_sanitized_log_impl() {
    local identity_snapshot=''
    local log_snapshot=''
    local pinned_fd=''
    local pinned_log=''
    local pinned_metadata=''
    local retained_file=''
    local retained_file_identity=''
    local final_payload_snapshot=''
    local sanitized_snapshot=''
    local sanitization_input=''
    local snapshot_size=''
    local state_identity=''
    local state_identity_after=''
    local truncated_snapshot=''
    local resolved_state=''
    local -a retention_files=()

    [[ ${LOG_RETAINED} == false &&
        ${LOG_RETENTION_ATTEMPTED} == false ]] || return 0
    [[ -n ${LOG_FILE} && -s ${LOG_FILE} && -f ${LOG_FILE} &&
        ! -L ${LOG_FILE} ]] || return 0
    LOG_RETENTION_ATTEMPTED=true
    # shellcheck disable=SC2310 # Failure keeps the private live log unexposed.
    validate_private_state_directory resolved_state || return 0
    state_identity=$(stat -c '%d:%i' -- "${resolved_state}" 2>/dev/null) \
        || return 0

    log_snapshot=$(mktemp --tmpdir="${TEMP_DIR}" log-snapshot.XXXXXX) || {
        gui_cleanup_warning 'unable to create a private diagnostic snapshot.'
        return 0
    }
    retention_files+=("${log_snapshot}")
    truncated_snapshot=$(mktemp --tmpdir="${TEMP_DIR}" log-truncated.XXXXXX) || {
        rm -f -- "${retention_files[@]}" || true
        gui_cleanup_warning 'unable to create a private diagnostic snapshot.'
        return 0
    }
    retention_files+=("${truncated_snapshot}")
    sanitized_snapshot=$(mktemp --tmpdir="${TEMP_DIR}" log-sanitized.XXXXXX) || {
        rm -f -- "${retention_files[@]}" || true
        gui_cleanup_warning 'unable to create a private sanitized snapshot.'
        return 0
    }
    retention_files+=("${sanitized_snapshot}")
    identity_snapshot=$(mktemp --tmpdir="${TEMP_DIR}" log-identity.XXXXXX) || {
        rm -f -- "${retention_files[@]}" || true
        gui_cleanup_warning 'unable to create private log identity metadata.'
        return 0
    }
    retention_files+=("${identity_snapshot}")
    if ! tail -c "$((LOG_MAX_BYTES + 1))" -- "${LOG_FILE}" \
        >"${log_snapshot}" 2>/dev/null; then
        discard_failed_log_snapshot 'unable to snapshot the diagnostic log.' \
            "${retention_files[@]}"
        return 0
    fi
    if ! snapshot_size=$(stat -c '%s' -- "${log_snapshot}" 2>/dev/null) \
        || [[ ! ${snapshot_size} =~ ^[0-9]+$ ]]; then
        rm -f -- "${retention_files[@]}" || true
        gui_cleanup_warning 'unable to inspect the diagnostic snapshot.'
        return 0
    fi

    sanitization_input=${log_snapshot}
    if ((snapshot_size > LOG_MAX_BYTES)); then
        # The retained window may begin inside a secret-bearing URL. Discard
        # its first potentially partial line before redaction so no orphaned
        # URL suffix can evade a matcher that starts at the URL scheme.
        if ! tail -c "${LOG_MAX_BYTES}" -- "${log_snapshot}" \
            | sed '1d' >"${truncated_snapshot}"; then
            discard_failed_log_snapshot 'unable to bound the diagnostic snapshot.' \
                "${retention_files[@]}"
            return 0
        fi
        sanitization_input=${truncated_snapshot}
    fi

    if ! LC_ALL=C sed -E \
        -e 's#https?://[^[:space:]]+#[REDACTED_URL]#gI' \
        -e "s/${DIAGNOSTIC_SOURCE_PATTERN}/[REDACTED_SOURCE]/gI" \
        -- "${sanitization_input}" >"${sanitized_snapshot}"; then
        discard_failed_log_snapshot 'unable to sanitize the diagnostic log.' \
            "${retention_files[@]}"
        return 0
    fi
    if [[ ! -s ${sanitized_snapshot} ]] \
        || ! LC_ALL=C grep -q '[^[:space:]]' -- "${sanitized_snapshot}"; then
        rm -f -- "${retention_files[@]}" || true
        gui_cleanup_warning 'the sanitized diagnostic payload has no useful content.'
        return 0
    fi

    # Revalidate the state directory immediately before creating the staging
    # object that will later be published atomically.
    # shellcheck disable=SC2310 # Failure preserves ambiguous external state.
    if ! validate_private_state_directory resolved_state \
        || ! state_identity_after=$(stat -c '%d:%i' \
            -- "${resolved_state}" 2>/dev/null) \
        || [[ ${state_identity_after} != "${state_identity}" ]]; then
        rm -f -- "${retention_files[@]}" || true
        gui_cleanup_warning 'the diagnostic state directory changed during retention.'
        return 0
    fi

    retained_file=$(mktemp \
        --tmpdir="${resolved_state}" \
        ".download-${LOG_TIMESTAMP:-unknown}-XXXXXXXX.log.part") || {
        rm -f -- "${retention_files[@]}" || true
        gui_cleanup_warning 'unable to create a sanitized diagnostic staging file.'
        return 0
    }
    if [[ ! -f ${retained_file} || -L ${retained_file} ]] \
        || ! retained_file_identity=$(stat -c '%d:%i' -- "${retained_file}" 2>/dev/null) \
        || [[ -z ${retained_file_identity} ]] \
        || ! { exec {pinned_fd}<"${retained_file}"; } 2>/dev/null; then
        rm -f -- "${retention_files[@]}" || true
        gui_cleanup_warning 'unable to identify the diagnostic staging file.'
        return 0
    fi
    pinned_log="/proc/${BASHPID}/fd/${pinned_fd}"
    # shellcheck disable=SC2310 # No cleanup authority over an unverified file.
    if [[ ! -f ${pinned_log} ]] \
        || ! pinned_metadata=$(stat -Lc '%d:%i' -- "${pinned_log}" 2>/dev/null) \
        || [[ ${pinned_metadata} != "${retained_file_identity}" ]] \
        || ! retained_log_matches_pin \
            "${retained_file}" "${pinned_log}" "${state_identity}" 0; then
        gui_cleanup_warning 'the diagnostic staging file is not private.'
    else
        final_payload_snapshot=$(mktemp \
            --tmpdir="${TEMP_DIR}" log-final-payload.XXXXXX) || final_payload_snapshot=''
        if [[ -z ${final_payload_snapshot} ]]; then
            gui_cleanup_warning 'unable to create the final diagnostic payload.'
        else
            retention_files+=("${final_payload_snapshot}")
            # shellcheck disable=SC2310 # Publication reports its own failure.
            publish_retained_log "${retained_file}" "${pinned_log}" "${state_identity}" \
                "${sanitized_snapshot}" "${identity_snapshot}" "${final_payload_snapshot}" || true
        fi
        # shellcheck disable=SC2310 # Never unlink a replacement.
        if [[ ${LOG_RETAINED} == false ]] \
            && retained_log_matches_pin \
                "${retained_file}" "${pinned_log}" "${state_identity}"; then
            rm -f -- "${retained_file}" || true
        fi
    fi
    exec {pinned_fd}<&- || gui_cleanup_warning 'unable to close the diagnostic staging descriptor.'
    rm -f -- "${retention_files[@]}" || true
    return 0
}

# The caller owns the pin, private snapshots and any unpublished staging name.
publish_retained_log() {
    (($# == 6)) || return 2
    local retained_file=$1
    local pinned_log=$2
    local state_identity=$3
    local sanitized_snapshot=$4
    local identity_snapshot=$5
    local final_payload_snapshot=$6
    local resolved_state=${retained_file%/*}
    local validated_state=''
    local final_log_name=''
    local final_log_path=''
    local identity_size=''
    local mv_status=0
    local payload_limit=0
    local payload_size=''
    local published_log=''
    local retained_fd=''
    local retained_file_size=''

    final_log_name=${retained_file##*/}
    final_log_name=${final_log_name#.}
    final_log_name=${final_log_name%.part}
    final_log_path="${resolved_state}/${final_log_name}"
    if [[ ${final_log_name} != download-*.log ||
        -e ${final_log_path} || -L ${final_log_path} ]]; then
        gui_cleanup_warning 'unable to reserve a unique final diagnostic name.'
        return 1
    fi

    # shellcheck disable=SC2310 # Failure selects the fail-closed cleanup path.
    if ! write_retained_log_identity \
        "${identity_snapshot}" "${final_log_path}"; then
        gui_cleanup_warning 'unable to write final diagnostic log identity.'
        return 1
    fi
    if ! identity_size=$(stat -c '%s' -- "${identity_snapshot}" 2>/dev/null) \
        || [[ ! ${identity_size} =~ ^[1-9][0-9]{0,9}$ ]] \
        || ((identity_size >= LOG_MAX_BYTES)); then
        gui_cleanup_warning 'invalid final diagnostic log identity size.'
        return 1
    fi
    payload_limit=$((LOG_MAX_BYTES - identity_size))
    if ! tail -c "${payload_limit}" -- "${sanitized_snapshot}" \
        >"${final_payload_snapshot}" \
        || ! payload_size=$(stat -c '%s' -- "${final_payload_snapshot}" 2>/dev/null) \
        || [[ ! ${payload_size} =~ ^[0-9]{1,10}$ ]] \
        || ((10#${payload_size} == 0 || 10#${payload_size} > payload_limit)) \
        || ! LC_ALL=C grep -q '[^[:space:]]' \
            -- "${final_payload_snapshot}"; then
        gui_cleanup_warning 'the bounded diagnostic payload has no useful content.'
        return 1
    fi
    # Reopen the pinned inode. A replacement must never be truncated.
    # shellcheck disable=SC2310 # Refuse to write after a name change.
    if ! retained_log_matches_pin \
        "${retained_file}" "${pinned_log}" "${state_identity}" 0 \
        || ! { exec {retained_fd}>"${pinned_log}"; } 2>/dev/null; then
        gui_cleanup_warning 'unable to open the diagnostic staging file.'
        return 1
    fi
    if ! tail -c "${payload_limit}" -- "${final_payload_snapshot}" \
        >&"${retained_fd}" \
        || ! tail -c "${identity_size}" -- "${identity_snapshot}" \
            >&"${retained_fd}"; then
        exec {retained_fd}>&- || true
        gui_cleanup_warning 'unable to assemble the sanitized diagnostic log.'
        return 1
    fi
    if ! exec {retained_fd}>&-; then
        gui_cleanup_warning 'unable to close the diagnostic staging file.'
        return 1
    fi

    retained_file_size=$((10#${payload_size} + identity_size))
    # shellcheck disable=SC2310 # Failure rejects the staging candidate.
    if ! retained_log_matches_pin \
        "${retained_file}" "${pinned_log}" "${state_identity}" "${retained_file_size}" \
        || ! retained_log_identity_matches \
            "${retained_file}" "${final_log_path}"; then
        gui_cleanup_warning 'the assembled diagnostic log failed validation.'
        return 1
    fi

    # Footer comparison can outlive a binding. Recheck both the directory
    # and the staged inode before the no-clobber rename.
    # shellcheck disable=SC2310 # Preserve ambiguous external state.
    if ! validate_private_state_directory validated_state \
        || [[ ${validated_state} != "${resolved_state}" ]] \
        || ! retained_log_matches_pin \
            "${retained_file}" "${pinned_log}" "${state_identity}" "${retained_file_size}"; then
        gui_cleanup_warning 'the state directory or log changed before publication.'
        return 1
    fi

    mv -Tn -- "${retained_file}" "${final_log_path}" || mv_status=$?
    # A rename may have completed even when mv reported interruption.
    # shellcheck disable=SC2310 # Require positive evidence at the destination.
    if [[ -e ${retained_file} || -L ${retained_file} ]] \
        || ! retained_log_matches_pin \
            "${final_log_path}" "${pinned_log}" "${state_identity}"; then
        gui_cleanup_warning 'unable to publish the sanitized diagnostic log atomically.'
        if ((mv_status != 0)); then
            gui_cleanup_warning "log publication command exited with status ${mv_status}."
        fi
        return 1
    fi

    # shellcheck disable=SC2310 # Reacquire deletion authority after validation.
    if ! validate_retained_log_candidate published_log "${final_log_path}" \
        || [[ ${published_log} != "${final_log_path}" ]] \
        || ! retained_log_matches_pin \
            "${published_log}" "${pinned_log}" "${state_identity}" "${retained_file_size}"; then
        # shellcheck disable=SC2310 # A replacement belongs to someone else.
        if retained_log_matches_pin \
            "${final_log_path}" "${pinned_log}" "${state_identity}"; then
            rm -f -- "${final_log_path}" || true
        fi
        gui_cleanup_warning 'the published diagnostic log failed final validation.'
        return 1
    fi

    # This is a point-in-time snapshot, not ownership transfer of the live log.
    # A producer may still hold it open; only confirmed session cleanup (or
    # the confirmed-success path) may unlink that live pathname.
    RETAINED_LOG_FILE=${published_log}
    LOG_RETAINED=true
    return 0
}

retain_sanitized_log() {
    if [[ ${CLEANUP_DONE} == true ]]; then
        retain_sanitized_log_impl
        return 0
    fi
    begin_signal_registration
    retain_sanitized_log_impl
    finish_signal_registration
}

validated_retained_log_path() {
    (($# == 1)) || return 2
    local output_variable=$1

    [[ ${LOG_RETAINED} == true && -n ${RETAINED_LOG_FILE} ]] || return 1
    validate_retained_log_candidate "${output_variable}" "${RETAINED_LOG_FILE}"
}

view_retained_log() {
    view_diagnostic_file \
        retained '' "${RETAINED_LOG_FILE}" \
        "Sanitized diagnostic log - ${APP_NAME}"
    return 0
}

show_error_with_log() {
    (($# == 2)) || return 2
    local title=$1
    local message=$2
    local retained_log=''

    retain_sanitized_log
    # shellcheck disable=SC2310 # Failure must never expose the private live log.
    if ! validated_retained_log_path retained_log \
        || [[ -z ${retained_log} ]]; then
        show_error "${message}"$'\n\n''A safe diagnostic log could not be prepared.'
        return 0
    fi

    show_diagnostic_dialog \
        "${title}" "${message}" retained '' "${retained_log}"
    return 0
}

append_session_diagnostic() {
    (($# == 2)) || return 2
    local source_file=$1
    local label=$2
    local append_failed=false
    local diagnostic_snapshot=''
    local snapshot_size=''

    [[ -n ${LOG_FILE} && -f ${LOG_FILE} && ! -L ${LOG_FILE} ]] || return 0
    [[ -f ${source_file} && ! -L ${source_file} && -s ${source_file} ]] \
        || return 0

    diagnostic_snapshot=$(mktemp \
        --tmpdir="${TEMP_DIR}" session-diagnostic.XXXXXXXX) || return 0
    # A producer may still append after an unconfirmed stop. Only the copy
    # can tell us whether the tail could start inside a line.
    if ! tail -c "$((ZENITY_CAPTURE_MAX_BYTES + 1))" \
        -- "${source_file}" >"${diagnostic_snapshot}"; then
        rm -f -- "${diagnostic_snapshot}" || true
        gui_cleanup_warning 'unable to copy a private session diagnostic.'
        return 0
    fi
    if ! snapshot_size=$(stat -c '%s' -- "${diagnostic_snapshot}" 2>/dev/null) \
        || [[ ! ${snapshot_size} =~ ^[0-9]{1,16}$ ]] \
        || ((10#${snapshot_size} > ZENITY_CAPTURE_MAX_BYTES + 1)) \
        || { ((10#${snapshot_size} > ZENITY_CAPTURE_MAX_BYTES)) \
            && ! LC_ALL=C sed -i '1d' -- "${diagnostic_snapshot}"; }; then
        rm -f -- "${diagnostic_snapshot}" || true
        gui_cleanup_warning 'unable to bound a private session diagnostic.'
        return 0
    fi

    # Keep open failures local even when the caller's stderr has no reader.
    if ! {
        printf '\n%s\n' "${label}" >>"${LOG_FILE}" \
            && tail -c "${ZENITY_CAPTURE_MAX_BYTES}" -- "${diagnostic_snapshot}" >>"${LOG_FILE}" \
            && printf '\n' >>"${LOG_FILE}"
    } 2>/dev/null; then
        append_failed=true
    fi
    rm -f -- "${diagnostic_snapshot}" || true
    if [[ ${append_failed} == true ]]; then
        gui_cleanup_warning 'unable to append a private session diagnostic.'
    fi
    return 0
}

remove_temporary_zenity_diagnostic() {
    local diagnostic_dir=${ZENITY_DIAGNOSTIC_DIR}
    local registered=false
    local removed=false

    [[ -n ${diagnostic_dir} ]] || return 0
    if [[ ${CLEANUP_DONE} != true ]]; then
        begin_signal_registration
        registered=true
    fi
    # shellcheck disable=SC2310 # Only the registered file and then an empty directory may be removed.
    if ! zenity_diagnostic_matches_registration; then
        gui_cleanup_warning 'unable to confirm the private Zenity diagnostic identity.'
    elif [[ -n ${ZENITY_DIAGNOSTIC_FILE_IDENTITY} ]] \
        && ! rm -f -- "${diagnostic_dir}/diagnostic.txt" 2>/dev/null; then
        gui_cleanup_warning 'unable to remove the private Zenity diagnostic file.'
    else
        ZENITY_DIAGNOSTIC_FILE_IDENTITY=''
        # shellcheck disable=SC2310 # Recheck the directory on each retry after unlink.
        if zenity_diagnostic_matches_registration && rmdir -- "${diagnostic_dir}" 2>/dev/null; then
            ZENITY_DIAGNOSTIC_DIR=''
            ZENITY_DIAGNOSTIC_DIR_IDENTITY=''
            removed=true
        else
            gui_cleanup_warning 'unable to remove the private Zenity diagnostic directory.'
        fi
    fi
    if [[ ${registered} == true ]]; then
        finish_signal_registration
    fi
    [[ ${removed} == true ]]
}

cleanup() {
    local status=$?

    # Ignore termination before disarming EXIT, while we still own children.
    trap '' HUP INT TERM
    trap - EXIT
    local shutdown_confirmed=true

    if [[ ${CLEANUP_DONE} == true ]]; then
        exit "${status}"
    fi
    CLEANUP_DONE=true

    # Close every registered dialog and progress producer first so no GUI child
    # can delay worker cancellation or keep a private capture file open.
    signal_gui_children TERM

    # An interrupted launch may still hold the writer. Let the reader
    # see EOF even if signal delivery is unavailable during shutdown.
    if [[ -n ${PROGRESS_CHANNEL_FD} ]]; then
        if { exec {PROGRESS_CHANNEL_FD}>&-; } 2>/dev/null; then
            PROGRESS_CHANNEL_FD=''
        else
            gui_cleanup_warning 'unable to close the progress channel.'
        fi
    fi

    if [[ -n ${WORKER_PID} || -n ${WORKER_PGID} ]]; then
        # stop_worker reaps the session leader and retains control of a
        # surviving process group until every descendant has exited.
        # shellcheck disable=SC2310
        if ! stop_worker; then
            shutdown_confirmed=false
            gui_cleanup_warning 'worker shutdown could not be confirmed.'
        fi
    fi

    if [[ -n ${ZENITY_PID} || -n ${PROGRESS_MONITOR_PID} ]]; then
        # shellcheck disable=SC2310 # Unconfirmed children retain private state.
        if ! stop_gui_children; then
            shutdown_confirmed=false
            gui_cleanup_warning 'GUI child shutdown could not be confirmed.'
        fi
    fi

    if [[ ${shutdown_confirmed} != true ]]; then
        # A network syscall can outlive bounded signal escalation. Preserve
        # files still reachable by the engine, monitor or dialog until their
        # shutdown is known; a failed wait never grants unlink authority.
        gui_cleanup_warning 'preserving active private GUI temporary files because shutdown remains unconfirmed.'
        exit "${status}"
    fi

    retain_sanitized_log

    # shellcheck disable=SC2310 # EXIT cleanup remains best-effort after an internally reported removal failure.
    remove_temporary_zenity_diagnostic || true

    # shellcheck disable=SC2310 # The incoming exit status takes precedence.
    remove_zenity_capture || true

    if [[ -n ${TEMP_DIR} && -d ${TEMP_DIR} ]]; then
        rm -rf -- "${TEMP_DIR}" || true
    fi

    exit "${status}"
}

load_settings() {
    local LC_ALL=C
    local config_size=''
    local contents=''
    local key=''
    local line=''
    local read_status=0
    local value=''
    local -a lines=()

    LAST_OUTPUT_DIR=''
    LAST_PROFILE='video'

    if [[ -L ${CONFIG_DIR} || -L ${CONFIG_FILE} ||
        ! -f ${CONFIG_FILE} || ! -r ${CONFIG_FILE} ]]; then
        return 0
    fi
    if ! config_size=$(LC_ALL=C stat -c '%s' -- "${CONFIG_FILE}" 2>/dev/null) \
        || [[ ! ${config_size} =~ ^[0-9]{1,5}$ ]] \
        || ((10#${config_size} > CONFIG_MAX_BYTES)); then
        return 0
    fi

    # Require EOF at the measured byte count. A NUL or a growing file must
    # not turn a partial preference into a valid folder or profile.
    {
        IFS= read -r -d '' -n "$((CONFIG_MAX_BYTES + 1))" contents \
            || read_status=$?
    } 2>/dev/null <"${CONFIG_FILE}" || return 0
    [[ ${read_status} == 1 && ${#contents} == "${config_size}" ]] || return 0
    # The here-string supplies one final LF. Preserve any other empty lines.
    mapfile -t -n "$((CONFIG_MAX_LINES + 1))" lines <<<"${contents%$'\n'}" || return 0
    ((${#lines[@]} <= CONFIG_MAX_LINES)) || return 0

    for line in "${lines[@]}"; do
        [[ ${line} == *=* ]] || continue
        line=${line%$'\r'}
        key=${line%%=*}
        value=${line#*=}
        # Literal test comparisons are independent of inherited nocasematch.
        if test "${key}" = output_dir; then
            LAST_OUTPUT_DIR=${value}
        elif test "${key}" = profile; then
            if test "${value}" = audio || test "${value}" = audio-mp3 \
                || test "${value}" = audio-m4a || test "${value}" = audio-opus; then
                # Migrate the audio profiles written by versions 2.0.x.
                LAST_PROFILE='audio'
            elif test "${value}" = youtube-hls; then
                LAST_PROFILE='youtube-hls'
            else
                LAST_PROFILE='video'
            fi
        fi
    done
    return 0
}

save_settings() {
    local output_dir=$1
    local profile=$2
    local canonical_config=''
    local config_mode=''
    local config_owner=''
    local temporary_file

    if [[ -L ${CONFIG_DIR} ]]; then
        return 1
    fi
    mkdir -p -- "${CONFIG_DIR}" || return 1
    [[ ! -L ${CONFIG_DIR} ]] || return 1
    # On a directory, GNU chmod 700 alone can preserve inherited setgid.
    chmod -- 00700 "${CONFIG_DIR}" 2>/dev/null || return 1
    canonical_config=$(realpath -e -- "${CONFIG_DIR}" 2>/dev/null) \
        || return 1
    [[ ${canonical_config} == "${CONFIG_DIR}" ]] || return 1
    config_owner=$(stat -c '%u' -- "${canonical_config}" 2>/dev/null) \
        || return 1
    config_mode=$(stat -c '%a' -- "${canonical_config}" 2>/dev/null) \
        || return 1
    [[ ${config_owner} == "${EUID}" && ${config_mode} == 700 ]] || return 1
    # shellcheck disable=SC2310 # Unsafe ancestors prohibit settings writes.
    private_directory_chain_is_safe "${canonical_config}" || return 1

    temporary_file=$(mktemp --tmpdir="${CONFIG_DIR}" gui.conf.XXXXXX) || return 1
    # Redirect diagnostics before opening the file. The caller reports
    # failure after signal registration, even with no reader on stderr.
    {
        printf 'output_dir=%s\n' "${output_dir}" \
            && printf 'profile=%s\n' "${profile}"
    } 2>/dev/null >"${temporary_file}" || {
        rm -f -- "${temporary_file}" || true
        return 1
    }
    if ! chmod -- 600 "${temporary_file}"; then
        rm -f -- "${temporary_file}" || true
        return 1
    fi
    if ! mv -Tf -- "${temporary_file}" "${CONFIG_FILE}"; then
        rm -f -- "${temporary_file}" || true
        return 1
    fi
}

prune_old_logs() {
    # Keep the purge in the shell that handles cancellation. Limit changes
    # to the matching rules to this call, including an inherited ignore list.
    local -
    local option=''
    local -a restore=()

    for option in failglob nocaseglob nocasematch dotglob; do
        if shopt -q "${option}"; then
            restore+=("${option}")
        fi
    done
    set +f
    shopt -u failglob nocaseglob nocasematch
    prune_old_logs_impl
    # Restoring a nonempty GLOBIGNORE implicitly enables dotglob.
    shopt -u dotglob
    if ((${#restore[@]})); then
        shopt -s "${restore[@]}"
    fi
}

prune_old_logs_impl() {
    local GLOBIGNORE=''
    # Match mktemp suffixes and parse clock and stat fields in the C locale.
    local -x LC_ALL=C
    local current_time=''
    local cutoff=0
    local file_device=''
    local file_inode=''
    local file_metadata=''
    local file_metadata_after=''
    local file_mode=''
    local file_name=''
    local file_owner=''
    local log_file=''
    local modified_time=''
    local resolved_state=''
    local state_identity=''
    local state_identity_after=''

    # shellcheck disable=SC2310 # Failure preserves all existing state.
    if ! validate_private_state_directory resolved_state; then
        gui_cleanup_warning 'refusing to prune an untrusted state directory.'
        return 0
    fi
    state_identity=$(stat -c '%d:%i' -- "${resolved_state}" 2>/dev/null) || {
        gui_cleanup_warning 'unable to identify the state directory for log cleanup.'
        return 0
    }

    if ! current_time=$(date +%s); then
        gui_cleanup_warning 'unable to determine the current time for log cleanup.'
        return 0
    fi
    if [[ ! ${current_time} =~ ^[0-9]{1,16}$ ]]; then
        gui_cleanup_warning 'invalid current time returned during log cleanup.'
        return 0
    fi

    cutoff=$((10#${current_time} - LOG_RETENTION_DAYS * 24 * 60 * 60))

    for log_file in \
        "${resolved_state}"/download-*.log \
        "${resolved_state}"/.download-*.log.part; do
        [[ -f ${log_file} && ! -L ${log_file} ]] || continue
        file_name=${log_file##*/}
        case ${file_name} in
            download-*.log)
                # Compatibility: releases before atomic publication used a
                # broader final basename. Ownership and identity checks below
                # retain the previous 15-day cleanup without trusting links.
                ;;
            .download-*.log.part)
                [[ ${file_name} =~ ^\.download-[0-9]{8}-[0-9]{6}-[[:alnum:]]{8}\.log\.part$ ]] \
                    || continue
                ;;
            *) continue ;;
        esac

        file_metadata=$(stat -c '%d:%i:%u:%a:%Y' -- "${log_file}" 2>/dev/null) \
            || file_metadata=''
        if ! IFS=: read -r file_device file_inode file_owner file_mode modified_time <<<"${file_metadata}" \
            || [[ ${file_metadata} != "${file_device}:${file_inode}:${file_owner}:${file_mode}:${modified_time}" ||
                ! ${file_device} =~ ^[0-9]+$ || ! ${file_inode} =~ ^[0-9]+$ ||
                ${file_owner} != "${EUID}" || ${file_mode} != 600 ]]; then
            # Legacy basenames can contain private text and line breaks.
            gui_cleanup_warning 'preserving an ambiguous retained log.'
            continue
        fi
        if [[ ! ${modified_time} =~ ^[0-9]{1,16}$ ]]; then
            gui_cleanup_warning 'invalid timestamp for retained log.'
            continue
        fi

        if ((10#${modified_time} <= cutoff)); then
            # Revalidate both the containing directory and target inode after
            # the observation window. Preserve anything replaced or ambiguous.
            # shellcheck disable=SC2310 # Failure preserves external state.
            if ! validate_private_state_directory resolved_state \
                || ! state_identity_after=$(stat -c '%d:%i' \
                    -- "${resolved_state}" 2>/dev/null) \
                || [[ ${state_identity_after} != "${state_identity}" ]]; then
                gui_cleanup_warning 'state changed during log cleanup; stopping.'
                return 0
            fi
            file_metadata_after=$(stat -c '%d:%i:%u:%a:%Y' \
                -- "${log_file}" 2>/dev/null) || file_metadata_after=''
            if [[ ${file_metadata_after} != "${file_metadata}" ]]; then
                gui_cleanup_warning 'preserving a replaced retained log.'
                continue
            fi
            if ! rm -f -- "${log_file}" 2>/dev/null; then
                gui_cleanup_warning 'unable to remove expired log.'
            fi
        fi
    done

    return 0
}

default_output_dir() {
    local candidate=''
    local kind=''

    if command -v xdg-user-dir >/dev/null 2>&1; then
        for kind in DOWNLOAD VIDEOS; do
            # shellcheck disable=SC2310 # Reject the entire reply and try the next directory.
            candidate=$(xdg-user-dir "${kind}" 2>/dev/null | read_gui_record) || continue
            if [[ ${candidate} == /* && ${candidate} != *$'\r'* && -d ${candidate} ]]; then
                printf '%s\n' "${candidate}"
                return
            fi
        done
    fi

    for candidate in "${HOME}/Downloads" "${HOME}/Videos" "${HOME}"; do
        if [[ ${candidate} == /* && ${candidate} != *$'\n'* &&
            ${candidate} != *$'\r'* && -d ${candidate} ]]; then
            printf '%s\n' "${candidate}"
            return
        fi
    done
    printf '/\n'
}

select_url() {
    local output_variable=$1
    local entered_url
    local entered_authority=''
    local capture_status

    run_zenity_capture entered_url --entry \
        --title="${APP_DIALOG_TITLE}" \
        --text="Paste the video URL to download:" \
        --ok-label='Continue' \
        --cancel-label='Cancel' \
        --width=700
    capture_status=${ZENITY_STATUS}

    if ((capture_status != 0)); then
        return "${capture_status}"
    fi

    if [[ ${entered_url} == *$'\n'* || ${entered_url} == *$'\r'* ]]; then
        show_error "The URL must not contain line breaks."
        return 2
    fi

    # shellcheck disable=SC2310 # Distinguish invalid input from an assignment error.
    normalize_url_entry entered_url "${entered_url}" || {
        capture_status=$?
        ((capture_status == 2)) || return 70
        show_error "The URL must start with http:// or https://. Encode spaces and control characters."
        return 2
    }
    entered_authority=${entered_url#*://}
    entered_authority=${entered_authority%%/*}
    entered_authority=${entered_authority%%\?*}
    entered_authority=${entered_authority%%\#*}
    if [[ ${entered_authority} == *@* ]]; then
        show_error 'URLs containing user information are not accepted.'
        return 2
    fi

    printf -v "${output_variable}" '%s' "${entered_url}" || return 70
    return 0
}

url_is_youtube() {
    (($# == 1)) || return 2
    # Match the engine's ASCII host folding without changing the dialog locale.
    local LC_ALL=C
    local requested_url=$1
    local url_authority=''
    local url_host=''

    url_authority=${requested_url#*://}
    url_authority=${url_authority%%/*}
    url_authority=${url_authority%%\?*}
    url_authority=${url_authority%%\#*}
    [[ ${url_authority} != *@* ]] || return 1

    url_host=${url_authority%%:*}
    url_host=${url_host,,}
    url_host=${url_host%.}
    case ${url_host} in
        youtube.com | *.youtube.com | youtu.be | *.youtu.be | \
            youtube-nocookie.com | *.youtube-nocookie.com)
            return 0
            ;;
        *) return 1 ;;
    esac
}

url_is_arte() {
    (($# == 1)) || return 2
    local authority=${1#*://}
    local host=''
    authority=${authority%%/*}
    authority=${authority%%\?*}
    authority=${authority%%\#*}
    [[ ${authority} != *@* ]] || return 1
    host=${authority%%:*}
    host=${host,,}
    host=${host%.}
    [[ ${host} == arte.tv || ${host} == *.arte.tv ]]
}

select_profile() {
    local output_variable=$1
    local is_youtube=$2
    local video_label=${PROFILE_LABEL_VIDEO}
    local video_profile=video
    local default_video=TRUE
    local default_audio=FALSE
    local selected
    local capture_status
    local selected_profile

    if test "${is_youtube}" = true; then
        video_label=${PROFILE_LABEL_YOUTUBE_HLS}
        video_profile=youtube-hls
    elif ! test "${is_youtube}" = false; then
        return 2
    fi

    if test "${LAST_PROFILE:-}" = audio; then
        default_video=FALSE
        default_audio=TRUE
    fi

    run_zenity_capture selected --list \
        --radiolist \
        --title="${APP_DIALOG_TITLE}" \
        --text='Choose the output type:' \
        --column='Select' \
        --column='Profile' \
        --hide-header \
        --print-column=2 \
        --ok-label='Continue' \
        --cancel-label='Cancel' \
        --width=620 \
        --height=305 \
        "${default_video}" "${video_label}" \
        "${default_audio}" "${PROFILE_LABEL_AUDIO}"
    capture_status=${ZENITY_STATUS}

    if ((capture_status != 0)); then
        return "${capture_status}"
    fi

    # Accept only the two displayed labels, even with inherited nocasematch.
    if test "${selected}" = "${video_label}"; then
        selected_profile=${video_profile}
    elif test "${selected}" = "${PROFILE_LABEL_AUDIO}"; then
        selected_profile=audio
    else
        return 2
    fi

    printf -v "${output_variable}" '%s' "${selected_profile}" || return 70
    return 0
}

select_output_dir() {
    local output_variable=$1
    local initial_dir=$2
    local selected_dir
    local resolved_dir
    local capture_status
    local first_error=''

    run_zenity_capture selected_dir --file-selection \
        --directory \
        --title='Choose the destination folder' \
        --filename="${initial_dir%/}/"
    capture_status=${ZENITY_STATUS}

    # Some Zenity/GTK combinations fail only when an initial folder is
    # supplied with --filename. Retry without preselection so the download
    # remains usable instead of aborting on a file-chooser regression.
    if ((capture_status == 70)); then
        first_error=${ZENITY_ERROR}
        run_zenity_capture selected_dir --file-selection \
            --directory \
            --title='Choose the destination folder'
        capture_status=${ZENITY_STATUS}

        if ((capture_status == 70)) && [[ -n ${first_error} ]]; then
            ZENITY_ERROR="${first_error}"$'\n'"${ZENITY_ERROR}"
        fi
    fi

    if ((capture_status != 0)); then
        return "${capture_status}"
    fi

    if [[ ${selected_dir} == *$'\n'* || ${selected_dir} == *$'\r'* ]]; then
        show_error 'The path must not contain line breaks.'
        return 2
    fi

    if [[ ! -d ${selected_dir} || ! -w ${selected_dir} || ! -x ${selected_dir} ]]; then
        show_error "The selected folder is not writable."
        return 2
    fi

    if ! resolved_dir=$(realpath -e -- "${selected_dir}" && printf '.') \
        || [[ ${resolved_dir} != /*$'\n.' ]]; then
        show_error 'The selected folder could not be resolved. It may have been removed or may contain an invalid symbolic link.'
        return 2
    fi
    resolved_dir=${resolved_dir%$'\n.'}
    if [[ ${resolved_dir} == *$'\n'* || ${resolved_dir} == *$'\r'* ]]; then
        show_error 'The path must not contain line breaks.'
        return 2
    fi
    printf -v "${output_variable}" '%s' "${resolved_dir}" || return 70
    return 0
}

# Match the engine's URL syntax without changing the locale of either dialog.
normalize_url_entry() {
    local LC_ALL=C.UTF-8
    local value=$2
    local control_pattern=$'[\001-\037\177]'

    [[ ! ${value} =~ ${control_pattern} ]] || return 2
    value=${value#"${value%%[![:space:]]*}"}
    value=${value%"${value##*[![:space:]]}"}
    # The engine disables nocasematch. Keep the same literal schemes here.
    if ! test "${value%%:*}" = http && ! test "${value%%:*}" = https; then
        return 2
    fi
    [[ ${value#*:} =~ ^//[^[:space:]]+$ ]] || return 2
    printf -v "$1" '%s' "${value}" || return 70
}

wait_for_worker_pgid() {
    local pgid_file=$1
    local worker_pid=$2
    local attempt
    local candidate=''
    local candidate_start_time=''
    local expected_parent=''

    [[ ${worker_pid} == "${WORKER_PID}" ]] || return 3
    for ((attempt = 0; attempt < PGID_WAIT_ATTEMPTS; attempt++)); do
        # shellcheck disable=SC2310 # Never adopt a marker from a recycled launch.
        if [[ -f ${pgid_file} ]] && worker_pid_is_current false; then
            candidate=''
            if { IFS= read -r candidate <"${pgid_file}"; } 2>/dev/null \
                && [[ ${candidate} =~ ^[1-9][0-9]*$ ]]; then
                candidate_start_time=''
                if [[ ${candidate} == "${worker_pid}" ]]; then
                    expected_parent=${BASHPID}
                else
                    expected_parent=${worker_pid}
                fi
                # shellcheck disable=SC2310 # The published PGID is accepted only with full process identity.
                if process_is_session_group_leader \
                    "${candidate}" "${expected_parent}" \
                    candidate_start_time false; then
                    if [[ ${candidate} == "${worker_pid}" ]]; then
                        [[ ${candidate_start_time} == "${WORKER_PID_START_TIME}" ]] || return 3
                    else
                        # shellcheck disable=SC2310 # The published child must belong to this launch.
                        worker_pid_is_current false || return 3
                    fi
                    WORKER_PGID=${candidate} WORKER_PGID_START_TIME=${candidate_start_time}
                    return 0
                fi
            fi
        fi

        # Linux exposes either the no-fork session leader or, for compatibility,
        # a direct child created by an older setsid topology. This fallback keeps
        # a delayed PGID publication from hiding the download process group.
        # A failed probe is normal until the setsid child becomes visible.
        # shellcheck disable=SC2310
        if recover_worker_pgid "${worker_pid}"; then
            return 0
        fi

        # shellcheck disable=SC2310 # A replaced PID cannot publish this worker's group.
        if process_is_running "${worker_pid}" "${WORKER_PID_START_TIME}"; then
            sleep 0.1 || return 4
        elif (($? == 2)); then
            return 3
        else
            return 1
        fi
    done

    # Status 1 means the worker exited before its process group was published;
    # status 2 is the bounded publication timeout while the worker stayed live.
    # Status 3 rejects an identity change during startup.
    # Status 4 reports a failed polling delay.
    return 2
}

# Validate host capabilities and resolve the adjacent production scripts.
initialize_gui_environment() {
    local command_name
    local setsid_help
    local setsid_status=2
    local version_output=''
    local version_value=''

    # Establish the minimal capture stack first. Once it is available, later
    # startup failures remain visible from a desktop launcher without creating
    # an artificial diagnostic log.
    for command_name in mktemp python3 realpath rm stat tail zenity env locale; do
        if ! command -v "${command_name}" >/dev/null 2>&1; then
            gui_stderr "Error: required command \"${command_name}\" was not found." \
                '[DEPENDENCY_MISSING] Dependency check failed. Install the package providing the command named above, then retry.'
            exit 127
        fi
    done

    # Admit Unicode before any dialog can receive user input or a media path.
    # shellcheck disable=SC2310 # Initialization explicitly checks every fallible probe.
    if ! initialize_zenity_command; then
        exit 69
    fi

    # Resolve the shared storage helper before any dialog captures user input.
    # shellcheck disable=SC2310 # The resolver explicitly checks each command.
    if ! resolve_script_dir SCRIPT_DIR SCRIPT_PATH; then
        gui_stderr 'Error: unable to determine the script directory.'
        exit 1
    fi
    readonly SCRIPT_DIR SCRIPT_PATH
    if [[ ! -f ${SCRIPT_DIR}/private-process-signals.sh || -L ${SCRIPT_DIR}/private-process-signals.sh || ! -r ${SCRIPT_DIR}/private-process-signals.sh ]]; then
        gui_stderr 'Error: process signal library is missing or unsafe.'
        exit 66
    fi
    # shellcheck source=private-process-signals.sh
    source "${SCRIPT_DIR}/private-process-signals.sh" || exit 66
    if [[ ! -f ${SCRIPT_DIR}/private-process-supervisor.py ||
        -L ${SCRIPT_DIR}/private-process-supervisor.py ]] \
        || ! python3 -I -B "${SCRIPT_DIR}/private-process-supervisor.py" --check-capabilities; then
        gui_stderr 'Error: Linux process supervision is unavailable; refusing to open a download session.'
        exit 69
    fi

    # shellcheck disable=SC2310 # Both preferred and fallback roots are checked.
    if ! resolve_runtime_tmpdir RUNTIME_TMPDIR; then
        gui_stderr 'Error: no safe local private temporary directory is available.'
        exit 1
    fi
    readonly RUNTIME_TMPDIR
    # Native dialog libraries may create their own temporary files; never pass
    # through an unvalidated ambient TMPDIR after selecting the private root.
    export TMPDIR="${RUNTIME_TMPDIR}"

    initialize_gui_paths

    for command_name in bash chmod date grep mkdir mkfifo mv python3 realpath rmdir sed setsid sleep; do
        if ! command -v "${command_name}" >/dev/null 2>&1; then
            show_error "Required command '${command_name}' was not found."
            exit 127
        fi
    done

    if setsid_help=$(LC_ALL=C setsid --help 2>&1); then
        # A failed redirection is not grep's own no-match verdict.
        setsid_status=0
        {
            LC_ALL=C grep -Eq -- \
                '^[[:space:]]*(-[^[:space:]]+,[[:space:]]+)?--wait([=[:space:]]|$)' \
                || setsid_status=$?
        } <<<"${setsid_help}" || setsid_status=2
    fi
    if ((setsid_status != 0)); then
        if ((setsid_status == 1)); then
            show_error 'This version of setsid does not support --wait.'
        else
            show_error 'Unable to inspect setsid capabilities.'
        fi
        exit 127
    fi

    readonly DOWNLOAD_SCRIPT="${SCRIPT_DIR}/download-video.sh"
    readonly PROGRESS_MONITOR="${SCRIPT_DIR}/progress-monitor.sh"

    if [[ ! -f ${DOWNLOAD_SCRIPT} || ! -x ${DOWNLOAD_SCRIPT} ]]; then
        show_error 'download-video.sh is missing or not executable.'
        exit 1
    fi
    if [[ ! -f ${PROGRESS_MONITOR} || ! -r ${PROGRESS_MONITOR} ]]; then
        show_error 'progress-monitor.sh is missing or not readable.'
        exit 1
    fi

    if version_output=$("${DOWNLOAD_SCRIPT}" --version 2>/dev/null); then
        version_value=${version_output##* }
        if [[ ${version_value} =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
            APP_DIALOG_TITLE="${APP_NAME} — v${version_value}"
        fi
    fi
    readonly APP_DIALOG_TITLE

    load_settings
}

# Collect and persist one valid URL/profile/destination request.
collect_download_request() {
    local is_youtube=false
    local status
    local settings_status

    URL=''
    PROFILE=''
    OUTPUT_DIR=''

    while true; do
        set +e
        select_url URL
        status=$?
        set -e

        case ${status} in
            0) break ;;
            1) exit 0 ;;
            2) continue ;;
            5)
                show_error 'The URL entry dialog timed out.'
                exit 1
                ;;
            *)
                show_zenity_error 'Zenity could not display the URL entry dialog.'
                exit 1
                ;;
        esac
    done

    # Keep the menu preventive while the engine remains the authoritative
    # validator for direct CLI and defense-in-depth use.
    # shellcheck disable=SC2310 # Predicate status is the classification result.
    if url_is_youtube "${URL}"; then
        is_youtube=true
    fi

    while true; do
        set +e
        select_profile PROFILE "${is_youtube}"
        status=$?
        set -e

        case ${status} in
            0) break ;;
            1) exit 0 ;;
            2)
                show_error 'The selected profile is invalid.'
                continue
                ;;
            5)
                show_error 'The profile selection dialog timed out.'
                exit 1
                ;;
            *)
                show_zenity_error 'Zenity could not display the profile selection dialog.'
                exit 1
                ;;
        esac
    done

    # Resolve the folder only once the user reaches this dialog.
    if [[ -z ${LAST_OUTPUT_DIR} || ! -d ${LAST_OUTPUT_DIR} ]]; then
        LAST_OUTPUT_DIR=$(default_output_dir)
    fi

    while true; do
        set +e
        select_output_dir OUTPUT_DIR "${LAST_OUTPUT_DIR}"
        status=$?
        set -e

        case ${status} in
            0) break ;;
            1) exit 0 ;;
            2) continue ;;
            5)
                show_error 'The folder selection dialog timed out.'
                exit 1
                ;;
            *)
                show_zenity_error 'Zenity could not display the folder selection dialog.'
                exit 1
                ;;
        esac
    done

    begin_signal_registration
    set +e
    save_settings "${OUTPUT_DIR}" "${PROFILE}"
    settings_status=$?
    set -e
    finish_signal_registration
    if ((settings_status != 0)); then
        gui_stderr 'Warning: GUI settings could not be saved.'
    fi
}

# Only a successful, complete mktemp record may authorize recursive cleanup
# or log retention. Keep the final LF distinct from bytes in the pathname.
register_gui_session_path() {
    (($# == 1)) || return 2
    local LC_ALL=C
    local candidate=''
    local metadata=''
    local parent=''
    local prefix=''
    local -a options=()

    case $1 in
        directory)
            parent=${RUNTIME_TMPDIR}
            prefix=yt-dlp-gui.
            options=(-d)
            ;;
        log)
            parent=${TEMP_DIR}
            prefix=live-download-log.
            ;;
        *) return 2 ;;
    esac
    [[ ${parent} == /* && -d ${parent} && ! -L ${parent} ]] || return 1
    candidate=$(mktemp "${options[@]}" --tmpdir="${parent}" "${prefix}XXXXXXXX" && printf '.') || return 1
    [[ ${candidate} == "${parent%/}/${prefix}"????????$'\n.' ]] || return 1
    candidate=${candidate%$'\n.'}
    [[ ${candidate##*.} =~ ^[[:alnum:]]{8}$ && ! -L ${candidate} ]] || return 1
    if [[ $1 == directory ]]; then
        [[ -d ${candidate} ]] || return 1
        metadata=$(LC_ALL=C stat -c '%u:%a' -- "${candidate}" 2>/dev/null) || return 1
        [[ ${metadata} == "${EUID}:700" ]] || return 1
        TEMP_DIR=${candidate}
    else
        [[ -f ${candidate} ]] || return 1
        metadata=$(LC_ALL=C stat -c '%u:%a:%h:%s' -- "${candidate}" 2>/dev/null) || return 1
        [[ ${metadata} == "${EUID}:600:1:0" ]] || return 1
        LOG_FILE=${candidate}
    fi
}

# Create the private session state and build the engine command.
prepare_gui_session() {
    local validated_state=''

    if [[ -L ${STATE_DIR} ]]; then
        show_error "The application state path must not be a symbolic link.

Path: ${STATE_DIR}"
        exit 1
    fi
    if ! mkdir -p -- "${STATE_DIR}"; then
        show_error "Unable to create the application state directory.

Path: ${STATE_DIR}"
        exit 1
    fi
    # Clear inherited setgid before checking for exactly 0700.
    if ! chmod -- 00700 "${STATE_DIR}" 2>/dev/null; then
        show_error "Unable to secure the application state directory.

Path: ${STATE_DIR}"
        exit 1
    fi
    # shellcheck disable=SC2310 # Failure is a fatal pre-session trust check.
    if ! validate_private_state_directory validated_state \
        || [[ -z ${validated_state} ]]; then
        show_error "The application state directory is not private or is not owned by the current user.

Path: ${STATE_DIR}"
        exit 1
    fi
    prune_old_logs
    begin_signal_registration
    # shellcheck disable=SC2310 # Replay signals before starting a failure dialog.
    if ! register_gui_session_path directory; then
        finish_signal_registration
        show_error 'Unable to create the temporary working directory.'
        exit 1
    fi
    finish_signal_registration
    WORKER_IDENTITY_TOKEN="${TEMP_DIR}/worker-identity"
    if ! LOG_TIMESTAMP=$(date '+%Y%m%d-%H%M%S'); then
        show_error 'Unable to determine the timestamp for the diagnostic log.'
        exit 1
    fi
    begin_signal_registration
    # shellcheck disable=SC2310 # Failure leaves the log unregistered.
    if ! register_gui_session_path log; then
        finish_signal_registration
        show_error 'Unable to create the private live diagnostic log.'
        exit 1
    fi
    finish_signal_registration
    readonly RESULT_FILE="${TEMP_DIR}/result.txt"
    readonly PGID_FILE="${TEMP_DIR}/pgid"
    PROGRESS_PIPE="${TEMP_DIR}/progress.pipe"
    readonly PROGRESS_PIPE
    if ! mkfifo -m 600 -- "${PROGRESS_PIPE}"; then
        show_error 'Unable to create the private progress pipe.'
        exit 1
    fi
    if ! chmod -- 600 "${LOG_FILE}"; then
        show_error 'Unable to secure the private live diagnostic log.'
        exit 1
    fi
    PROGRESS_MONITOR_ERROR_FILE="${TEMP_DIR}/progress-monitor.stderr"
    PROGRESS_DIALOG_ERROR_FILE="${TEMP_DIR}/progress-dialog.stderr"
    if ! : >"${PROGRESS_MONITOR_ERROR_FILE}" \
        || ! : >"${PROGRESS_DIALOG_ERROR_FILE}" \
        || ! chmod -- 600 \
            "${PROGRESS_MONITOR_ERROR_FILE}" \
            "${PROGRESS_DIALOG_ERROR_FILE}"; then
        show_error 'Unable to create the private progress diagnostics.'
        exit 1
    fi
    readonly PROGRESS_MONITOR_ERROR_FILE PROGRESS_DIALOG_ERROR_FILE

    readonly URL_FILE="${TEMP_DIR}/url.txt"
    # This only selects the GUI experience. The engine independently checks
    # the host and applies the catalogue policy before accepting any selection.
    # shellcheck disable=SC2310 # Host classification is a predicate.
    if [[ ${PROFILE} == video ]] && url_is_arte "${URL}"; then
        ARTE_VIDEO=true
        ARTE_CATALOG_FILE="${TEMP_DIR}/arte-catalogue.json"
        ARTE_SELECTION_FILE="${TEMP_DIR}/arte-selection.json"
    fi
    if ! printf '%s\n' "${URL}" >"${URL_FILE}" \
        || ! chmod -- 600 "${URL_FILE}"; then
        show_error 'Unable to create the private URL transfer file.'
        exit 1
    fi
    URL=''

    PROGRESS_PROFILE=''
    COMMAND=(
        "${DOWNLOAD_SCRIPT}"
        --output-dir "${OUTPUT_DIR}"
        --machine-progress
        --result-file "${RESULT_FILE}"
        --url-file "${URL_FILE}"
    )

    case ${PROFILE} in
        video)
            COMMAND+=(--mode video)
            PROGRESS_PROFILE='video'
            ;;
        youtube-hls)
            COMMAND+=(--mode video --youtube-hls-firefox)
            PROGRESS_PROFILE='video'
            ;;
        audio)
            COMMAND+=(--mode audio)
            PROGRESS_PROFILE='audio'
            ;;
        *)
            show_error "The internal profile '${PROFILE}' is invalid."
            exit 2
            ;;
    esac
    if [[ ${ARTE_VIDEO} == true ]]; then
        COMMAND+=(--track-catalog "${ARTE_CATALOG_FILE}"
            --track-selection "${ARTE_SELECTION_FILE}")
    fi
}

# A replacement dialog would overwrite the child still owned by EXIT.
fail_arte_analysis_dialog() {
    local message=$1

    # shellcheck disable=SC2310 # Only confirmed shutdown releases the PID slot.
    if stop_gui_children; then
        show_error "${message}"
    else
        gui_stderr "Error: ${message}"
    fi
    exit 1
}

# The same supervised engine pauses before reserving or downloading media.
# Only an atomic confirmed selection releases that pause.
wait_for_arte_catalogue() {
    local attempt status=0
    local catalogue_ready=false
    local pause_failed=false

    begin_signal_registration
    # Keep both ends open across fork. Even a ready catalogue can finish
    # before the child opens stdin. Close its inherited writer only after
    # that redirection, so the reader retains the records and can see EOF.
    if ! { exec {PROGRESS_CHANNEL_FD}<>"${PROGRESS_PIPE}"; } 2>/dev/null; then
        finish_signal_registration
        show_error 'Unable to open the track analysis progress channel.'
        exit 1
    fi
    (
        exec 2>/dev/null || exit 70
        exec <"${PROGRESS_PIPE}" {PROGRESS_CHANNEL_FD}>&- 2>"${PROGRESS_DIALOG_ERROR_FILE}" || exit 70
        exec_zenity --progress --pulsate --auto-close \
            --title="${APP_DIALOG_TITLE}" \
            --text='Analyzing the available audio and subtitle tracks...' \
            --percentage=0 --cancel-label='Cancel' --width=700
    ) &
    ZENITY_PID=$!
    # shellcheck disable=SC2310 # Missing launch identity revokes delivery only.
    gui_child_is_running "${ZENITY_PID}" ZENITY_START_TIME || ZENITY_START_TIME=''
    finish_signal_registration
    printf '0\n' >&"${PROGRESS_CHANNEL_FD}"
    for ((attempt = 0; attempt < 9000; attempt++)); do
        # shellcheck disable=SC2310 # Child liveness is observed, never signaling authority.
        if ! gui_child_is_running "${ZENITY_PID}"; then
            break
        fi
        if [[ -f ${ARTE_CATALOG_FILE} && ! -L ${ARTE_CATALOG_FILE} ]]; then
            catalogue_ready=true
            printf '100\n' >&"${PROGRESS_CHANNEL_FD}"
            break
        fi
        # shellcheck disable=SC2310 # The normal error path handles an exited engine.
        if ! worker_pid_is_current false; then
            break
        fi
        if ! sleep 0.2; then
            pause_failed=true
            break
        fi
    done
    exec {PROGRESS_CHANNEL_FD}>&-
    PROGRESS_CHANNEL_FD=''
    # Only Zenity is registered until selection finishes. Its main thread can
    # exit while a sibling still holds the progress channel.
    for ((attempt = 0; attempt < 20; attempt++)); do
        [[ ${pause_failed} == false ]] || break
        # shellcheck disable=SC2310 # Probe liveness without granting signal authority.
        gui_children_are_running || break
        if ! sleep 0.1; then
            pause_failed=true
            break
        fi
    done
    # A timer failure supplies no dialog status or permission to reuse its PID.
    if [[ ${pause_failed} == true ]]; then
        fail_arte_analysis_dialog 'Unable to wait for the track analysis dialog.'
    fi
    # shellcheck disable=SC2310 # A nonresponsive dialog is a bounded failure.
    if gui_children_are_running; then
        fail_arte_analysis_dialog 'The track analysis dialog did not close.'
    fi
    wait "${ZENITY_PID}" || status=$?
    ZENITY_PID=''
    ZENITY_START_TIME=''
    if ((status == 1)); then
        exit 130
    elif ((status != 0)); then
        append_session_diagnostic "${PROGRESS_DIALOG_ERROR_FILE}" 'Track analysis dialog diagnostic:'
        show_error_with_log 'Track analysis failed' 'The track analysis dialog failed.'
        exit 1
    elif [[ ${catalogue_ready} != true ]]; then
        # A failed liveness probe alone cannot establish exit. Only collect
        # after confirming quiescence of the worker and its group. Recheck
        # once after a transient veto before reporting a missing catalogue.
        # shellcheck disable=SC2310 # The bounded check handles failures explicitly.
        if [[ -n ${WORKER_PID} && -n ${WORKER_PGID} ]] \
            && wait_for_worker_exit 2 \
            && [[ ${WAITED_WORKER_STATUS} =~ ^[1-9][0-9]*$ ]]; then
            show_error_with_log 'Track analysis failed' \
                "The download process exited during track analysis with status ${WAITED_WORKER_STATUS}."
            exit 1
        fi
        show_error_with_log 'Track analysis failed' 'No track catalogue was produced. The programme may be unavailable; inspect the diagnostic log and retry.'
        exit 1
    fi
}

# Export only bounded labels and verified choices, never extraction data.
arte_gui_catalogue() {
    # Report a failed response write once, without retrying a buffered flush at exit.
    python3 -I -B -u - "${SCRIPT_DIR}/private-art-tracks.py" "${ARTE_CATALOG_FILE}" "$@" <<'PY_ARTE_GUI'
import importlib.util
import os
import stat
import sys

NONE_ID = '__no_subtitles__'
messages = {
    'original_audio_unknown': 'The original audio could not be identified reliably. French or the available default audio is selected.',
    'original_audio_ambiguous': 'The original audio is uncertain. Check the selected audio before continuing.',
    'audio_language_unknown': 'The selected audio language is unknown. No subtitles is preselected.',
    'french_full_unavailable': 'Full French subtitles are unavailable. No subtitles is preselected; forced subtitles are not a replacement.',
    'french_full_ambiguous': 'Several full French subtitle tracks are available. Choose the track you want, or No subtitles.',
}

def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    primary = None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or info.st_mode & 0o077 or info.st_size > 65536):
            raise ValueError('unsafe private track state')
        payload = bytearray()
        while len(payload) <= 65536:
            chunk = os.read(fd, 65537 - len(payload))
            if not chunk:
                return payload.decode('utf-8')
            payload.extend(chunk)
        raise ValueError('oversized private track state')
    except BaseException as error:
        primary = error
        raise
    finally:
        try:
            os.close(fd)
        except OSError as later:
            if primary is None:
                raise
            primary.add_note(f'Private track close also failed (errno {later.errno}).')

try:
    spec = importlib.util.spec_from_file_location('public_tracks', sys.argv.pop(1))
    if spec is None or spec.loader is None:
        raise ValueError('missing track validator')
    tracks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tracks)
    # Validate the exact snapshots used below, including on a second checklist.
    try:
        catalogue = tracks.decode_json_object(read_private(sys.argv[1]))
        selected = tracks.decode_json_object(read_private(sys.argv[3]))
        tracks.validate_selection(catalogue, selected)
    except tracks.ArteError as failure:
        raise ValueError('invalid track state') from failure
    groups = {kind: catalogue[kind] for kind in ('audio', 'subtitles')}
    for rows in groups.values():
        if len(rows) > 32 or any(not row['label'] for row in rows):
            raise ValueError('invalid checklist rows')
    notices = selected['messages']
    if len(notices) > 8:
        raise ValueError('too many selection messages')
    if sys.argv[2] == 'rows':
        result = ['|'.join(selected['audio']), '|'.join(selected['subtitles']), selected['default_audio'],
                  selected['default_subtitle'] or '', '\n'.join(messages[item] for item in notices)]
        for kind, rows in groups.items():
            for row in rows:
                result.extend([kind, row['id'], row['label'], 'TRUE' if row['id'] in selected[kind] else 'FALSE'])
    elif sys.argv[2] == 'choice':
        kind = sys.argv[4]
        if kind not in groups:
            raise ValueError('invalid choice kind')
        answer = read_private(sys.argv[5])
        if len(answer) > 4096:
            raise ValueError('oversized choice')
        choices = answer.split('|') if answer else []
        available = {item['id'] for item in groups[kind]}
        if kind == 'subtitles':
            available.add(NONE_ID)
        if (len(choices) > (15 if kind == 'audio' else 33) or len(choices) != len(set(choices))
                or any(item not in available for item in choices)):
            raise ValueError('invalid or repeated choice ID')
        if kind == 'audio':
            if not choices:
                raise ValueError('missing audio')
            result = ['custom', '|'.join(choices)]
        elif NONE_ID in choices and len(choices) > 1:
            # A checkbox list has no live mutual exclusion. Return the complete
            # valid conflicting state for an inline retry; never infer intent.
            result = ['conflict', '|'.join(choices)]
        elif not choices or choices == [NONE_ID]:
            result = ['none', '']
        else:
            result = ['custom', '|'.join(choices)]
    else:
        raise ValueError('invalid GUI operation')
    # 0xff cannot occur in UTF-8. A valid ID prefix is not a complete choice.
    payload = ('\0'.join(result) + '\0').encode('utf-8') + b'\xff'
    if sys.stdout.buffer.write(payload) != len(payload):
        raise ValueError('incomplete track result')
    sys.stdout.buffer.flush()
except (OSError, ValueError, TypeError, KeyError, IndexError):
    print('Error: invalid track catalogue or selection; analyze the programme again.', file=sys.stderr)
    sys.exit(65)
PY_ARTE_GUI
}

# mapfile can succeed with a short last field. Check the end marker and
# the layout before replacing either array used by the selection dialog.
read_arte_gui_result() {
    local LC_ALL=C
    local -n output=$1
    local -a records=()
    local count

    mapfile -d '' -t -n 263 records 2>/dev/null <"$2" || return 1
    count=$((${#records[@]} - 1))
    ((count >= 2 && count <= 261)) || return 1
    [[ ${records[count]} == $'\xff' ]] || return 1
    case $1 in
        rows) ((count >= 5 && (count - 5) % 4 == 0)) || return 1 ;;
        choice) ((count == 2)) || return 1 ;;
        *) return 2 ;;
    esac
    output=("${records[@]:0:count}")
}

# Keep a failed open or write out of the parent shell. A broken stderr
# must not turn a storage error into SIGPIPE before worker retirement.
save_arte_checklist() {
    local path=$1 answer=$2

    if ! (printf '%s' "${answer}" >"${path}") 2>/dev/null; then
        show_error 'Unable to save the private checklist response.'
        exit 73
    fi
}

load_arte_gui_result() {
    local reply_file=$1 status=0
    shift

    # The helper validates the catalogue and emits either rows or a choice.
    # Preserve the distinction between its refusal and the shell open.
    # Silence only the open. Keep the validator's fixed diagnostic on stderr.
    # shellcheck disable=SC2310
    (
        { exec >"${reply_file}"; } 2>/dev/null || exit 73
        arte_gui_catalogue "$@" || exit 65
    ) || status=$?
    if ((status == 65)); then
        return 1
    elif ((status != 0)); then
        show_error 'Unable to prepare the private track response.'
        exit 73
    fi
    read_arte_gui_result "$1" "${reply_file}"
}

require_arte_dialog_success() {
    case ${ZENITY_STATUS} in
        0) return 0 ;;
        1) exit 130 ;;
        *)
            show_zenity_error 'The track selection dialog failed.'
            exit 1
            ;;
    esac
}

# Helper-generated choices keep automatic rules and explicit intent together.
# Only the confirmed state is moved to the engine's selection handoff path.
update_arte_choice() {
    local state=$1 draft=$2 audio_mode=$3 subtitle_mode=$4
    local selector_status=0
    local selected_audio=$5 selected_subtitles=$6 id
    local default_audio=${7-} default_subtitle=${8-}
    local -a audio_ids=() subtitle_ids=()
    local -a selection_command=(python3 -I -B "${SCRIPT_DIR}/private-art-tracks.py" select
        --catalogue "${ARTE_CATALOG_FILE}" --audio-mode "${audio_mode}"
        --subtitle-mode "${subtitle_mode}" --output "${draft}")

    if [[ ${audio_mode} == custom && -n ${selected_audio} ]]; then
        IFS='|' read -r -a audio_ids <<<"${selected_audio}"
        for id in "${audio_ids[@]}"; do selection_command+=(--audio "${id}"); done
    fi
    if [[ ${subtitle_mode} == custom && -n ${selected_subtitles} ]]; then
        IFS='|' read -r -a subtitle_ids <<<"${selected_subtitles}"
        for id in "${subtitle_ids[@]}"; do selection_command+=(--subtitle "${id}"); done
    fi
    if [[ -n ${default_audio} && "|${selected_audio}|" == *"|${default_audio}|"* ]]; then
        selection_command+=(--default-audio "${default_audio}")
    fi
    if [[ ${subtitle_mode} == custom && -n ${default_subtitle} &&
        "|${selected_subtitles}|" == *"|${default_subtitle}|"* ]]; then
        selection_command+=(--default-subtitle "${default_subtitle}")
    fi
    # Keep Bash's open diagnostic in a child. A broken stderr must not
    # interrupt the GUI before it can report the failure and clean up.
    ({ "${selection_command[@]}" || exit 65; } >>"${LOG_FILE}" 2>&1) || selector_status=$?
    if ((selector_status == 65)); then
        show_error_with_log 'Track selection failed' 'Unable to prepare the track selection. Check available tracks and private storage, then analyze the programme again.'
        exit 65
    elif ((selector_status != 0)); then
        show_error 'Unable to open the private track selection log.'
        exit 73
    fi
    if ! mv -T -- "${draft}" "${state}"; then
        show_error 'Unable to save the private track selection.'
        exit 73
    fi
}

select_arte_tracks() {
    local rows_file="${TEMP_DIR}/arte-rows"
    local state="${TEMP_DIR}/arte-selection-confirmation.json"
    local draft="${TEMP_DIR}/arte-selection-draft.json"
    local choice_file=''
    local selected_audio='' selected_subtitles='' subtitle_mode=''
    local default_audio='' default_subtitle='' information='' subtitle_notice=''
    local id label checked index
    local -a rows=() choice=() audio_rows=() subtitle_rows=()
    local -r none_id=__no_subtitles__

    wait_for_arte_catalogue
    if ! choice_file=$(mktemp --tmpdir="${TEMP_DIR}" '.track-choice.XXXXXXXX'); then
        show_error 'Unable to prepare private track selection.'
        exit 73
    fi
    # Each URL begins with the helper's recommendation. Audio confirmation
    # recalculates subtitles once, before their first display; the final choice
    # is explicit and is never replaced by another automatic recommendation.
    update_arte_choice "${state}" "${draft}" auto auto '' ''
    # shellcheck disable=SC2310 # The loader checks both emission and parsing.
    if ! load_arte_gui_result "${rows_file}" rows "${state}"; then
        show_error 'The track catalogue is invalid. Analyze the programme again.'
        exit 65
    fi
    default_audio=${rows[2]}
    information='Audio tracks: select one or more.'
    if [[ -n ${rows[4]} ]]; then
        information+=$'\n\n'"${rows[4]}"
    fi
    for ((index = 5; index + 3 < ${#rows[@]}; index += 4)); do
        if [[ ${rows[index]} == audio ]]; then
            label=${rows[index + 2]}
            if [[ ${rows[index + 3]} == TRUE && ${rows[index + 1]} == "${default_audio}" ]]; then
                label+=' (default)'
            fi
            audio_rows+=("${rows[index + 3]}" "${rows[index + 1]}" "${label}")
        fi
    done
    run_zenity_capture selected_audio --list --checklist \
        --title="${APP_DIALOG_TITLE}" --text="${information}" \
        --column='Select' --column='ID' --column='Audio' --hide-column=2 --print-column=2 \
        --separator='|' --ok-label='Continue' --cancel-label='Cancel' \
        --width=800 --height=520 "${audio_rows[@]}"
    require_arte_dialog_success
    if [[ -z ${selected_audio} ]]; then
        show_error 'Select at least one audio track.'
        exit 65
    fi
    save_arte_checklist "${choice_file}" "${selected_audio}"
    # shellcheck disable=SC2310 # Reject malformed/duplicate IDs before shell splitting.
    if ! load_arte_gui_result "${rows_file}" choice "${state}" audio "${choice_file}"; then
        show_error 'Choose available audio tracks without duplicate entries.'
        exit 65
    fi
    selected_audio=${choice[1]}
    update_arte_choice "${state}" "${draft}" custom auto "${selected_audio}" '' "${default_audio}"
    # shellcheck disable=SC2310 # The helper alone computes language/default policy.
    if ! load_arte_gui_result "${rows_file}" rows "${state}"; then
        show_error 'The track selection is invalid. Analyze the programme again.'
        exit 65
    fi
    selected_audio=${rows[0]}
    selected_subtitles=${rows[1]}
    default_audio=${rows[2]}
    default_subtitle=${rows[3]}
    subtitle_notice=${rows[4]}
    if [[ -z ${selected_subtitles} ]]; then
        selected_subtitles=${none_id}
    fi
    information='Subtitles: select tracks, or No subtitles.'
    if [[ -n ${subtitle_notice} ]]; then
        information+=$'\n\n'"${subtitle_notice}"
    fi
    while :; do
        subtitle_rows=()
        checked=FALSE
        if [[ "|${selected_subtitles}|" == *"|${none_id}|"* ]]; then
            checked=TRUE
        fi
        subtitle_rows+=("${checked}" "${none_id}" 'No subtitles')
        for ((index = 5; index + 3 < ${#rows[@]}; index += 4)); do
            if [[ ${rows[index]} == subtitles ]]; then
                id=${rows[index + 1]}
                label=${rows[index + 2]}
                checked=FALSE
                if [[ "|${selected_subtitles}|" == *"|${id}|"* ]]; then
                    checked=TRUE
                    if [[ ${subtitle_mode} != conflict && ${id} == "${default_subtitle}" ]]; then
                        label+=' (default)'
                    fi
                fi
                subtitle_rows+=("${checked}" "${id}" "${label}")
            fi
        done
        run_zenity_capture selected_subtitles --list --checklist \
            --title="${APP_DIALOG_TITLE}" --text="${information}" \
            --column='Select' --column='ID' --column='Subtitles' --hide-column=2 --print-column=2 \
            --separator='|' --ok-label='Continue' --cancel-label='Cancel' \
            --width=820 --height=520 "${subtitle_rows[@]}"
        require_arte_dialog_success
        save_arte_checklist "${choice_file}" "${selected_subtitles}"
        # shellcheck disable=SC2310 # Validate every ID before interpreting No subtitles.
        if ! load_arte_gui_result "${rows_file}" choice "${state}" subtitles "${choice_file}"; then
            show_error 'Choose available subtitle tracks without duplicate entries.'
            exit 65
        fi
        subtitle_mode=${choice[0]}
        selected_subtitles=${choice[1]}
        if [[ ${subtitle_mode} != conflict ]]; then
            break
        fi
        # Preserve all checked rows on conflict, including No subtitles. A
        # highlighted row is never a choice; only Zenity's checkbox IDs count.
        # Hide the default label during the retry. Keep the recommendation
        # for update_arte_choice, which checks that the track is still selected.
        information='Subtitles: choose No subtitles OR subtitle tracks, not both. Uncheck one of these choices, then Continue.'
    done
    update_arte_choice "${state}" "${draft}" custom "${subtitle_mode}" \
        "${selected_audio}" "${selected_subtitles}" "${default_audio}" "${default_subtitle}"
    # Only the second accepted checklist releases the existing engine wait.
    if ! mv -T -- "${state}" "${ARTE_SELECTION_FILE}"; then
        show_error 'Unable to confirm the track selection.'
        exit 73
    fi
}

# Start the isolated engine session and require a controllable process group.
start_download_worker() {
    local pgid_status
    local worker_start_time=''
    local worker_exit_status=''
    local launched_pid='' published_pid='' record_size=''

    WORKER_ENGINE_SUPERVISION=true
    begin_signal_registration
    # shellcheck disable=SC2016 # Expanded by the intentionally nested shell.
    YTDLP_ARIA2_GUI_WORKER_TOKEN="${WORKER_IDENTITY_TOKEN}" \
        YTDLP_ARIA2_SUPERVISED_SESSION=true \
        LC_ALL=C setsid --wait bash -c '
        pgid_file=$1
        shift
        pgid_temporary="${pgid_file}.tmp"
        printf "%s\n" "$$" >"${pgid_temporary}" || exit 125
        mv -Tf -- "${pgid_temporary}" "${pgid_file}" || exit 125
        exec "$@"
    ' bash "${PGID_FILE}" "${COMMAND[@]}" >"${LOG_FILE}" 2>&1 &
    WORKER_PID=$!
    # The direct-child start time is captured before deferred signals are
    # replayed, so cleanup never grants a recycled PID fallback authority.
    # shellcheck disable=SC2310 # Failure is handled by the startup path after registration closes.
    if process_is_direct_child_of \
        "${WORKER_PID}" "${BASHPID}" worker_start_time true; then
        WORKER_PID_START_TIME=${worker_start_time}
    fi
    finish_signal_registration

    set +e
    wait_for_worker_pgid "${PGID_FILE}" "${WORKER_PID}"
    pgid_status=$?
    set -e
    if ((pgid_status != 0)); then
        launched_pid=${WORKER_PID}
        # shellcheck disable=SC2310
        if ! stop_worker "${pgid_status}"; then
            gui_cleanup_warning 'worker shutdown could not be confirmed after startup failed.'
        elif ((pgid_status == 1)) && [[ ${WAITED_WORKER_STATUS} == 0 && ${ARTE_VIDEO} == false &&
            -f ${PGID_FILE} && ! -L ${PGID_FILE} ]] \
            && { IFS= read -r published_pid <"${PGID_FILE}"; } 2>/dev/null \
            && [[ ${published_pid} == "${launched_pid}" ]] \
            && record_size=$(LC_ALL=C stat -Lc '%s' -- "${PGID_FILE}" 2>/dev/null) \
            && [[ ${record_size} == "$((${#launched_pid} + 1))" ]]; then
            # A no-fork worker can finish while the GUI is descheduled.
            # The exact marker corroborates this launch only after collection.
            WORKER_STATUS=0
            handle_worker_result
            exit 0
        fi
        if ((pgid_status == 1)) \
            && [[ ${WAITED_WORKER_STATUS} =~ ^[0-9]+$ ]]; then
            worker_exit_status=${WAITED_WORKER_STATUS}
            show_error_with_log \
                'Download failed' \
                "The download process exited during startup with status ${worker_exit_status}."
            if ((worker_exit_status != 0)); then
                exit "${worker_exit_status}"
            fi
            exit 1
        fi
        show_error_with_log \
            'Download failed' \
            'The download process group could not be confirmed during startup.'
        exit 1
    fi
}

# Run the progress pipeline, map dialog outcomes, and reap the engine worker.
run_progress_dialog() {
    # shellcheck disable=SC2034 # Populated through resolve_confirmed_final_path's output parameter.
    local confirmed_result=''
    local ignored_output=''
    local attempt=0
    local monitor_failure=''
    local zenity_status=0
    local worker_status=''
    local shutdown_confirmed=true
    local cancellation_text='The download was canceled.'
    local timeout_text='The progress dialog timed out; the download was stopped.'

    begin_signal_registration
    # On Linux an O_RDWR guard lets each child open its own direction
    # even if its peer exits before opening the FIFO. Reopen the pinned
    # object and drop the guard before running either consumer.
    if [[ ! -p ${PROGRESS_PIPE} || -L ${PROGRESS_PIPE} ]] \
        || ! { exec {PROGRESS_CHANNEL_FD}<>"${PROGRESS_PIPE}"; } 2>/dev/null; then
        finish_signal_registration
        # Do not let the worker continue while an error dialog is open.
        # shellcheck disable=SC2310 # EXIT retries an unconfirmed shutdown.
        if ! stop_worker; then
            gui_stderr 'Error: unable to open the progress channel. Worker shutdown is unconfirmed.'
            exit 1
        fi
        show_error 'Unable to open the progress channel.'
        exit 1
    fi
    (
        exec 2>/dev/null || exit 70
        exec <"/proc/self/fd/${PROGRESS_CHANNEL_FD}" {PROGRESS_CHANNEL_FD}>&- \
            2>"${PROGRESS_DIALOG_ERROR_FILE}" || exit 70
        exec_zenity --progress \
            --title="${APP_DIALOG_TITLE}" \
            --text='Initializing...' \
            --percentage=0 \
            --auto-close \
            --cancel-label='Cancel' \
            --width="${PROGRESS_DIALOG_WIDTH}"
    ) &
    ZENITY_PID=$!
    # shellcheck disable=SC2310 # Missing launch identity revokes delivery only.
    gui_child_is_running "${ZENITY_PID}" ZENITY_START_TIME || ZENITY_START_TIME=''
    bash "${PROGRESS_MONITOR}" \
        "${LOG_FILE}" "${WORKER_PID}" "${RESULT_FILE}" \
        "${PROGRESS_PROFILE}" "${OUTPUT_DIR}" \
        ${WORKER_PID_START_TIME:+"${WORKER_PID_START_TIME}"} \
        >"/proc/self/fd/${PROGRESS_CHANNEL_FD}" {PROGRESS_CHANNEL_FD}>&- \
        2>"${PROGRESS_MONITOR_ERROR_FILE}" &
    PROGRESS_MONITOR_PID=$!
    # shellcheck disable=SC2310 # Missing launch identity revokes delivery only.
    gui_child_is_running "${PROGRESS_MONITOR_PID}" PROGRESS_MONITOR_START_TIME || PROGRESS_MONITOR_START_TIME=''
    if ! { exec {PROGRESS_CHANNEL_FD}>&-; } 2>/dev/null; then
        finish_signal_registration
        gui_stderr 'Error: unable to close the progress channel after launch.'
        exit 1
    fi
    PROGRESS_CHANNEL_FD=''
    finish_signal_registration

    set +e
    wait "${ZENITY_PID}"
    zenity_status=$?
    set -e
    ZENITY_PID=''
    ZENITY_START_TIME=''

    if ((zenity_status == 0)); then
        # Closing the FIFO does not establish that its producer has exited.
        # Keep a natural status available until shutdown becomes necessary.
        # shellcheck disable=SC2310 # Uncertainty vetoes a blocking wait.
        while gui_children_are_running; do
            if ((attempt >= 20)) || ! sleep 0.1; then
                monitor_failure='Could not confirm progress monitor exit after the dialog closed.'
                break
            fi
            ((attempt += 1))
        done
    fi

    if ((zenity_status != 0)) || [[ -n ${monitor_failure} ]]; then
        # Leave an unconfirmed monitor registered for EXIT cleanup.
        # shellcheck disable=SC2310
        if ! stop_gui_children; then
            shutdown_confirmed=false
            gui_cleanup_warning 'progress monitor shutdown could not be confirmed.'
        fi
    else
        wait "${PROGRESS_MONITOR_PID}" || monitor_failure="The progress monitor failed with status $?."
        PROGRESS_MONITOR_PID=''
        PROGRESS_MONITOR_START_TIME=''
    fi

    # Resolve the dialog result first: closing Zenity also closes the FIFO and
    # can make an otherwise healthy progress monitor exit on SIGPIPE.
    if ((zenity_status != 0)); then
        if ((zenity_status == 1)); then
            # Give an engine already leaving its atomic publication path a
            # short opportunity to finish before cancellation sends TERM.
            # shellcheck disable=SC2310
            wait_for_worker_exit 2 || true
        fi
        # shellcheck disable=SC2310
        if stop_worker; then
            worker_status=${WAITED_WORKER_STATUS}
        else
            shutdown_confirmed=false
            gui_cleanup_warning 'worker shutdown could not be confirmed after the progress dialog closed.'
        fi
        if [[ ${shutdown_confirmed} != true ]]; then
            cancellation_text='Cancellation was requested, but process shutdown could not be confirmed. Active private temporary files will be preserved until shutdown is confirmed.'
            timeout_text='The progress dialog timed out and process shutdown could not be confirmed. Active private temporary files will be preserved until shutdown is confirmed.'
        fi

        # A late Cancel may race with TERM after publication. Only a collected
        # status 143 can be reconciled with a confirmed path. A readable
        # record cannot override a worker error or stand in for a missing wait.
        # shellcheck disable=SC2310 # Result validation intentionally selects the cancel-race outcome.
        if ((zenity_status == 1)) && [[ ${shutdown_confirmed} == true && -n ${worker_status} ]] \
            && { ((worker_status == 0)) || resolve_confirmed_final_path confirmed_result; }; then
            if ((worker_status == 143)); then
                worker_status=0
            fi
            zenity_status=0
        elif ((zenity_status == 1)); then
            run_zenity_capture ignored_output --info \
                --title="${APP_DIALOG_TITLE}" \
                --text="${cancellation_text}" \
                --no-markup \
                --ok-label='Close' \
                --width=420
            : "${ignored_output}"
            exit 130
        elif ((zenity_status == 5)); then
            append_session_diagnostic \
                "${PROGRESS_DIALOG_ERROR_FILE}" \
                'Progress dialog diagnostic:'
            show_error_with_log \
                'Download failed' \
                "${timeout_text}"
            exit 1
        else
            append_session_diagnostic \
                "${PROGRESS_DIALOG_ERROR_FILE}" \
                'Progress dialog diagnostic:'
            show_error_with_log \
                'Download failed' \
                "The progress dialog exited with status ${zenity_status}."
            exit 1
        fi
    fi

    if [[ -n ${monitor_failure} ]]; then
        # shellcheck disable=SC2310
        if ! stop_worker; then
            gui_cleanup_warning 'worker shutdown could not be confirmed after a monitor failure.'
        fi
        append_session_diagnostic \
            "${PROGRESS_MONITOR_ERROR_FILE}" \
            'Progress monitor diagnostic:'
        show_error_with_log \
            'Download failed' \
            "${monitor_failure} Check the destination folder before retrying. The file may already be there."
        exit 1
    fi

    if [[ -z ${worker_status} ]]; then
        # shellcheck disable=SC2310
        if wait_for_worker_exit 100; then
            worker_status=${WAITED_WORKER_STATUS}
        else
            # shellcheck disable=SC2310
            if ! stop_worker; then
                gui_cleanup_warning 'worker shutdown could not be confirmed after the progress dialog closed.'
            fi
            show_error_with_log \
                'Download failed' \
                'Worker shutdown could not be confirmed within the time limit.'
            exit 1
        fi
    fi

    if [[ -z ${worker_status} ]]; then
        show_error_with_log 'Download failed' 'The download worker exit status is unavailable.'
        exit 1
    fi
    WORKER_STATUS=${worker_status}
}

# Preserve the final newline from realpath until the caller checks the path.
read_confirmed_final_path() {
    local LC_ALL=C
    local candidate=''
    local result_path=''
    local record_size=''
    local bytes=0

    # Bash read discards NUL. Count the bytes and actual LF delimiters so
    # a shortened record cannot silently name a different existing file.
    [[ -f ${RESULT_FILE} && -s ${RESULT_FILE} ]] || return 1
    record_size=$(LC_ALL=C stat -Lc '%s' -- "${RESULT_FILE}" 2>/dev/null) || return 1
    # A loop's status loses the final read error, even with errexit.
    while :; do
        IFS= read -r result_path || {
            (($? == 1)) || return 1
            break
        }
        bytes=$((bytes + ${#result_path} + 1))
        if [[ -n ${result_path} ]]; then
            candidate=${result_path}
        fi
    done <"${RESULT_FILE}" || return 1
    if [[ -n ${result_path} ]]; then
        bytes=$((bytes + ${#result_path}))
        candidate=${result_path}
    fi
    test "${bytes}" = "${record_size}" || return 1

    [[ -n ${candidate} && ! -L ${candidate} ]] || return 1
    realpath -e -- "${candidate}" 2>/dev/null && printf '.'
}

# Resolve the final result and prove that it belongs to the selected directory.
resolve_confirmed_final_path() {
    (($# == 1)) || return 2
    local LC_ALL=C
    local output_name=$1
    local resolved=''

    # Read the receipt inside the existing command substitution.
    # A broken stderr pipe must not terminate the GUI before its dialog.
    # shellcheck disable=SC2310 # The reader returns failures explicitly so the GUI can report them.
    resolved=$(read_confirmed_final_path) || return 1
    [[ ${resolved} == /*$'\n.' ]] || return 1
    resolved=${resolved%$'\n.'}
    [[ ${resolved} != *$'\n'* && ${resolved} != *$'\r'* &&
        -f ${resolved} && ! -L ${resolved} ]] || return 1
    [[ ${OUTPUT_DIR} == / ]] || test "${resolved:0:${#OUTPUT_DIR}+1}" = "${OUTPUT_DIR}/" || return 1

    printf -v "${output_name}" '%s' "${resolved}"
}

discard_success_log() {
    if [[ -z ${LOG_FILE} ]]; then
        return 0
    fi
    if rm -f -- "${LOG_FILE}"; then
        LOG_FILE=''
        return 0
    fi

    retain_sanitized_log
    return 1
}

# Present the successful result and handle open-folder/new-download actions.
show_success_dialog() {
    (($# == 1)) || return 2
    local final_path=$1
    local success_text='The download is complete.'
    local retained_log=''
    local success_action=''
    local success_status
    local -a success_dialog_arguments=()

    success_text+=$'\n\nFile: '
    success_text+="${final_path}"

    success_dialog_arguments=(
        --question
        --title="${APP_DIALOG_TITLE}"
        --text="${success_text}"
        --no-markup
        --extra-button='New download'
        --ok-label='Open folder'
        --cancel-label='Close'
        --width=700
    )
    # shellcheck disable=SC2310 # Availability controls the optional action.
    if validated_retained_log_path retained_log \
        && [[ -n ${retained_log} ]]; then
        success_dialog_arguments+=(--extra-button='View log')
    fi
    while true; do
        run_zenity_capture success_action "${success_dialog_arguments[@]}"
        success_status=${ZENITY_STATUS}
        # A failed dialog can leave a button label on stdout.
        ((success_status == 0 || success_status == 1)) || break

        if test "${success_action}" = 'View log'; then
            view_retained_log
            success_action=''
            continue
        fi
        if test "${success_action}" = 'New download'; then
            # exec does not run EXIT cleanup; remove the completed private
            # session before starting a fresh GUI lifecycle.
            # shellcheck disable=SC2310 # Failure retains a safe diagnostic before cleanup.
            if ! discard_success_log; then
                show_error_with_log \
                    'Cleanup warning' \
                    'The download completed, but its private live diagnostic log could not be deleted.'
            fi
            # shellcheck disable=SC2310 # Failure keeps this lifecycle instead of re-execing with stale state.
            if ! remove_temporary_zenity_diagnostic; then
                show_error \
                    'A temporary interface diagnostic could not be removed before starting a new download.'
                return 1
            fi
            # shellcheck disable=SC2310 # Re-exec would discard ownership.
            remove_zenity_capture || return 1
            if [[ -n ${TEMP_DIR} && -d ${TEMP_DIR} ]]; then
                rm -rf -- "${TEMP_DIR}"
            fi
            TEMP_DIR=''
            exec bash "${SCRIPT_PATH}"
        fi
        break
    done

    if ((success_status == 0 || success_status == 1)); then
        # shellcheck disable=SC2310 # Failure retains a safe diagnostic for the warning dialog.
        if ! discard_success_log; then
            show_error_with_log \
                'Cleanup warning' \
                'The download completed, but its private live diagnostic log could not be deleted.'
        fi
    fi

    case ${success_status} in
        0)
            if [[ -z ${success_action} ]] && command -v xdg-open >/dev/null 2>&1; then
                xdg-open "${OUTPUT_DIR}" >/dev/null 2>&1 &
            fi
            ;;
        1) ;;
        5)
            show_error_with_log \
                'Interface error' \
                'The file was saved, but the completion dialog timed out.'
            ;;
        *)
            show_zenity_error 'The file was saved, but Zenity could not display the completion dialog.'
            ;;
    esac
}

# Convert the worker status into a confirmed success dialog or retained failure.
handle_worker_result() {
    local confirmed_path=''

    if ((WORKER_STATUS == 0)); then
        # shellcheck disable=SC2310 # Failure produces a user-facing diagnostic.
        if ! resolve_confirmed_final_path confirmed_path; then
            show_error_with_log \
                'Download failed' \
                'The downloader completed, but the final media file could not be confirmed inside the selected destination folder.'
            exit 1
        fi
        show_success_dialog "${confirmed_path}"
        return 0
    fi

    show_error_with_log \
        'Download failed' \
        "The download failed with status ${WORKER_STATUS}."
    exit "${WORKER_STATUS}"
}

is_supported_gui_platform() (
    local machine='' rpm_arch=''
    grep -Eqx 'ID=(fedora|"fedora")' /etc/os-release || return 1
    grep -Eqx 'VERSION_ID=(45|"45")' /etc/os-release || return 1
    machine=$(uname -m) || return 1
    rpm_arch=$(rpm --eval '%{_arch}') || return 1
    [[ ${machine} == x86_64 && ${rpm_arch} == x86_64 ]]
)

main() {
    trap cleanup EXIT
    trap 'handle_gui_signal 129' HUP
    trap 'handle_gui_signal 130' INT
    trap 'handle_gui_signal 143' TERM

    # shellcheck disable=SC2310 # Refuse before opening any dialog or storing preferences.
    if ! is_supported_gui_platform; then
        gui_stderr 'Error: the GUI requires Fedora 45 x86_64.'
        return 69
    fi
    initialize_gui_environment
    collect_download_request
    prepare_gui_session
    start_download_worker
    if [[ ${ARTE_VIDEO} == true ]]; then
        select_arte_tracks
    fi
    run_progress_dialog
    handle_worker_result

}

main "$@"
