#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : download-video.sh
# Purpose     : Download one complete MKV video or the best native audio track.
# ==============================================================================

set -euo pipefail
# Keep children in our group until setsid and expand /proc inventories even
# when the caller exports monitor or noglob through SHELLOPTS.
# Reopen our private temporary files even with inherited noclobber.
# An inherited export attribute survives assignment, even after set +a.
# Keep the newly entered request local to this shell.
# Turn off shell tracing before reading the private request.
set +amfCx
# An active ignore list can hide even our own procfs entry.
[[ -z ${GLOBIGNORE-} ]] || unset GLOBIGNORE
export -n URL URL_HOST
umask 077

readonly VERSION="2.4.8"
readonly MIN_YT_DLP_VERSION="2026.06.09"
readonly MIN_ARIA2_VERSION="1.37.0"
readonly MIN_DENO_VERSION="2.3.0"
readonly SCRIPT_NAME="${0##*/}"
readonly YTDLP_NO_PLUGINS=1
export YTDLP_NO_PLUGINS
# FFprobe 9.0 leaves part of an open-ended interval uninitialized and can then
# return no packet. This last representable second always reads to the end.
readonly PROBE_INTERVAL_END='9223372036854'
readonly PRIVATE_ARIA2_STAGING_MARKER='.yt-dlp-aria2-owner-v1'
readonly PRIVATE_ARIA2_STAGING_MARKER_VALUE='yt-dlp-aria2-private-staging-v1'
readonly PRIVATE_OUTPUT_IDENTITIES='^owned ([0123456789]+:[0123456789]+) ([0123456789]+:[0123456789]+)$'

VERSION_AT_LEAST=false
VERSION_PARSE_VALID=false
ARIA2_SUPPORTS_NO_NETRC=false
ARIA2_HTTPS_DIRECT_SAFE=true
FINAL_MEDIA_VALIDATION_REASON=''
PROBE_OUTPUT_FILE=''
MEDIA_TAIL_VALIDATION_REASON=''
JS_RUNTIME_AVAILABLE=false
MANAGED_RUNTIME_ATTESTED=false
MANAGED_YTDLP_VERSION=''
MANAGED_DENO_VERSION=''
RESULT_FILE_TMP=''
RESULT_FILE_PARENT=''
RESULT_FILE_PARENT_IDENTITY=''
INTERNAL_PATH_FILE_TMP=''
PATH_RECORD_TMP=''
PATH_RECORD_FD=''
PATH_RECORD_FD_PATH=''
PATH_RECORD_IDENTITY=''
HLS_REMUX_TMP=''
HLS_REMUX_TMP_IDENTITY=''
HLS_REMUX_FD=''
HLS_REMUX_FD_PATH=''
HLS_REMUX_PUBLICATION_PENDING=false
MEDIA_WORKSPACE_HANDOFF_PENDING=false
HLS_SOURCE_TO_CLEAN=''
HLS_SOURCE_TO_CLEAN_IDENTITY=''
YTDLP_BATCH_FILE_TMP=''
YTDLP_BATCH_FILE_IDENTITY=''
YTDLP_BATCH_PARENT_IDENTITY=''
ARTE_ENABLED=false
ARTE_AUDIO_ONLY=false
ARTE_CATALOG=''
ARTE_SELECTION=''
ARTE_PRESET=''
ARTE_NO_SUBTITLES=false
ARTE_EXPECTATION=''
ARTE_SUBTITLE_REFERENCE=''
ARTE_COMPONENT_RECORDS=''
ARTE_MEDIA_VALIDATION_PENDING=false
ARTE_AV_TRANSFER_ACTIVE=false
SINGLE_MEDIA_TRANSFER_ACTIVE=false
PRIVATE_ARIA2_METADATA=''
PRIVATE_ARIA2_METADATA_IDENTITY=''
PRIVATE_ARIA2_METADATA_FD=''
PRIVATE_ARIA2_METADATA_CLEANUP_SAFE=true
PUBLICATION_RECORD_IDENTITY=''
MEDIA_WORKSPACE=''
MEDIA_WORKSPACE_IDENTITY=''
MEDIA_WORKSPACE_FD=''
MEDIA_WORKSPACE_CLEANUP_SAFE=true
MEDIA_RETAINED_PATH=''
MEDIA_RETAINED_IDENTITY=''
MEDIA_RETAINED_PATHS=()
MEDIA_RETAINED_IDENTITIES=()
FINAL_OUTPUT_DIR=''
FINAL_OUTPUT_IDENTITY=''
FINAL_OUTPUT_FD=''
PRIVATE_ARIA2_STAGING=''
PRIVATE_ARIA2_STAGING_IDENTITY=''
PRIVATE_ARIA2_STAGING_FD=''
PRIVATE_ARIA2_PLAN=''
# The active input can switch to the ARTE selection. Cleanup still owns
# the source plan and checks each fixed name against its own identity.
PRIVATE_ARIA2_PLAN_IDENTITY=''
ARTE_PLAN_IDENTITY=''
PRIVATE_ARIA2_COOKIE_JAR=''
PRIVATE_ARIA2_COOKIE_JAR_IDENTITY=''
PRIVATE_ARIA2_INPUT=''
PRIVATE_ARIA2_INPUT_IDENTITY=''
PRIVATE_ARIA2_MANIFEST=''
PRIVATE_ARIA2_MANIFEST_IDENTITY=''
PRIVATE_ARIA2_REPLAY_IDENTITY=''
OUTPUT_LOCK_FD=''
OUTPUT_LOCK_FILE=''
OUTPUT_LOCK_ROOT=''
RESOURCE_LOCK_ROOT=''
RESOURCE_STATE_FILE=''
RESOURCE_STATE_ACTIVE=false
RESOURCE_PREFLIGHT_PENDING=false
RESOURCE_COMPLETED_PATH=''
RESOURCE_LOCK_FDS=()
RESOURCE_LOCK_ROOTS=()
RESOURCE_REGISTRY_OPTIONS=()
DOWNLOAD_WORKER_PID=''
DOWNLOAD_WORKER_START_TIME=''
DOWNLOAD_WORKER_PGID=''
DOWNLOAD_WORKER_PGID_START_TIME=''
DOWNLOAD_SESSION_ID=''
DOWNLOAD_PGID_FILE=''
DOWNLOAD_READY_FILE=''
DOWNLOAD_STATUS=125
DOWNLOAD_WAITED_STATUS=''
DOWNLOAD_FORCE_STOP=false
REQUESTED_EXIT_STATUS=''
SHUTDOWN_REQUESTED=false
DEFERRED_SIGNAL_NAME=''
DEFERRED_SIGNAL_STATUS=''
SIGNAL_REGISTRATION_ACTIVE=false
REGISTRATION_ESCALATION_REQUESTED=false
RUNTIME_ATTESTATION_TMP=''
RUNTIME_ATTESTATION_IDENTITY=''
REUSE_CURRENT_SESSION=${YTDLP_ARIA2_SUPERVISED_SESSION:-false}
case ${REUSE_CURRENT_SESSION} in
    true | false) ;;
    *) REUSE_CURRENT_SESSION=false ;;
esac

# Write one complete diagnostic per argument. Keep SIGPIPE and write failures
# in the writer so status selection and resource cleanup can finish.
engine_stderr() {
    (printf '%s\n' "$@" >&2) || :
}

cleanup() {
    local status=$?

    # Keep the original result and the worker registration protected
    # while disarming EXIT. Never restore default termination in between.
    trap '' HUP INT TERM
    trap - EXIT

    local active_staging_metadata_safe=true
    local active_media_staging_safe=true
    local current_staging_identity=''

    if [[ -n ${DOWNLOAD_WORKER_PID} || -n ${DOWNLOAD_WORKER_PGID} ]]; then
        if declare -F stop_download_worker >/dev/null 2>&1; then
            # A descendant may still be using every private file after a
            # bounded shutdown fails. Preserve state and, after admission, keep
            # this reservation owner alive until the consumers have stopped.
            # shellcheck disable=SC2310 # Failed quiescence selects preservation.
            if ! stop_download_worker; then
                engine_stderr 'Warning: command shutdown could not be confirmed; preserving active temporary files.'
                if [[ ${RESOURCE_STATE_ACTIVE} == true ]]; then
                    # An external tool may close inherited descriptors. Keep
                    # the engine's historical shared lock too: an older engine
                    # cannot understand our active ownership checkpoint.
                    engine_stderr 'Warning: retaining reservation descriptors until consumers stop.'
                    # shellcheck disable=SC2310 # Uncertain presence keeps this owner alive.
                    while ! wait_for_download_exit 10; do :; done
                else
                    exit "${status}"
                fi
            fi
        else
            engine_stderr 'Warning: command shutdown helper is unavailable; preserving active temporary files.'
            exit "${status}"
        fi
    fi
    # A signal can interrupt the handoff immediately after the final worker
    # was reaped. Only that worker's observed success can protect its output.
    if [[ -n ${MEDIA_WORKSPACE} && ${ARTE_AV_TRANSFER_ACTIVE} == true &&
        ${DOWNLOAD_WAITED_STATUS} == 0 ]]; then
        ARTE_MEDIA_VALIDATION_PENDING=true
    elif [[ ${SINGLE_MEDIA_TRANSFER_ACTIVE} == true && ${DOWNLOAD_WAITED_STATUS} == 0 ]]; then
        MEDIA_WORKSPACE_HANDOFF_PENDING=true
    fi
    if [[ ${RESOURCE_STATE_ACTIVE} == true ]]; then
        local -a checkpoint_options=()
        if [[ ${RESOURCE_PREFLIGHT_PENDING} == true ]]; then
            checkpoint_options+=(--preflight-pending)
        fi
        if ! python3 -I -B "${PRIVATE_ARIA2_HELPER}" resource-state --action save \
            --state "${RESOURCE_STATE_FILE}" --registry "${RESOURCE_LOCK_ROOT}" \
            "${RESOURCE_REGISTRY_OPTIONS[@]}" \
            --completed-path "${RESOURCE_COMPLETED_PATH}" "${checkpoint_options[@]}"; then
            engine_stderr 'Warning: resource ownership checkpoint failed. This media may remain reserved in this folder.'
        fi
    fi
    if [[ -n ${DOWNLOAD_PGID_FILE} ]]; then
        rm -f -- "${DOWNLOAD_PGID_FILE}" "${DOWNLOAD_PGID_FILE}.tmp" || true
    fi
    if [[ -n ${DOWNLOAD_READY_FILE} ]]; then
        rm -f -- "${DOWNLOAD_READY_FILE}" "${DOWNLOAD_READY_FILE}.tmp" || true
    fi
    if [[ -n ${RUNTIME_ATTESTATION_TMP} ]]; then
        # A failed first removal can outlive the original directory entry.
        # shellcheck disable=SC2310 # The helper checks identity before each removal.
        if ! remove_recorded_private_aria2_sensitive_file \
            "${RUNTIME_ATTESTATION_TMP}" "${RUNTIME_ATTESTATION_IDENTITY}"; then
            engine_stderr 'Warning: unable to confirm removal of the private runtime attestation.'
        fi
    fi
    if [[ -n ${PATH_RECORD_TMP} ]]; then
        if declare -F remove_owned_path_record_temp >/dev/null 2>&1; then
            # shellcheck disable=SC2310 # Cleanup preserves a changed inode.
            if ! remove_owned_path_record_temp "${PATH_RECORD_TMP}"; then
                if [[ -n ${PRIVATE_ARIA2_METADATA} &&
                    ${PATH_RECORD_TMP%/*} == "${PRIVATE_ARIA2_METADATA}" ]]; then
                    active_staging_metadata_safe=false
                fi
                engine_stderr "Warning: preserving a changed temporary path record: ${PATH_RECORD_TMP}"
            fi
        else
            if [[ -n ${PRIVATE_ARIA2_METADATA} &&
                ${PATH_RECORD_TMP%/*} == "${PRIVATE_ARIA2_METADATA}" ]]; then
                active_staging_metadata_safe=false
            fi
            engine_stderr "Warning: preserving an unverified temporary path record: ${PATH_RECORD_TMP}"
        fi
    fi
    if [[ -n ${PATH_RECORD_FD} ]]; then
        { exec {PATH_RECORD_FD}>&-; } 2>/dev/null || true
    fi
    if [[ -n ${HLS_REMUX_TMP} ]]; then
        if [[ ${HLS_REMUX_PUBLICATION_PENDING} == true ]]; then
            # A signal can interrupt publication before its failure handler.
            preserve_verified_hls_remux
        elif declare -F remove_owned_hls_remux_temp >/dev/null 2>&1; then
            # shellcheck disable=SC2310 # Cleanup preserves a changed inode.
            if ! remove_owned_hls_remux_temp; then
                MEDIA_WORKSPACE_CLEANUP_SAFE=false
            fi
        else
            MEDIA_WORKSPACE_CLEANUP_SAFE=false
            engine_stderr "Warning: preserving an unverified temporary MKV remux: ${HLS_REMUX_TMP}"
        fi
    fi
    if [[ -n ${HLS_REMUX_FD} ]]; then
        close_hls_remux_fd
    fi
    if [[ -n ${YTDLP_BATCH_FILE_TMP} ]]; then
        # shellcheck disable=SC2310 # A replacement must also survive workspace cleanup.
        if ! remove_owned_url_batch; then
            active_staging_metadata_safe=false
            engine_stderr 'Warning: preserving an unverified private URL batch.'
        fi
    fi
    if [[ -n ${PRIVATE_ARIA2_METADATA} &&
        (-e ${PRIVATE_ARIA2_METADATA} || -L ${PRIVATE_ARIA2_METADATA}) ]]; then
        if declare -F remove_active_private_aria2_sensitive_metadata \
            >/dev/null 2>&1; then
            # shellcheck disable=SC2310 # A changed identity is the preserve path.
            if ! remove_active_private_aria2_sensitive_metadata; then
                active_staging_metadata_safe=false
                engine_stderr "Warning: preserving ambiguous private aria2 authentication metadata: ${PRIVATE_ARIA2_METADATA##*/}"
            fi
        fi
        # Identity changes are external state, even under a known basename.
        if [[ ${active_staging_metadata_safe} == true &&
            ${PRIVATE_ARIA2_METADATA_CLEANUP_SAFE} == true ]]; then
            if ! python3 -I -B "${PRIVATE_ARIA2_HELPER}" cleanup-workspace \
                --path "${PRIVATE_ARIA2_METADATA}" \
                --identity "${PRIVATE_ARIA2_METADATA_IDENTITY}"; then
                engine_stderr "Warning: preserving ambiguous private metadata directory: ${PRIVATE_ARIA2_METADATA}"
            fi
        fi
    fi
    if [[ -n ${PRIVATE_ARIA2_STAGING} &&
        (-e ${PRIVATE_ARIA2_STAGING} || -L ${PRIVATE_ARIA2_STAGING}) ]]; then
        # shellcheck disable=SC2310 # Changed or unknown staging is preserved.
        if ! get_path_identity current_staging_identity "${PRIVATE_ARIA2_STAGING}" directory \
            || [[ ${current_staging_identity} != "${PRIVATE_ARIA2_STAGING_IDENTITY}" ]] \
            || ! remove_private_aria2_staging_candidate "${PRIVATE_ARIA2_STAGING}"; then
            active_media_staging_safe=false
            engine_stderr "Warning: preserving ambiguous active private aria2 staging directory: ${PRIVATE_ARIA2_STAGING##*/}"
        fi
    fi
    if [[ -n ${MEDIA_WORKSPACE} && (${ARTE_MEDIA_VALIDATION_PENDING} == true ||
        ${MEDIA_WORKSPACE_HANDOFF_PENDING} == true) ]]; then
        engine_stderr \
            "Warning: preserving local media for inspection: ${MEDIA_WORKSPACE}" \
            'Check the destination for a completed download. These working files will not be resumed or published automatically.'
    elif [[ -n ${MEDIA_WORKSPACE} && ${active_media_staging_safe} == true &&
        ${MEDIA_WORKSPACE_CLEANUP_SAFE} == true ]]; then
        local -a retained_options=()
        local keep_index
        for keep_index in "${!MEDIA_RETAINED_PATHS[@]}"; do
            retained_options+=(--keep "${MEDIA_RETAINED_PATHS[keep_index]}"
                --keep-identity "${MEDIA_RETAINED_IDENTITIES[keep_index]}")
        done
        if [[ -n ${MEDIA_RETAINED_PATH} ]]; then
            retained_options+=(--keep "${MEDIA_RETAINED_PATH}"
                --keep-identity "${MEDIA_RETAINED_IDENTITY}")
        fi
        if ! python3 -I -B "${PRIVATE_ARIA2_HELPER}" cleanup-workspace \
            --path "${MEDIA_WORKSPACE}" --identity "${MEDIA_WORKSPACE_IDENTITY}" \
            "${retained_options[@]}"; then
            engine_stderr "Warning: local media workspace cleanup was incomplete: ${MEDIA_WORKSPACE}"
        fi
    fi
    local resource_fd
    for resource_fd in "${RESOURCE_LOCK_FDS[@]}"; do
        exec {resource_fd}>&- 2>/dev/null || true
    done
    if [[ -n ${OUTPUT_LOCK_FD} ]]; then
        exec {OUTPUT_LOCK_FD}>&- 2>/dev/null || true
    fi
    exit "${status}"
}

request_shutdown() {
    local signal_name=$1
    local exit_status=$2

    # EXIT already owns the result while cleanup is entering its signal mask.
    if [[ ${FUNCNAME[1]-} == cleanup ]]; then
        return 0
    fi

    if [[ ${SIGNAL_REGISTRATION_ACTIVE} == true ]]; then
        # A previous shutdown can outlive its worker into URL batch removal.
        if [[ -z ${DEFERRED_SIGNAL_STATUS} && ${SHUTDOWN_REQUESTED} != true ]]; then
            DEFERRED_SIGNAL_STATUS=${exit_status}
            DEFERRED_SIGNAL_NAME=${signal_name}
        else
            REGISTRATION_ESCALATION_REQUESTED=true
            if [[ -n ${DOWNLOAD_WORKER_PID} || -n ${DOWNLOAD_WORKER_PGID} ]] \
                && declare -F signal_download_worker >/dev/null 2>&1; then
                signal_download_worker KILL
            fi
        fi
        return 0
    fi

    if [[ -n ${DEFERRED_SIGNAL_STATUS} ]]; then
        REQUESTED_EXIT_STATUS=${DEFERRED_SIGNAL_STATUS}
        SHUTDOWN_REQUESTED=true
        DEFERRED_SIGNAL_NAME=''
        DEFERRED_SIGNAL_STATUS=''
        if [[ -n ${DOWNLOAD_WORKER_PID} || -n ${DOWNLOAD_WORKER_PGID} ]] \
            && declare -F signal_download_worker >/dev/null 2>&1; then
            signal_download_worker KILL
            return 0
        fi
        exit "${REQUESTED_EXIT_STATUS}"
    fi

    if [[ ${SHUTDOWN_REQUESTED} == true ]]; then
        if [[ -n ${DOWNLOAD_WORKER_PID} || -n ${DOWNLOAD_WORKER_PGID} ]] \
            && declare -F signal_download_worker >/dev/null 2>&1; then
            signal_download_worker KILL
        fi
        return 0
    fi

    SHUTDOWN_REQUESTED=true
    REQUESTED_EXIT_STATUS=${exit_status}
    if [[ -n ${DOWNLOAD_WORKER_PID} || -n ${DOWNLOAD_WORKER_PGID} ]] \
        && declare -F signal_download_worker >/dev/null 2>&1; then
        signal_download_worker "${signal_name}"
        return 0
    fi

    exit "${exit_status}"
}

begin_signal_registration() {
    REGISTRATION_ESCALATION_REQUESTED=false
    SIGNAL_REGISTRATION_ACTIVE=true
}

finish_signal_registration() {
    local deferred_name=''
    local deferred_status=''

    SIGNAL_REGISTRATION_ACTIVE=false
    deferred_name=${DEFERRED_SIGNAL_NAME}
    deferred_status=${DEFERRED_SIGNAL_STATUS}
    if [[ -n ${deferred_status} ]]; then
        REQUESTED_EXIT_STATUS=${deferred_status}
        SHUTDOWN_REQUESTED=true
    fi
    REGISTRATION_ESCALATION_REQUESTED=false
    DEFERRED_SIGNAL_NAME=''
    DEFERRED_SIGNAL_STATUS=''
    if [[ -n ${deferred_status} ]]; then
        if [[ -n ${DOWNLOAD_WORKER_PID} || -n ${DOWNLOAD_WORKER_PGID} ]] \
            && declare -F signal_download_worker >/dev/null 2>&1; then
            signal_download_worker "${deferred_name}"
            return 0
        fi
        exit "${deferred_status}"
    fi
}

usage() {
    cat <<EOF_USAGE
Usage:
  ${SCRIPT_NAME} [OPTIONS] VIDEO_URL

Options:
  -o, --output-dir DIR       Destination directory.
  -m, --mode MODE            video or audio (default: video).
                             video: complete best-quality video in MKV.
                             audio: best available audio track; preserve the
                                    source codec/container whenever possible.
      --machine-progress     Emit stable YTDLP_PLAN and progress records.
      --tracks-auto         Prefer original audio; complete French subtitles
                             when available for foreign audio, none for French.
      --all-tracks          Select all admissible audio and subtitle tracks.
      --no-subtitles        Select audio automatically without subtitles;
                             can also be combined with --all-tracks.
      --track-catalog FILE  Publish the compatible site's private track list.
      --track-selection FILE Read a private structured track selection.
      --youtube-hls-firefox  For YouTube video mode, use Firefox cookies and
                             web_safari HLS formats before remuxing to MKV.
      --result-file FILE     Write the final media path to FILE.
      --url-file FILE        Read the single URL from a private regular file.
                             This avoids exposing it in the GUI process list.
  -h, --help                 Display this help.
  -V, --version              Display the version.

Examples:
  ${SCRIPT_NAME} 'https://example.com/video'
  ${SCRIPT_NAME} --output-dir "\${HOME}/Videos" 'https://example.com/video'
  ${SCRIPT_NAME} --mode audio --output-dir "\${HOME}/Music" 'https://example.com/video'
EOF_USAGE
}

error() {
    engine_stderr "Error: $*"
}

exit_usage_error() {
    error "$1"
    # shellcheck disable=SC2310 # Only the supplemental usage text is best-effort.
    usage >&2 || :
    exit 2
}

print_human_line() {
    (($# == 1)) || return 2
    if [[ ${MACHINE_PROGRESS:-false} == true ]]; then
        engine_stderr "$1"
    else
        printf '%s\n' "$1"
    fi
}

emit_machine_postprocess() {
    local status=$1
    local processor=$2

    if [[ ${MACHINE_PROGRESS} == true ]]; then
        if [[ ${status} == error ]]; then
            # A failed progress write must not interrupt recovery of verified
            # media or replace the failure already selected by the caller.
            (printf 'YTDLP_POSTPROCESS|error|%s\n' "${processor}") || :
        else
            printf 'YTDLP_POSTPROCESS|%s|%s\n' "${status}" "${processor}"
        fi
    fi
}

normalize_decimal_component() {
    local decimal_output_variable=$1
    local decimal_value=$2

    # Strip all leading zeroes without converting the external decimal string.
    # Bash arithmetic uses fixed-width integers, so conversion must happen only
    # after a caller has proved that the value is representable.
    decimal_value=${decimal_value#"${decimal_value%%[!0]*}"}
    [[ -n ${decimal_value} ]] || decimal_value=0
    printf -v "${decimal_output_variable}" '%s' "${decimal_value}"
}

compare_decimal_components() {
    local decimal_output_variable=$1
    local decimal_left=$2
    local decimal_right=$3
    local decimal_result=0
    local LC_ALL=C

    if ((${#decimal_left} > ${#decimal_right})); then
        decimal_result=1
    elif ((${#decimal_left} < ${#decimal_right})); then
        decimal_result=-1
    elif [[ ${decimal_left} > ${decimal_right} ]]; then
        decimal_result=1
    elif [[ ${decimal_left} < ${decimal_right} ]]; then
        decimal_result=-1
    fi

    printf -v "${decimal_output_variable}" '%d' "${decimal_result}"
}

compare_versions() {
    # Version components are ASCII protocol fields, independent of collation.
    local LC_ALL=C
    local current=$1
    local minimum=$2
    local current_triplet=''
    local current_major=''
    local current_minor=''
    local current_patch=''
    local current_suffix=''
    local current_is_prerelease=false
    local minimum_major=''
    local minimum_minor=''
    local minimum_patch=''
    local major_comparison=0
    local minor_comparison=0
    local patch_comparison=0

    VERSION_AT_LEAST=false
    VERSION_PARSE_VALID=false

    # Installed versions may contain a suffix; the configured minimum below
    # must remain a strict three-component version. Components stay as decimal
    # strings until their mathematical order has been established.
    if [[ ! ${current} =~ ^([0-9]+)\.([0-9]+)\.([0-9]+) ]]; then
        return 0
    fi
    current_triplet=${BASH_REMATCH[0]}
    normalize_decimal_component current_major "${BASH_REMATCH[1]}"
    normalize_decimal_component current_minor "${BASH_REMATCH[2]}"
    normalize_decimal_component current_patch "${BASH_REMATCH[3]}"
    current_suffix=${current#"${current_triplet}"}
    # Match the release label in ASCII regardless of nocasematch. A build
    # suffix can follow a prerelease label without making it stable.
    if [[ ${current_suffix,,} =~ ^-(alpha|beta|pre|preview|rc)([.0-9+-]|$) ]]; then
        current_is_prerelease=true
    fi

    if [[ ! ${minimum} =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]]; then
        return 0
    fi
    normalize_decimal_component minimum_major "${BASH_REMATCH[1]}"
    normalize_decimal_component minimum_minor "${BASH_REMATCH[2]}"
    normalize_decimal_component minimum_patch "${BASH_REMATCH[3]}"
    VERSION_PARSE_VALID=true

    compare_decimal_components major_comparison "${current_major}" "${minimum_major}"
    compare_decimal_components minor_comparison "${current_minor}" "${minimum_minor}"
    compare_decimal_components patch_comparison "${current_patch}" "${minimum_patch}"

    if [[ ${current_is_prerelease} == true ]] \
        && ((major_comparison == 0 && minor_comparison == 0 && patch_comparison == 0)); then
        return 0
    fi

    if ((major_comparison > 0 || (major_comparison == 0 && minor_comparison > 0) || (\
        major_comparison == 0 && minor_comparison == 0 && patch_comparison >= 0))); then
        VERSION_AT_LEAST=true
    fi
}

check_ytdlp_version() {
    local yt_dlp_version=$1

    compare_versions "${yt_dlp_version}" "${MIN_YT_DLP_VERSION}"
    if [[ ${VERSION_PARSE_VALID} != true ]]; then
        error "unable to parse the yt-dlp version: ${yt_dlp_version:-unknown}."
        return 1
    fi
    if [[ ${VERSION_AT_LEAST} != true ]]; then
        error "yt-dlp ${MIN_YT_DLP_VERSION} or later is required; found ${yt_dlp_version}."
        return 1
    fi
}

check_deno_version() {
    local deno_version=$1

    JS_RUNTIME_AVAILABLE=false
    if [[ -n ${deno_version} ]]; then
        compare_versions "${deno_version}" "${MIN_DENO_VERSION}"
        if [[ ${VERSION_PARSE_VALID} == true && ${VERSION_AT_LEAST} == true ]]; then
            JS_RUNTIME_AVAILABLE=true
        fi
    fi
    if [[ ${IS_YOUTUBE_URL} == true && ${JS_RUNTIME_AVAILABLE} != true ]]; then
        error "Deno ${MIN_DENO_VERSION} or later is required for YouTube extraction."
        return 1
    fi
}

check_ytdlp_runtime() {
    local yt_dlp_version=''

    if ! yt_dlp_version=$(LC_ALL=C "${YTDLP_BIN}" \
        --ignore-config --no-plugin-dirs --no-update --version 2>/dev/null); then
        error 'unable to determine the yt-dlp version.'
        return 1
    fi
    check_ytdlp_version "${yt_dlp_version%%$'\n'*}"
}

check_deno_runtime() {
    local deno_name=''
    local deno_version=''
    local deno_output=''
    local _=''

    if [[ -n ${DENO_BIN:-} && -x ${DENO_BIN} ]] \
        && deno_output=$(LC_ALL=C "${DENO_BIN}" --version 2>/dev/null); then
        IFS=' ' read -r deno_name deno_version _ <<<"${deno_output%%$'\n'*}"
        if [[ ${deno_name} != deno ]]; then
            deno_version=''
        fi
    fi
    check_deno_version "${deno_version}"
}

check_ytdlp_capabilities() {
    local LC_ALL=C
    local required_option line
    local column=-1 help_bytes=0
    local help_status=0
    local -A available=()
    local yt_dlp_help

    if ! yt_dlp_help=$(LC_ALL=C "${YTDLP_BIN}" \
        --ignore-config --no-plugin-dirs --no-update --help 2>&1); then
        error 'unable to inspect yt-dlp capabilities.'
        return 1
    fi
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
    done <<<"${yt_dlp_help}" || return 1
    # The here-string appends one LF. A short scan can hide a later option
    # column and make indented examples look like supported switches.
    if ((help_status != 1 || help_bytes != ${#yt_dlp_help} + 1)); then
        error 'incomplete yt-dlp capability listing.'
        return 1
    fi
    for required_option in \
        --cookies-from-browser \
        --extractor-args \
        --print \
        --progress-template \
        --progress-delta \
        --print-to-file \
        --parse-metadata \
        --cookies \
        --dump-single-json \
        --load-info-json \
        --no-clean-info-json \
        --skip-download \
        --ffmpeg-location \
        --fixup \
        --no-warnings \
        --batch-file \
        --socket-timeout \
        --retries \
        --fragment-retries \
        --abort-on-unavailable-fragments \
        --ignore-config \
        --no-plugin-dirs \
        --extractor-retries \
        --retry-sleep \
        --no-playlist \
        --no-overwrites \
        --no-post-overwrites \
        --break-match-filters \
        --embed-metadata \
        --output \
        --continue \
        --downloader \
        --concurrent-fragments \
        --format \
        --merge-output-format \
        --remux-video \
        --extract-audio \
        --audio-format \
        --audio-quality \
        --newline \
        --progress \
        --color \
        --no-update; do
        if [[ -z ${available[${required_option}]+present} ]]; then
            error "this yt-dlp build does not support ${required_option}."
            return 1
        fi
    done
    if [[ ${JS_RUNTIME_AVAILABLE} == true ]]; then
        required_option='--js-runtimes'
        if [[ -z ${available[${required_option}]+present} ]]; then
            error "this yt-dlp build does not support ${required_option}."
            return 1
        fi
    fi
    if [[ ${ARTE_ENABLED} == true ]]; then
        for required_option in \
            --audio-multistreams --write-subs --no-write-subs \
            --no-write-auto-subs --keep-fragments \
            --sub-format --sub-langs --convert-subs --postprocessor-args \
            --no-embed-metadata --no-embed-subs --keep-video; do
            if [[ -z ${available[${required_option}]+present} ]]; then
                error "this yt-dlp build does not support ${required_option}."
                return 1
            fi
        done
    fi
}

check_aria2_runtime() {
    local aria2_version
    local aria2_version_line
    local aria2_version_output

    if ! aria2_version_output=$(LC_ALL=C aria2c --version 2>/dev/null); then
        error 'unable to determine the aria2c version.'
        return 1
    fi
    aria2_version_line=${aria2_version_output}
    aria2_version_line=${aria2_version_line%%$'\n'*}
    if [[ ! ${aria2_version_line} =~ ^aria2[[:space:]]+version[[:space:]]+([^[:space:]]+) ]]; then
        error "unable to parse the aria2c version: ${aria2_version_line:-unknown}."
        return 1
    fi
    aria2_version=${BASH_REMATCH[1]}
    compare_versions "${aria2_version}" "${MIN_ARIA2_VERSION}"
    if [[ ${VERSION_PARSE_VALID} != true ]]; then
        error "unable to parse the aria2c version: ${aria2_version}."
        return 1
    fi
    if [[ ${VERSION_AT_LEAST} != true ]]; then
        error "aria2c ${MIN_ARIA2_VERSION} or later is required; found ${aria2_version}."
        return 1
    fi

    # aria2 1.37.x with GnuTLS predates upstream Extended Key Usage
    # certificate validation hardening. Keep the application functional by
    # routing HTTPS through yt-dlp's native transport on affected builds.
    ARIA2_HTTPS_DIRECT_SAFE=true
    compare_versions "${aria2_version}" '1.38.0'
    if [[ ${VERSION_PARSE_VALID} == true && ${VERSION_AT_LEAST} != true &&
        ${aria2_version_output} == *GnuTLS/* ]]; then
        ARIA2_HTTPS_DIRECT_SAFE=false
    fi
}

check_aria2_capabilities() {
    local aria2_help
    local required_option
    local required_status
    local netrc_status=0

    if ! aria2_help=$(LC_ALL=C aria2c --help=#all 2>&1); then
        error 'unable to inspect aria2c capabilities.'
        return 1
    fi
    for required_option in \
        --file-allocation \
        --no-conf \
        --input-file \
        --dir \
        --load-cookies \
        --allow-overwrite \
        --max-concurrent-downloads \
        --auto-file-renaming \
        --enable-color \
        --truncate-console-readout \
        --summary-interval \
        --show-console-readout \
        --stderr; do
        # A failed redirection is not grep's own no-match verdict.
        required_status=0
        {
            LC_ALL=C grep -Eq -- \
                "^[[:space:]]*(-[^,[:space:]]+,[[:space:]]+)?${required_option}([=[:space:]]|\[|$)" \
                || required_status=$?
        } <<<"${aria2_help}" || required_status=2
        case ${required_status} in
            0) continue ;;
            1) error "this aria2c build does not support ${required_option}." ;;
            *) error "unable to inspect the aria2c ${required_option} capability." ;;
        esac
        return 1
    done

    ARIA2_SUPPORTS_NO_NETRC=false
    # Only grep's own no-match status means an optional feature is absent.
    # A failed here-string can also return 1 before grep ever runs.
    {
        LC_ALL=C grep -Eq -- \
            '^[[:space:]]*(-[^,[:space:]]+,[[:space:]]+)?--no-netrc([=[:space:]]|\[|$)' \
            || netrc_status=$?
    } <<<"${aria2_help}" || netrc_status=2
    case ${netrc_status} in
        0) ARIA2_SUPPORTS_NO_NETRC=true ;;
        1) ;;
        *)
            error 'unable to inspect the aria2c --no-netrc capability.'
            return 1
            ;;
    esac
}

check_setsid_capabilities() {
    local setsid_help
    local setsid_status=2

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
            error 'this version of setsid does not support --wait.'
        else
            error 'unable to inspect setsid capabilities.'
        fi
        return 1
    fi
}

check_env_capabilities() {
    if ! LC_ALL=C env \
        --ignore-signal=HUP \
        --ignore-signal=INT \
        --ignore-signal=TERM \
        bash -c 'exit 0' </dev/null >/dev/null 2>&1; then
        error 'this version of env does not support --ignore-signal.'
        return 1
    fi
    if ! LC_ALL=C env \
        --default-signal=HUP \
        --default-signal=INT \
        --default-signal=TERM \
        bash -c 'exit 0' </dev/null >/dev/null 2>&1; then
        error 'this version of env does not support --default-signal.'
        return 1
    fi
}

check_runtime_compatibility() {
    if [[ ${MANAGED_RUNTIME_ATTESTED} == true ]]; then
        check_ytdlp_version "${MANAGED_YTDLP_VERSION}"
        check_deno_version "${MANAGED_DENO_VERSION}"
    else
        check_ytdlp_runtime
        check_deno_runtime
        check_ytdlp_capabilities
    fi
    check_aria2_runtime
    check_aria2_capabilities
}

# Consume the private capture only after successful supervised preparation.
# Count complete records in bytes: read skips NUL and fails on a missing LF.
parse_managed_runtime_attestation() {
    local LC_ALL=C
    local capture=$1 size='' line='' bytes=0
    local read_status=0
    local yt_path yt_version deno_version root
    local -a fields=()

    if [[ -f ${capture} && ! -L ${capture} ]]; then
        {
            # Measure the same open capture that supplies the records.
            if size=$(stat -Lc '%s' -- /proc/self/fd/0) \
                && [[ ${size} =~ ^[0-9]{1,5}$ ]] && ((size < 65536)); then
                while :; do
                    IFS= read -r line || {
                        read_status=$?
                        break
                    }
                    fields+=("${line}")
                    bytes=$((bytes + ${#line} + 1))
                    if ((${#fields[@]} > 5)); then
                        break
                    fi
                done
            fi
        } 2>/dev/null <"${capture}" || return 1
    fi
    if ((read_status != 1 || ${#fields[@]} != 5)) || ! test "${bytes}" = "${size}"; then
        error 'the managed runtime attestation is malformed or unsupported.'
        return 1
    fi

    # Rebuild the five fields literally, even under inherited nocasematch.
    # Only the first '=' separates the key from a path.
    yt_path=${fields[1]#*=}
    yt_version=${fields[2]#*=}
    deno_version=${fields[4]#*=}
    root=${yt_path%"/yt-dlp/${yt_version}/yt-dlp_linux"}
    if [[ ${root} != /* || ${root} == *$'\r'* ]] \
        || [[ ! ${yt_version} =~ ^[0-9]{4}\.[0-9]{2}\.[0-9]{2}([.][0-9]{6})?$ ]] \
        || [[ ! ${deno_version} =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] \
        || ! test "${fields[0]}" = 'runtime-contract=1' \
        || ! test "${fields[1]}" = "yt-dlp-path=${root}/yt-dlp/${yt_version}/yt-dlp_linux" \
        || ! test "${fields[2]}" = "yt-dlp-version=${yt_version}" \
        || ! test "${fields[3]}" = "deno-path=${root}/deno/${deno_version}/deno" \
        || ! test "${fields[4]}" = "deno-version=${deno_version}"; then
        error 'the managed runtime attestation is malformed or unsupported.'
        return 1
    fi
    YTDLP_BIN=${yt_path}
    MANAGED_YTDLP_VERSION=${yt_version}
    DENO_BIN=${fields[3]#*=}
    MANAGED_DENO_VERSION=${deno_version}
    MANAGED_RUNTIME_ATTESTED=true
}

require_value() {
    local option_name=$1
    local option_value=${2-}

    if [[ -z ${option_value} ]]; then
        error "option ${option_name} requires a value."
        exit 2
    fi
}

resolve_lock_root() {
    local output_variable=${1:-OUTPUT_LOCK_ROOT}
    local prefer_runtime=${2:-true}
    local candidate=''
    local -a root_options=()

    if [[ ${prefer_runtime} != true ]]; then
        root_options+=(--no-runtime)
    fi
    # The shared Python allocator verifies the actual local filesystem and
    # owner-only access before any URL, cookie or subprocess temporary is written.
    # shellcheck disable=SC2310 # Capture checks both pipeline statuses.
    capture_aria2_reply candidate private-root "${root_options[@]}" || {
        preserve_validation_interrupt "$?"
        error 'no safe local private directory is available for download metadata.'
        return 73
    }
    [[ ${candidate} == /* && -d ${candidate} && ! -L ${candidate} ]] || return 73
    printf -v "${output_variable}" '%s' "${candidate}"
}

resolve_coordination_roots() {
    local candidates='' root
    local diagnostic='unable to authenticate every historical coordination directory; refusing admission.'
    # One root can be valid after alias deduplication. Require the final
    # delimiter and a separate end marker before trusting a short read.
    # shellcheck disable=SC2310 # Capture checks both pipeline statuses.
    capture_aria2_reply candidates coordination-roots || {
        preserve_validation_interrupt "$?"
        error "${diagnostic}"
        return 73
    }
    if ! mapfile -t RESOURCE_LOCK_ROOTS <<<"${candidates}"$'\n.' \
        || ((${#RESOURCE_LOCK_ROOTS[@]} < 2)) \
        || [[ ${RESOURCE_LOCK_ROOTS[-1]} != . ]]; then
        error "${diagnostic}"
        return 73
    fi
    unset 'RESOURCE_LOCK_ROOTS[-1]'
    RESOURCE_REGISTRY_OPTIONS=()
    for root in "${RESOURCE_LOCK_ROOTS[@]}"; do
        if [[ ${root} != /* || ! -d ${root} || -L ${root} ]]; then
            error "${diagnostic}"
            return 73
        fi
        RESOURCE_REGISTRY_OPTIONS+=(--registry "${root}")
    done
    RESOURCE_LOCK_ROOT=${RESOURCE_LOCK_ROOTS[0]}
    RESOURCE_REGISTRY_OPTIONS=("${RESOURCE_REGISTRY_OPTIONS[@]:2}")
}

acquire_output_lock() {
    local output_dir=$1
    local lock_key
    local destination_lock_root=''
    local lock_file lock_fd status=0 opened_identity visible_identity
    local prefer_runtime_metadata=true

    # yt-dlp expands environment names in batch, cookie and JSON paths.
    # Keep these raw paths literal without changing any coordination root.
    if [[ ${XDG_RUNTIME_DIR-} == *'$'* ]]; then
        prefer_runtime_metadata=false
    fi
    # shellcheck disable=SC2310 # Failure is converted to a lock setup status.
    if ! resolve_lock_root OUTPUT_LOCK_ROOT "${prefer_runtime_metadata}" || [[ -z ${OUTPUT_LOCK_ROOT} ]]; then
        error 'unable to resolve the download-lock directory.'
        return 73
    fi

    # Old engines can choose either UID root after a temporary-storage failure.
    # Hold both historical inodes, without serializing independent new families.
    # shellcheck disable=SC2310 # Failure is converted to a lock setup status.
    if ! resolve_coordination_roots; then
        return 73
    fi

    if ! lock_key=$(printf '%s\0' "${output_dir}" | sha256sum); then
        error 'unable to derive the destination lock identifier.'
        return 73
    fi
    lock_key=${lock_key%% *}
    if [[ ! ${lock_key} =~ ^[[:xdigit:]]{64}$ ]]; then
        error 'invalid destination lock identifier.'
        return 73
    fi

    for destination_lock_root in "${RESOURCE_LOCK_ROOTS[@]}"; do
        lock_file="${destination_lock_root}/${lock_key}.lock"
        if [[ -L ${lock_file} || (-e ${lock_file} && ! -f ${lock_file}) ]]; then
            error 'the destination lock exists but is not a regular file.'
            return 73
        fi
        begin_signal_registration
        if ! exec {lock_fd}>>"${lock_file}"; then
            finish_signal_registration
            error 'unable to open the destination lock.'
            return 73
        fi
        if [[ -z ${OUTPUT_LOCK_FD} ]]; then
            OUTPUT_LOCK_FD=${lock_fd}
            # shellcheck disable=SC2034 # Sourced coordination fixtures inspect the primary historical inode.
            OUTPUT_LOCK_FILE=${lock_file}
        else
            RESOURCE_LOCK_FDS+=("${lock_fd}")
        fi
        if ! opened_identity=$(LC_ALL=C stat -Lc '%d:%i:%u' -- "/proc/${BASHPID}/fd/${lock_fd}") \
            || ! visible_identity=$(LC_ALL=C stat -c '%d:%i:%u' -- "${lock_file}") \
            || [[ ${opened_identity} != "${visible_identity}" || ${opened_identity##*:} != "${EUID}" ]] \
            || ! chmod -- 600 "${lock_file}"; then
            finish_signal_registration
            error 'unable to authenticate the destination lock.'
            return 73
        fi
        flock --shared --nonblock --conflict-exit-code 75 "${lock_fd}" || status=$?
        finish_signal_registration
        if ((status == 75)); then
            error "another download is already using the destination directory: ${output_dir}"
            return 75
        elif ((status != 0)); then
            error 'unable to acquire the destination lock safely.'
            return 73
        fi
    done

    return 0
}

# The caller supplies a local variable name, the helper action and its argv.
# Read bytes before command substitution can discard NUL or trailing newlines.
capture_aria2_reply() {
    (($# >= 2)) || return 2
    local reply_variable=$1
    shift
    local reply_bytes='' line_terminated
    case $1 in
        resource-plan | build) line_terminated=false ;;
        private-root | coordination-roots | classify | check-native-final | media-local-safe) line_terminated=true ;;
        *) return 2 ;;
    esac
    local -a statuses=()
    reply_bytes=$(
        set -o pipefail
        {
            python3 -I -B "${PRIVATE_ARIA2_HELPER}" "$@" || exit $?
            # Only the helper can report an existing destination with status 1.
            printf '.' || exit 65
        } | (
            # Normal EOF leaves a short unterminated record. Success means
            # NUL or the byte limit, both invalid before Bash can discard NUL.
            if IFS= LC_ALL=C read -r -d '' -n 65536 reply_bytes; then
                exit 65
            elif (($? != 1)); then
                exit 65
            fi
            printf '%s' "${reply_bytes}" || exit 65
        ) || {
            statuses=("${PIPESTATUS[@]}")
            # A malformed response must not hide an explicit helper error.
            # A rejecting reader can itself break the producer's pipe.
            if ((statuses[0] != 0 && (statuses[0] != 141 || statuses[1] == 0))); then
                exit "${statuses[0]}"
            fi
            exit 65
        }
    ) || return $?
    # Keep the producer's own final dot for the receipt parser. For other
    # actions remove exactly one LF, leaving any extra record visible.
    [[ ${reply_bytes} == *. ]] || return 65
    reply_bytes=${reply_bytes%.}
    if [[ ${line_terminated} == true ]]; then
        [[ ${reply_bytes} == *$'\n' ]] || return 65
        reply_bytes=${reply_bytes%$'\n'}
    fi
    if [[ $1 == media-local-safe ]]; then
        [[ ${reply_bytes} == local || ${reply_bytes} == workspace ]] || return 65
    elif [[ $1 == private-root ]]; then
        [[ ${reply_bytes} == /* && ${reply_bytes} != *$'\n'* && ${reply_bytes} != *$'\r'* ]] || return 65
    fi
    printf -v "${reply_variable}" '%s' "${reply_bytes}"
}

read_native_output_template() {
    local output_variable=$1 frame=''
    local -a profile_options=()
    [[ ${YOUTUBE_HLS_FIREFOX} != true ]] || profile_options+=(--hls)
    # shellcheck disable=SC2310 # Preserve the helper status on refusal.
    capture_aria2_reply frame check-native-final \
        --plan "${PRIVATE_ARIA2_PLAN}" --output-dir "${OUTPUT_DIR}" \
        --final-output-dir "${FINAL_OUTPUT_DIR}" \
        --final-output-identity "${FINAL_OUTPUT_IDENTITY}" --mode "${MODE}" \
        --ownership "${RESOURCE_STATE_FILE}" "${profile_options[@]}" || return $?
    [[ ${frame} == /* ]] || return 65
    [[ ${frame} != */ && ${frame} != *$'\n'* && ${frame} != *$'\r'* ]] || return 65
    printf -v "${output_variable}" '%s' "${frame}"
}

acquire_resource_reservations() {
    local reservation_keys='' record lock_mode lock_key resource_fd lock_path registry
    local reservation_error='unable to acquire the media resource reservation safely.'
    local pending_state="${PRIVATE_ARIA2_METADATA}/resources.json"
    local state_identity='' replay_identity=''
    local replay_output_template=''
    local opened_identity visible_identity status=0
    local -a profile_options=() records=()
    [[ ${YOUTUBE_HLS_FIREFOX} != true ]] || profile_options+=(--hls)
    begin_signal_registration
    # shellcheck disable=SC2310 # Finish registration before propagating failure.
    capture_aria2_reply reservation_keys resource-plan \
        --plan "${PRIVATE_ARIA2_PLAN}" --state "${pending_state}" \
        --url-file "${YTDLP_BATCH_FILE_TMP}" --mode "${MODE}" \
        --output-dir "${OUTPUT_DIR}" --final-output-dir "${FINAL_OUTPUT_DIR}" \
        --final-output-identity "${FINAL_OUTPUT_IDENTITY}" "${profile_options[@]}" --with-identities || status=$?
    if ((status != 0)); then
        finish_signal_registration
        return "${status}"
    fi
    # Only the producer can identify its exclusive creations. A later stat
    # confirms that receipt, never grants ownership of a different file.
    if [[ ${reservation_keys} == *$'\n.' && ${reservation_keys%%$'\n'*} =~ ${PRIVATE_OUTPUT_IDENTITIES} ]]; then
        state_identity=${BASH_REMATCH[1]}
        PRIVATE_ARIA2_REPLAY_IDENTITY=${BASH_REMATCH[2]}
    else
        finish_signal_registration
        error "${reservation_error}"
        return 65
    fi
    # shellcheck disable=SC2310 # Refuse either missing or replaced planner output.
    if ! get_path_identity visible_identity "${pending_state}" regular-file \
        || [[ ${visible_identity} != "${state_identity}" ]] \
        || ! get_path_identity replay_identity "${PRIVATE_ARIA2_METADATA}/transfer-plan.json" regular-file \
        || [[ ${replay_identity} != "${PRIVATE_ARIA2_REPLAY_IDENTITY}" ]]; then
        PRIVATE_ARIA2_METADATA_CLEANUP_SAFE=false
        finish_signal_registration
        error 'unable to authenticate the private transfer plan or replay.'
        return 73
    fi
    RESOURCE_STATE_FILE=${pending_state}
    finish_signal_registration
    reservation_keys=${reservation_keys#*$'\n'}
    # Frame the nonempty list once. A failed read in either registry
    # must never look like the end of a successfully consumed plan.
    if ! mapfile -t records <<<"${reservation_keys}"; then
        error "${reservation_error}"
        return 73
    fi
    if ((${#records[@]} < 2)) || [[ ${records[-1]} != . ]]; then
        error "${reservation_error}"
        return 65
    fi
    unset 'records[-1]'
    if ((${#RESOURCE_LOCK_ROOTS[@]} == 0)); then
        error "${reservation_error}"
        return 73
    fi
    for registry in "${RESOURCE_LOCK_ROOTS[@]}"; do
        for record in "${records[@]}"; do
            if ! read -r lock_mode lock_key <<<"${record}"; then
                error "${reservation_error}"
                return 73
            fi
            if [[ ${lock_mode} != shared && ${lock_mode} != exclusive ]] \
                || [[ ! ${lock_key} =~ ^[0123456789abcdef]{64}$ ]]; then
                error "${reservation_error}"
                return 65
            fi
            lock_path="${registry}/resource-${lock_key}.lock"
            if [[ -L ${lock_path} || (-e ${lock_path} && ! -f ${lock_path}) ]]; then
                error "${reservation_error}"
                return 73
            fi
            begin_signal_registration
            if ! exec {resource_fd}>>"${lock_path}"; then
                finish_signal_registration
                return 73
            fi
            RESOURCE_LOCK_FDS+=("${resource_fd}")
            if ! opened_identity=$(LC_ALL=C stat -Lc '%d:%i:%u' -- "/proc/${BASHPID}/fd/${resource_fd}") \
                || ! visible_identity=$(LC_ALL=C stat -c '%d:%i:%u' -- "${lock_path}") \
                || [[ ${opened_identity} != "${visible_identity}" || ${opened_identity##*:} != "${EUID}" ]]; then
                finish_signal_registration
                error "${reservation_error}"
                return 73
            fi
            status=0
            flock "--${lock_mode}" --nonblock --conflict-exit-code 75 "${resource_fd}" || status=$?
            if ((status != 0)); then
                finish_signal_registration
                if ((status == 75)); then
                    error 'media resources are currently reserved by another download; retry after it finishes.'
                    return 75
                fi
                error "${reservation_error}"
                return 73
            fi
            finish_signal_registration
        done
    done
    begin_signal_registration
    # Register cleanup before the helper can publish an active checkpoint.
    # Its transaction identity makes cleanup a no-op if admission never commits
    # or was refused; a signal after commit must not strand an active record.
    RESOURCE_PREFLIGHT_PENDING=true
    RESOURCE_STATE_ACTIVE=true
    python3 -I -B "${PRIVATE_ARIA2_HELPER}" resource-state --action admit \
        --state "${RESOURCE_STATE_FILE}" --registry "${RESOURCE_LOCK_ROOT}" \
        "${RESOURCE_REGISTRY_OPTIONS[@]}" || status=$?
    finish_signal_registration
    if ((status == 1)); then
        error 'media destination already exists or contains an ambiguous input; preserving it.'
    fi
    if ((status == 0)); then
        # Loading an info JSON can transform its title again (notably for live
        # media). Bind direct replay as well as native transfer to the admitted
        # basename, before any media command can write outside its family.
        # shellcheck disable=SC2310 # Propagate the checked helper or framing failure before replay.
        read_native_output_template replay_output_template || return $?
        YT_DLP_OPTIONS+=(--output "${replay_output_template}")
    fi
    return "${status}"
}

# Status 2 distinguishes a verified change of generation. It can release
# an old wait record but never gives authority to signal the new occupant.
process_is_running() {
    local pid=$1
    local expected_start=${2-}
    local -a stat_record=() fields=()

    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 1
    # A refused probe can still leave a readable current or recycled PID.
    if ! kill -0 -- "${pid}" 2>/dev/null && [[ ! -d /proc/${pid} ]]; then
        # shellcheck disable=SC2310 # Uncertainty must retain the worker.
        process_directory_is_absent "/proc/${pid}" || return 0
        return 1
    fi

    if [[ -r /proc/${pid}/stat ]]; then
        # Linux comm may contain LF. Read the entire NUL-free stat record before splitting.
        if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
            || [[ ${stat_record[0]-} != *$'\n' ]]; then
            return 0
        fi
        IFS=' ' read -r -a fields <<<"${stat_record[0]##*) }" || return 0
        [[ ${fields[19]-} =~ ^[1-9][0-9]*$ ]] || return 0
        if [[ -n ${expected_start} && ${fields[19]} != "${expected_start}" ]]; then
            [[ ${expected_start} =~ ^[1-9][0-9]*$ && ${stat_record[0]} == "${pid} ("*") "* ]] || return 0
            return 2
        fi
        [[ ${fields[0]} != Z && ${fields[0]} != X ]] || return 1
        return 0
    fi

    return 0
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

    # A negative kill target is trusted only after proving the complete Linux
    # session-leader identity that was adopted from the current worker tree.
    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 1
    [[ -r /proc/${pid}/stat ]] || return 1
    if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${stat_record[0]-} != *$'\n' ]]; then
        return 1
    fi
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

process_is_direct_child_of() {
    (($# == 4)) || return 2
    local pid=$1
    local expected_parent=$2
    local output_variable=$3
    local allow_zombie=$4
    local -a stat_record=()
    local process_state=''
    local process_parent=''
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

    [[ ${process_state} != X ]] || return 1
    if [[ ${allow_zombie} != true && ${process_state} == Z ]]; then
        return 1
    fi
    [[ ${process_parent} == "${expected_parent}" ]] || return 1
    [[ ${process_start_time} =~ ^[1-9][0-9]*$ ]] || return 1
    printf -v "${output_variable}" '%s' "${process_start_time}" || return 1
    return 0
}

download_worker_is_current() {
    local allow_zombie=$1
    local current_start_time=''

    [[ -n ${DOWNLOAD_WORKER_PID} && -n ${DOWNLOAD_WORKER_START_TIME} ]] \
        || return 1
    # shellcheck disable=SC2310 # Failure revokes direct-child authority.
    process_is_direct_child_of \
        "${DOWNLOAD_WORKER_PID}" "${BASHPID}" \
        current_start_time "${allow_zombie}" || return 1
    [[ ${current_start_time} == "${DOWNLOAD_WORKER_START_TIME}" ]]
}

download_group_is_current() {
    local current_start_time=''

    [[ -n ${DOWNLOAD_WORKER_PGID} &&
        -n ${DOWNLOAD_WORKER_PGID_START_TIME} ]] || return 1
    # shellcheck disable=SC2310 # Failure revokes process-group authority.
    process_is_session_group_leader \
        "${DOWNLOAD_WORKER_PGID}" '' current_start_time true || return 1
    [[ ${current_start_time} == "${DOWNLOAD_WORKER_PGID_START_TIME}" ]]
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

download_group_has_live_member() {
    local process_path=''
    local -a process_stat=()
    local observation members='' previous_members='' inventory_self_seen=false
    local -a process_fields=()

    local session_id=${DOWNLOAD_SESSION_ID:-${DOWNLOAD_WORKER_PGID}}
    [[ -n ${session_id} ]] || return 1
    # A member may fork after glob expansion and become a zombie before its
    # stat is read. Only two unchanged, complete quiescent inventories suffice.
    for observation in 1 2; do
        members=''
        inventory_self_seen=false
        for process_path in /proc/[1-9]*/stat; do
            if [[ ${process_path} == /proc/"${BASHPID}"/stat ]]; then
                inventory_self_seen=true
                continue
            fi
            if ! { mapfile -d '' -n 1 process_stat <"${process_path}"; } 2>/dev/null \
                || [[ ${process_stat[0]-} != *$'\n' ]]; then
                [[ ! -d ${process_path%/stat} ]] || return 0
                # shellcheck disable=SC2310 # An uncertain lookup vetoes cleanup.
                process_directory_is_absent "${process_path%/stat}" || return 0
                continue
            fi
            process_fields=()
            IFS=' ' read -r -a process_fields <<<"${process_stat[0]##*) }" || return 0
            ((${#process_fields[@]} > 19)) || return 0
            [[ ${process_fields[3]} =~ ^(0|[123456789][0123456789]*)$ ]] || return 0
            [[ ${process_fields[3]} == "${session_id}" ]] || continue
            [[ ${process_fields[19]} =~ ^[0123456789]+$ ]] || return 0
            [[ ${process_fields[0]} == Z || ${process_fields[0]} == X ]] || return 0
            # shellcheck disable=SC2310 # Any live task or uncertain read vetoes cleanup.
            process_threads_are_quiescent "${process_stat[0]%% *}" "${process_fields[19]}" || return 0
            members+="${process_path}:${process_fields[19]} "
        done
        [[ ${inventory_self_seen} == true ]] || return 0
        if [[ ${observation} == 2 && ${members} != "${previous_members}" ]]; then
            return 0
        fi
        previous_members=${members}
    done
    return 1
}

download_group_is_absent() {
    [[ ${DOWNLOAD_WORKER_PGID} =~ ^[1-9][0-9]*$ ]] || return 1

    # ESRCH allows empty inventories but does not prove session exit.
    # EPERM or incomplete observation preserves state. Signal zero grants no
    # authority to send a real signal to this possibly recycled group.
    python3 -I -B - "${DOWNLOAD_WORKER_PGID}" <<'PY_GROUP_ABSENT'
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
PY_GROUP_ABSENT
}

get_path_identity() {
    local identity_output_variable=$1
    local path=$2
    local path_kind=$3
    local identity=''

    case ${path_kind} in
        directory)
            [[ ! -L ${path} && -d ${path} ]] || return 1
            ;;
        regular-file)
            [[ ! -L ${path} && -f ${path} ]] || return 1
            ;;
        *)
            return 2
            ;;
    esac

    identity=$(LC_ALL=C stat -c '%d:%i' -- "${path}" 2>/dev/null) || return 1
    [[ ${identity} =~ ^[0123456789]+:[0123456789]+$ ]] || return 1
    printf -v "${identity_output_variable}" '%s' "${identity}"
}

open_private_path_record() {
    local record_path=$1
    local opened_identity=''

    # shellcheck disable=SC2310 # Failure rejects an unauthenticated record.
    get_path_identity PATH_RECORD_IDENTITY "${record_path}" regular-file \
        || return 1
    exec {PATH_RECORD_FD}<>"${record_path}" || return 1
    PATH_RECORD_FD_PATH="/proc/${BASHPID}/fd/${PATH_RECORD_FD}"
    opened_identity=$(LC_ALL=C stat -Lc '%d:%i' -- "${PATH_RECORD_FD_PATH}" 2>/dev/null) \
        || return 1
    [[ ${opened_identity} == "${PATH_RECORD_IDENTITY}" ]] || return 1
}

path_record_temp_identity_matches() {
    local record_path=$1
    local current_identity=''

    [[ -n ${PATH_RECORD_IDENTITY} ]] || return 1
    # shellcheck disable=SC2310 # Failure is the false identity predicate.
    get_path_identity current_identity "${record_path}" regular-file \
        || return 1
    [[ ${current_identity} == "${PATH_RECORD_IDENTITY}" ]]
}

remove_owned_path_record_temp() {
    local record_path=$1

    if [[ ! -e ${record_path} && ! -L ${record_path} ]]; then
        # shellcheck disable=SC2310 # The caller preserves the parent on lookup failure.
        private_paths_are_absent "${record_path}" || return 1
        return 0
    fi
    # shellcheck disable=SC2310 # A changed pathname is external state.
    path_record_temp_identity_matches "${record_path}" || return 1
    rm -f -- "${record_path}"
}

recover_download_pgid() {
    local candidate=''
    local candidate_start_time=''
    local expected_parent=''
    local children_file=''
    local -a child_pids=()

    # shellcheck disable=SC2310 # A failed launch probe cannot authorize discovery.
    download_worker_is_current false || return 1
    if [[ -n ${DOWNLOAD_PGID_FILE} && -f ${DOWNLOAD_PGID_FILE} ]]; then
        if { IFS= read -r candidate <"${DOWNLOAD_PGID_FILE}"; } 2>/dev/null \
            && [[ ${candidate} =~ ^[1-9][0-9]*$ ]]; then
            if [[ ${candidate} == "${DOWNLOAD_WORKER_PID}" ]]; then
                expected_parent=${BASHPID}
            else
                expected_parent=${DOWNLOAD_WORKER_PID}
            fi
            candidate_start_time=''
            # shellcheck disable=SC2310 # Failure rejects an unauthenticated PGID.
            if process_is_session_group_leader \
                "${candidate}" "${expected_parent}" \
                candidate_start_time false; then
                if [[ ${candidate} == "${DOWNLOAD_WORKER_PID}" ]]; then
                    [[ ${candidate_start_time} == "${DOWNLOAD_WORKER_START_TIME}" ]] || return 1
                else
                    # shellcheck disable=SC2310 # A numeric parent alone cannot authenticate a forked session.
                    download_worker_is_current false || return 1
                fi
                DOWNLOAD_WORKER_PGID=${candidate}
                DOWNLOAD_WORKER_PGID_START_TIME=${candidate_start_time}
                return 0
            fi
        fi
    fi

    if [[ -n ${DOWNLOAD_WORKER_PID} ]]; then
        children_file="/proc/${DOWNLOAD_WORKER_PID}/task/${DOWNLOAD_WORKER_PID}/children"
        # procfs terminates each child PID with a space, including the last.
        if [[ -r ${children_file} ]] \
            && { mapfile -d ' ' child_pids <"${children_file}"; } 2>/dev/null; then
            for candidate in "${child_pids[@]}"; do
                [[ ${candidate} == *' ' ]] || continue
                candidate=${candidate% }
                [[ ${candidate} =~ ^[1-9][0-9]*$ ]] || continue
                candidate_start_time=''
                # shellcheck disable=SC2310 # Failure rejects an unrelated child.
                if process_is_session_group_leader \
                    "${candidate}" "${DOWNLOAD_WORKER_PID}" \
                    candidate_start_time false \
                    && download_worker_is_current false; then
                    DOWNLOAD_WORKER_PGID=${candidate}
                    DOWNLOAD_WORKER_PGID_START_TIME=${candidate_start_time}
                    return 0
                fi
            done
        fi
    fi

    return 1
}

signal_download_session_members() {
    local signal_name=$1 session_id=$2 group_status=${3:-75}
    local process_path process_pid start_time
    local -a stat_record=() fields=() current=()

    for process_path in /proc/[1-9]*/stat; do
        [[ ${process_path} != /proc/"${BASHPID}"/stat ]] || continue
        if ! { mapfile -d '' -n 1 stat_record <"${process_path}"; } 2>/dev/null \
            || [[ ${stat_record[0]-} != *$'\n' ]]; then
            continue
        fi
        # A matching fourth field in a full record has a space on each side.
        # This only skips unrelated records. A hit still requires both reads
        # and all identity checks before delivery.
        [[ ${stat_record[0]} == *" ${session_id} "* ]] || continue
        IFS=' ' read -r -a fields <<<"${stat_record[0]##*) }" || continue
        ((${#fields[@]} > 19)) || continue
        [[ ${fields[3]} == "${session_id}" ]] || continue
        [[ ${fields[19]} =~ ^[0123456789]+$ ]] || continue
        process_pid=${stat_record[0]%% *}
        # shellcheck disable=SC2310 # A zombie main thread can still own running tasks.
        if [[ ${fields[0]} == Z || ${fields[0]} == X ]] \
            && process_threads_are_quiescent "${process_pid}" "${fields[19]}"; then
            continue
        fi
        # A refused group send permits an individual pass over the whole
        # session. Otherwise skip the primary group, even after a close fault.
        [[ ${group_status} == 75 || ${fields[2]} != "${session_id}" ]] || continue
        start_time=${fields[19]}
        if ! { mapfile -d '' -n 1 stat_record <"${process_path}"; } 2>/dev/null \
            || [[ ${stat_record[0]-} != *$'\n' ]]; then
            continue
        fi
        IFS=' ' read -r -a current <<<"${stat_record[0]##*) }" || continue
        [[ ${current[19]:-} == "${start_time}" && ${current[3]:-} == "${session_id}" ]] || continue
        [[ ${group_status} == 75 || ${current[2]} != "${session_id}" ]] || continue
        # Check the session anchor after observing each candidate, so a
        # later inventory cannot take authority from an obsolete SID.
        if [[ ${REUSE_CURRENT_SESSION} != true ]]; then
            [[ ${session_id} == "${DOWNLOAD_WORKER_PGID}" ]] || return 0
            # shellcheck disable=SC2310 # Loss of authority stops the scan.
            download_group_is_current || return 0
        fi
        if [[ ${signal_name} == KILL ]]; then
            # shellcheck disable=SC2310 # Failed force delivery retains the quiescence veto.
            escalate_owned_process "${process_pid}" "${start_time}" "${session_id}" || true
        else
            # shellcheck disable=SC2310 # Failed delivery retains the independent presence veto.
            signal_owned_process "${process_pid}" "${start_time}" "${session_id}" "${signal_name}" || true
        fi
    done
}

signal_download_worker() {
    local signal_name=$1
    local candidate_start_time=''
    local group_status=75
    [[ ${signal_name} != KILL ]] || DOWNLOAD_FORCE_STOP=true

    if [[ ${REUSE_CURRENT_SESSION} == true ]]; then
        if [[ ${DOWNLOAD_SESSION_ID} == "${BASHPID}" ]]; then
            signal_download_session_members "${signal_name}" "${DOWNLOAD_SESSION_ID}"
        fi
        return 0
    fi

    if [[ -z ${DOWNLOAD_WORKER_PGID} ]]; then
        # In the no-fork topology the registered worker is already the group
        # leader before marker publication. Use that identity only for urgent
        # signaling: readiness must still wait until the inner env has restored
        # default dispositions and the worker has published its marker.
        candidate_start_time=''
        # shellcheck disable=SC2310 # Failure leaves discovery to the PGID record.
        if [[ -n ${DOWNLOAD_WORKER_PID} ]] \
            && process_is_session_group_leader \
                "${DOWNLOAD_WORKER_PID}" "${BASHPID}" \
                candidate_start_time false \
            && [[ ${candidate_start_time} == "${DOWNLOAD_WORKER_START_TIME}" ]]; then
            DOWNLOAD_WORKER_PGID=${DOWNLOAD_WORKER_PID}
            DOWNLOAD_WORKER_PGID_START_TIME=${candidate_start_time}
        fi
    fi

    if [[ -z ${DOWNLOAD_WORKER_PGID} ]]; then
        # shellcheck disable=SC2310 # A missing PGID is an expected race.
        recover_download_pgid || true
    fi

    if [[ -n ${DOWNLOAD_WORKER_PGID} ]]; then
        # The sentinel can retire during the inventory. Pin the leader
        # again at delivery and never signal a remembered PGID by number.
        # The no-fork sentinel ignores direct graceful requests. Recheck
        # its identity once after registration, before a first send.
        # Startup failure has its own stop request below.
        # shellcheck disable=SC2310 # Either predicate may safely revoke authority.
        if {
            download_group_is_current || {
                [[ ${signal_name} != KILL && -z ${DOWNLOAD_PGID_FILE:-} &&
                    ${DOWNLOAD_WORKER_PID} == "${DOWNLOAD_WORKER_PGID}" &&
                    ${DOWNLOAD_WORKER_START_TIME} == "${DOWNLOAD_WORKER_PGID_START_TIME}" ]] \
                    && download_group_is_current
            }
        } && download_group_has_live_member; then
            if [[ ${signal_name} != KILL ]]; then
                group_status=0
                # shellcheck disable=SC2310 # Only a definite refusal permits individual fallback.
                signal_owned_process "${DOWNLOAD_WORKER_PGID}" "${DOWNLOAD_WORKER_PGID_START_TIME}" \
                    "${DOWNLOAD_WORKER_PGID}" "${signal_name}" group || group_status=$?
            fi
            # One scan covers subgroups and any primary fallback. Force
            # remains individual with a separate veto on leader retirement.
            signal_download_session_members "${signal_name}" "${DOWNLOAD_WORKER_PGID}" "${group_status}"
            return 0
        fi
        # Failed authority or delivery is not proof of quiescence. Retain the
        # observed group so wait/cleanup can still veto resource removal.
    fi

    if [[ -n ${DOWNLOAD_WORKER_PID} ]]; then
        # shellcheck disable=SC2310 # Direct fallback requires the original child.
        if ! download_worker_is_current false; then
            return 0
        fi
        # A wrapper may still be in the launching session before setsid.
        # Bind delivery to the observed child and SID, even for TERM.
        local -a worker_stat=() fields=()
        if { mapfile -d '' -n 1 worker_stat <"/proc/${DOWNLOAD_WORKER_PID}/stat"; } 2>/dev/null \
            && [[ ${worker_stat[0]-} == "${DOWNLOAD_WORKER_PID} ("*$'\n' ]]; then
            IFS=' ' read -r -a fields <<<"${worker_stat[0]##*) }" || return 0
            [[ ${fields[19]-} == "${DOWNLOAD_WORKER_START_TIME}" &&
                ${fields[1]-} == "${BASHPID}" && ${fields[3]-} =~ ^[1-9][0-9]*$ ]] || return 0
            if [[ ${signal_name} == KILL ]]; then
                # shellcheck disable=SC2310 # Failed force delivery retains the quiescence veto.
                escalate_owned_process "${DOWNLOAD_WORKER_PID}" "${DOWNLOAD_WORKER_START_TIME}" "${fields[3]}" || true
            else
                # shellcheck disable=SC2310 # One Python command. Failure never lifts the shutdown veto.
                signal_owned_process "${DOWNLOAD_WORKER_PID}" "${DOWNLOAD_WORKER_START_TIME}" "${fields[3]}" "${signal_name}" || true
            fi
        fi
    fi

    return 0
}

wait_for_download_pgid() {
    local attempt

    for ((attempt = 0; attempt < 500; attempt++)); do
        if [[ ${REGISTRATION_ESCALATION_REQUESTED} == true ]]; then
            signal_download_worker KILL
            return 1
        fi
        # shellcheck disable=SC2310 # Predicate success means the PGID is ready.
        if recover_download_pgid; then
            return 0
        fi
        # shellcheck disable=SC2310 # Failure means the recorded launch is gone.
        if [[ -n ${DOWNLOAD_WORKER_PID} ]] \
            && ! process_is_running "${DOWNLOAD_WORKER_PID}" "${DOWNLOAD_WORKER_START_TIME}"; then
            return 1
        fi
        # A predicate cannot rely on errexit. Do not spend all registration
        # attempts in a tight loop if the primary timer fails.
        sleep 0.01 || python3 -I -S -B -c "import time; time.sleep(0.01)" || return 1
    done

    return 1
}

wait_for_download_ready() {
    local attempt
    local candidate=''

    for ((attempt = 0; attempt < 500; attempt++)); do
        if [[ ${REGISTRATION_ESCALATION_REQUESTED} == true ]]; then
            signal_download_worker KILL
            return 1
        fi
        if [[ -n ${DOWNLOAD_READY_FILE} && -f ${DOWNLOAD_READY_FILE} ]] \
            && { IFS= read -r candidate <"${DOWNLOAD_READY_FILE}"; } 2>/dev/null \
            && [[ ${candidate} == "${DOWNLOAD_WORKER_PID}" ]]; then
            return 0
        fi
        # shellcheck disable=SC2310 # Failure means the recorded launch is gone.
        if [[ -n ${DOWNLOAD_WORKER_PID} ]] \
            && ! process_is_running "${DOWNLOAD_WORKER_PID}" "${DOWNLOAD_WORKER_START_TIME}"; then
            return 1
        fi
        sleep 0.01 || python3 -I -S -B -c "import time; time.sleep(0.01)" || return 1
    done

    return 1
}

cleanup_download_registration_files() {
    # Keep failed removals registered for the next quiescent cleanup or EXIT.
    if [[ -n ${DOWNLOAD_PGID_FILE} ]] \
        && rm -f -- "${DOWNLOAD_PGID_FILE}" "${DOWNLOAD_PGID_FILE}.tmp"; then
        DOWNLOAD_PGID_FILE=''
    fi
    if [[ -n ${DOWNLOAD_READY_FILE} ]] \
        && rm -f -- "${DOWNLOAD_READY_FILE}" "${DOWNLOAD_READY_FILE}.tmp"; then
        DOWNLOAD_READY_FILE=''
    fi
}

wait_for_download_exit() {
    local attempts=$1
    local attempt
    local worker_alive=false
    local group_alive=false
    local completed_pid
    local worker_replaced=false
    local wait_status=0

    for ((attempt = 0; attempt < attempts; attempt++)); do
        if [[ ${DOWNLOAD_FORCE_STOP} == true ]]; then
            # A consumer may fork between enumeration and signal delivery.
            # Keep escalation active without resetting its original deadline.
            signal_download_worker KILL
        fi
        worker_alive=false
        worker_replaced=false
        group_alive=false

        if [[ -n ${DOWNLOAD_WORKER_PID} ]]; then
            # Never explicitly reap an observable leader while its authenticated
            # group still has live members. The standalone sentinel normally
            # remains alive itself until every descendant is quiescent.
            # Missing launch ticks revoke signal authority, but cannot make
            # wait safe while the child is alive and has not called setsid.
            # shellcheck disable=SC2310 # A live worker vetoes collection independently.
            if process_is_running "${DOWNLOAD_WORKER_PID}" "${DOWNLOAD_WORKER_START_TIME}"; then
                worker_alive=true
            elif (($? == 2)); then
                worker_replaced=true
            fi
        fi

        if [[ ${worker_alive} != true && -z ${DOWNLOAD_WORKER_PGID} &&
            -n ${DOWNLOAD_WORKER_PID} && ${REUSE_CURRENT_SESSION} != true ]]; then
            # In standalone no-fork topology, $! is the future session leader.
            # It may die after forking but before readiness adoption. Keep its
            # number only as a liveness veto, with no start-time authority.
            DOWNLOAD_WORKER_PGID=${DOWNLOAD_WORKER_PID}
            DOWNLOAD_WORKER_PGID_START_TIME=''
        fi

        if [[ ${worker_alive} != true && -n ${DOWNLOAD_SESSION_ID} ]]; then
            # The supervisor itself is excluded by the observation predicate.
            # shellcheck disable=SC2310 # Presence alone vetoes resource cleanup.
            if download_group_has_live_member; then
                group_alive=true
            fi
        fi

        if [[ ${worker_alive} != true && -n ${DOWNLOAD_WORKER_PGID} ]]; then
            # Liveness can veto cleanup without authorizing a group signal.
            # A missing/recycled leader must never hide a surviving descendant.
            # shellcheck disable=SC2310 # Failed absence proof preserves tracking.
            if download_group_has_live_member; then
                group_alive=true
            elif ! download_group_is_current && ! download_group_is_absent; then
                group_alive=true
            fi
        fi

        if [[ ${worker_alive} != true && ${group_alive} != true &&
            -n ${DOWNLOAD_WORKER_PID} ]]; then
            # A trapped signal can interrupt wait with the same status as a
            # terminated child. Keep the session for the next inventory too.
            wait_status=0
            wait -p completed_pid "${DOWNLOAD_WORKER_PID}" 2>/dev/null || wait_status=$?
            if [[ ${completed_pid:-} == "${DOWNLOAD_WORKER_PID}" ]]; then
                if [[ -z ${DOWNLOAD_WAITED_STATUS} ]]; then
                    DOWNLOAD_WAITED_STATUS=${wait_status}
                fi
            elif [[ -v completed_pid ]] || ((wait_status != 127)); then
                worker_alive=true
            elif [[ ${worker_replaced} != true ]]; then
                # Without a result or a proven replacement, confirm absence and
                # leave the caller's internal failure or cancellation intact.
                # shellcheck disable=SC2310 # Uncertain absence retains tracking.
                if ! private_paths_are_absent "/proc/${DOWNLOAD_WORKER_PID}"; then
                    worker_alive=true
                fi
            fi
        fi

        if [[ ${worker_alive} == false && ${group_alive} == false ]]; then
            DOWNLOAD_SESSION_ID=''
            DOWNLOAD_WORKER_PGID=''
            DOWNLOAD_WORKER_PGID_START_TIME=''
            DOWNLOAD_WORKER_PID=''
            DOWNLOAD_WORKER_START_TIME=''
            return 0
        fi
        # A failed pause must not spend the remaining grace attempts at once.
        # Neither timer supplies evidence that the worker has exited.
        sleep 0.1 || python3 -I -S -B -c "import time; time.sleep(0.1)" || :
    done

    return 1
}

stop_download_worker() {
    if [[ -z ${DOWNLOAD_WORKER_PID} && -z ${DOWNLOAD_WORKER_PGID} ]]; then
        return 0
    fi

    signal_download_worker TERM
    # shellcheck disable=SC2310 # Bounded wait is intentionally a predicate.
    if wait_for_download_exit 30; then
        return 0
    fi

    signal_download_worker KILL
    # shellcheck disable=SC2310 # Failure must preserve the tracked resources.
    if wait_for_download_exit 20; then
        return 0
    fi
    # shellcheck disable=SC2310 # Lost authority is diagnostic, never a kill target.
    if [[ -n ${DOWNLOAD_WORKER_PGID} ]] && ! download_group_is_current; then
        engine_stderr 'Warning: command group leader identity was lost; shutdown is unconfirmed and group signaling is forbidden.'
    fi
    return 1
}

run_supervised_command() {
    local registration_ready=false
    local pending_record=''
    local worker_status=0
    local -a worker_command=("$@")

    DOWNLOAD_STATUS=125
    if [[ -n ${DOWNLOAD_WORKER_PID} || -n ${DOWNLOAD_WORKER_PGID} ]]; then
        error 'previous command shutdown is unconfirmed; refusing to replace its process tracking.'
        return 0
    fi
    DOWNLOAD_WORKER_PID=''
    DOWNLOAD_WORKER_START_TIME=''
    DOWNLOAD_WORKER_PGID=''
    DOWNLOAD_WORKER_PGID_START_TIME=''
    if [[ -n ${DOWNLOAD_PGID_FILE} || -n ${DOWNLOAD_READY_FILE} ]]; then
        cleanup_download_registration_files
        if [[ -n ${DOWNLOAD_PGID_FILE} || -n ${DOWNLOAD_READY_FILE} ]]; then
            error 'unable to remove the previous command registration record.'
            return 0
        fi
    fi
    DOWNLOAD_WAITED_STATUS=''
    DOWNLOAD_FORCE_STOP=false

    if [[ ${REUSE_CURRENT_SESSION} == true ]]; then
        local engine_start_time=''
        # shellcheck disable=SC2310 # Only our actual dedicated session grants this scope.
        if ! process_is_session_group_leader "${BASHPID}" '' engine_start_time false; then
            error 'supervised-session engine is not its session leader.'
            return 0
        fi
        [[ -n ${engine_start_time} ]] || return 0
        DOWNLOAD_SESSION_ID=${BASHPID}
        # A failed allocator can still emit a name. Defer shutdown until EXIT
        # owns a successful allocation, then honour cancellation before launch.
        begin_signal_registration
        if ! pending_record=$(mktemp \
            --tmpdir="${OUTPUT_LOCK_ROOT}" \
            '.worker-ready.XXXXXXXX') || [[ -z ${pending_record} ]]; then
            finish_signal_registration
            error 'unable to create the command-readiness file.'
            return 0
        fi
        # The empty file cannot match a PID. The wrapper replaces it atomically.
        DOWNLOAD_READY_FILE=${pending_record}
        finish_signal_registration

        # The GUI has already placed this engine and every descendant in one
        # dedicated session. Do not create a nested session that the GUI could
        # lose after an emergency SIGKILL of this wrapper.
        begin_signal_registration
        # shellcheck disable=SC2016 # Expanded by the intentionally nested shell.
        LC_ALL=C env \
            --default-signal=HUP \
            --default-signal=INT \
            --default-signal=TERM \
            bash -c '
            set -euo pipefail
            ready_file=$1
            shift
            ready_temporary="${ready_file}.tmp"
            trap "exit 129" HUP
            trap "exit 130" INT
            trap "exit 143" TERM
            printf "%s\n" "$$" >"${ready_temporary}" || exit 125
            mv -Tf -- "${ready_temporary}" "${ready_file}" || exit 125
            trap - HUP INT TERM
            exec "$@"
        ' bash "${DOWNLOAD_READY_FILE}" "${worker_command[@]}" &
        DOWNLOAD_WORKER_PID=$!
        # shellcheck disable=SC2310 # A fast failure is handled after registration.
        process_is_direct_child_of \
            "${DOWNLOAD_WORKER_PID}" "${BASHPID}" \
            DOWNLOAD_WORKER_START_TIME true || DOWNLOAD_WORKER_START_TIME=''
        # Keep signals deferred until env has restored their default disposition
        # and the post-env wrapper has atomically published its readiness.
        # shellcheck disable=SC2310
        if wait_for_download_ready; then
            registration_ready=true
            cleanup_download_registration_files
        fi
        finish_signal_registration
    else
        begin_signal_registration
        if ! pending_record=$(mktemp \
            --tmpdir="${OUTPUT_LOCK_ROOT}" \
            '.worker-pgid.XXXXXXXX') || [[ -z ${pending_record} ]]; then
            finish_signal_registration
            error 'unable to create the command process-group file.'
            return 0
        fi
        DOWNLOAD_PGID_FILE=${pending_record}
        finish_signal_registration

        # Standalone CLI mode needs its own session so signals sent only to the
        # wrapper PID can be relayed to the complete command tree. The outer env
        # keeps the registration process immune to foreground-group signals.
        # With monitor mode disabled above, setsid does not need to fork: $!
        # remains the future session leader throughout the critical section.
        begin_signal_registration
        # shellcheck disable=SC2016 # Expanded by the intentionally nested shell.
        LC_ALL=C env \
            --ignore-signal=HUP \
            --ignore-signal=INT \
            --ignore-signal=TERM \
            setsid --wait env \
            --default-signal=HUP \
            --default-signal=INT \
            --default-signal=TERM \
            bash -c '
            set -euo pipefail
            # BASH_ENV can re-enable noglob in this fresh sentinel shell.
            # Expand the process and thread inventories before testing them.
            set +f
            [[ -z ${GLOBIGNORE-} ]] || unset GLOBIGNORE
            pgid_file=$1
            shift
            # The sentinel must survive the first graceful group signal so it
            # remains an authenticated PGID anchor for bounded KILL escalation.
            trap "" HUP INT TERM
            env \
                --default-signal=HUP \
                --default-signal=INT \
                --default-signal=TERM \
                bash -c "
                    set -euo pipefail
                    pgid_file=\$1
                    shift
                    pgid_temporary=\"\${pgid_file}.tmp\"
                    printf \"%s\\n\" \"\${PPID}\" \
                        >\"\${pgid_temporary}\" || exit 125
                    mv -Tf -- \"\${pgid_temporary}\" \
                        \"\${pgid_file}\" || exit 125
                    exec \"\$@\"
                " bash "${pgid_file}" "$@" &
            command_pid=$!
            command_status=0
            wait "${command_pid}" || command_status=$?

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
                        if ! { mapfile -d "" -n 1 task_stat <"${task_path}"; } 2>/dev/null \
                            || [[ ${task_stat[0]-} != *"${stat_lf}" ]]; then
                            return 1
                        fi
                        IFS=" " read -r -a fields <<<"${task_stat[0]##*) }" || return 1
                        ((${#fields[@]} > 19)) || return 1
                        [[ ${fields[19]} =~ ^[0123456789]+$ ]] || return 1
                        [[ ${fields[0]} == Z || ${fields[0]} == X ]] || return 1
                        tasks+="${task_path}:${fields[19]} "
                    done
                    [[ -n ${tasks} ]] || return 1
                    [[ ${task_observation} != 2 || ${tasks} == "${previous_tasks}" ]] || return 1
                    previous_tasks=${tasks}
                done
                if ! { mapfile -d "" -n 1 task_stat <"/proc/${pid}/stat"; } 2>/dev/null \
                    || [[ ${task_stat[0]-} != *"${stat_lf}" ]]; then
                    return 1
                fi
                IFS=" " read -r -a fields <<<"${task_stat[0]##*) }" || return 1
                [[ ${fields[19]:-} == "${expected_start}" ]]
            }
            printf -v stat_lf "\n"
            # Stay alive as the authenticated session leader until every
            # same-session descendant has exited. A command may otherwise
            # orphan work after returning and make its numeric PGID unsafe to
            # reuse as signaling authority.
            while true; do
                group_member_alive=false
                previous_members=""
                for observation in 1 2; do
                    members=""
                    inventory_self_seen=false
                    for process_path in /proc/[1-9]*/stat; do
                        if ! { mapfile -d "" -n 1 process_stat <"${process_path}"; } 2>/dev/null \
                            || [[ ${process_stat[0]-} != *"${stat_lf}" ]]; then
                            # This standalone session leader has no sourced helpers.
                            # Like process_directory_is_absent, require a positive ENOENT.
                            if [[ -d ${process_path%/stat} ]] ||
                                ! absent=$(python3 -I -S -B -c "
import os
import sys

try:
    os.lstat(sys.argv[1])
except FileNotFoundError:
    print(1)
except OSError:
    raise SystemExit(1) from None
" "${process_path%/stat}" 2>/dev/null) ||
                                [[ ${absent} != 1 ]]; then
                                group_member_alive=true
                                break
                            fi
                            continue
                        fi
                        process_pid=${process_stat[0]%% *}
                        if [[ ${process_pid} == "$$" ]]; then
                            inventory_self_seen=true
                            continue
                        fi
                        process_fields=()
                        if ! IFS=" " read -r -a process_fields <<<"${process_stat[0]##*) }" \
                            || ((${#process_fields[@]} <= 19)) \
                            || [[ ! ${process_fields[3]} =~ ^(0|[123456789][0123456789]*)$ ]]; then
                            group_member_alive=true
                            break
                        fi
                        [[ ${process_fields[3]} == "$$" ]] || continue
                        if [[ ! ${process_fields[19]} =~ ^[0123456789]+$ ]] \
                            || [[ ${process_fields[0]} != Z && ${process_fields[0]} != X ]]; then
                            group_member_alive=true
                            break
                        fi
                        if ! process_threads_are_quiescent "${process_pid}" "${process_fields[19]}"; then
                            group_member_alive=true
                            break
                        fi
                        members+="${process_path}:${process_fields[19]} "
                    done
                    [[ ${inventory_self_seen} == true ]] || group_member_alive=true
                    [[ ${group_member_alive} == false ]] || break
                    if [[ ${observation} == 2 && ${members} != "${previous_members}" ]]; then
                        group_member_alive=true
                        break
                    fi
                    previous_members=${members}
                done
                [[ ${group_member_alive} == true ]] || break
                # This separate shell uses errexit. A timer fault must not
                # retire the sentinel or replace the saved command status.
                sleep 0.1 || python3 -I -S -B -c "import time; time.sleep(0.1)" || :
            done
            exit "${command_status}"
        ' bash "${DOWNLOAD_PGID_FILE}" "${worker_command[@]}" &
        DOWNLOAD_WORKER_PID=$!
        # shellcheck disable=SC2310 # A fast failure is handled after registration.
        process_is_direct_child_of \
            "${DOWNLOAD_WORKER_PID}" "${BASHPID}" \
            DOWNLOAD_WORKER_START_TIME true || DOWNLOAD_WORKER_START_TIME=''
        # PGID publication happens only after the inner env restored signal
        # dispositions inside the new session.
        # Holding the registration critical section until then prevents an
        # inherited ignored SIGINT from consuming the first shutdown request.
        # shellcheck disable=SC2310
        if wait_for_download_pgid; then
            registration_ready=true
            cleanup_download_registration_files
        fi
        finish_signal_registration
    fi

    # A command may fail before its readiness marker appears. Preserve the real
    # command status instead of converting a legitimate fast failure into the
    # internal startup status 125.
    if [[ ${registration_ready} != true ]]; then
        worker_status=0
        # shellcheck disable=SC2310
        if ! process_is_running "${DOWNLOAD_WORKER_PID}" "${DOWNLOAD_WORKER_START_TIME}" \
            && wait_for_download_exit 1; then
            worker_status=${DOWNLOAD_WAITED_STATUS:-125}
            if [[ ${SHUTDOWN_REQUESTED} == true ]]; then
                DOWNLOAD_STATUS=${REQUESTED_EXIT_STATUS:-143}
            else
                DOWNLOAD_STATUS=${worker_status}
            fi
            cleanup_download_registration_files
            return 0
        fi

        if [[ ${SHUTDOWN_REQUESTED} != true ]]; then
            if [[ ${REUSE_CURRENT_SESSION} == true ]]; then
                error 'unable to confirm command readiness.'
            else
                error 'unable to determine the command process group.'
            fi
        fi
        # shellcheck disable=SC2310
        stop_download_worker || true
        if [[ -n ${REQUESTED_EXIT_STATUS} ]]; then
            DOWNLOAD_STATUS=${REQUESTED_EXIT_STATUS}
        elif [[ ${DOWNLOAD_WAITED_STATUS} =~ ^[0-9]+$ ]]; then
            DOWNLOAD_STATUS=${DOWNLOAD_WAITED_STATUS}
        fi
        if [[ -z ${DOWNLOAD_WORKER_PID} && -z ${DOWNLOAD_WORKER_PGID} ]]; then
            cleanup_download_registration_files
        fi
        return 0
    fi

    if [[ ${SHUTDOWN_REQUESTED} == true ]]; then
        # shellcheck disable=SC2310
        if ! wait_for_download_exit 100; then
            signal_download_worker KILL
            # shellcheck disable=SC2310
            wait_for_download_exit 30 || true
        fi
        DOWNLOAD_STATUS=${REQUESTED_EXIT_STATUS:-143}
    else
        # Poll rather than immediately reaping the session leader. A command
        # can exit after leaving a same-session descendant behind; retaining
        # the leader identity is the only safe authority for later group
        # cancellation.
        # shellcheck disable=SC2310 # Bounded predicates keep long jobs responsive.
        while ! wait_for_download_exit 10; do
            [[ ${SHUTDOWN_REQUESTED} == true ]] && break
        done
        if [[ ${SHUTDOWN_REQUESTED} == true ]]; then
            # A signal interrupted wait. Bound shutdown and reap any group
            # member that deliberately ignored the first graceful signal.
            # shellcheck disable=SC2310
            if ! wait_for_download_exit 100; then
                signal_download_worker KILL
                # shellcheck disable=SC2310
                wait_for_download_exit 30 || true
            fi
            DOWNLOAD_STATUS=${REQUESTED_EXIT_STATUS:-143}
        else
            DOWNLOAD_STATUS=${DOWNLOAD_WAITED_STATUS:-125}
        fi
    fi

    if [[ -z ${DOWNLOAD_WORKER_PID} && -z ${DOWNLOAD_WORKER_PGID} ]]; then
        cleanup_download_registration_files
    fi
    return 0
}

# Each supervised capture opens its target before admission. Redirecting
# the call in a conditional would disable errexit throughout supervision.
# Bash restores the extra FD after the call, so the parent still owns it.
close_supervised_capture() {
    local capture_fd=$1

    if ! { exec {capture_fd}>&-; } 2>/dev/null; then
        engine_stderr 'Warning: unable to close the private command output.'
        if ((DOWNLOAD_STATUS == 0)); then
            DOWNLOAD_STATUS=74
        fi
    fi
}

# Preserve stdout byte-for-byte; only constant categories may cross the external
# stderr boundary. Categories describe yt-dlp reports, not authenticated causes.
run_supervised_ytdlp() {
    (($# > 0)) || return 2
    local diagnostic_filter=''

    # Code, never external text or secret values, is passed to the interpreter.
    # Keep this stdlib-only filter in the installed engine so every installation
    # uses the same boundary without another helper/path admission contract.
    diagnostic_filter=$(
        cat <<'PY_YTDLP_DIAGNOSTICS'
import os
import re
import sys

try:
    line_limit = 4096
    output_limit = 16384
    message_limit = 64
    emitted = 0
    output_size = 0
    limited = False
    discarding = False
    limit_message = b"[YTDLP_DIAGNOSTIC_LIMIT] yt-dlp diagnostic output limited for privacy.\n"

    def emit(message):
        global emitted, output_size, limited
        if limited:
            return
        if emitted >= message_limit - 1 or output_size + len(message) + len(limit_message) > output_limit:
            message = limit_message
            limited = True
        # Python -u exposes raw writes. A flush cannot recover an omitted suffix.
        if sys.stdout.buffer.write(message) != len(message):
            raise OSError("incomplete diagnostic write")
        sys.stdout.buffer.flush()
        emitted += 1
        output_size += len(message)

    def classify(line):
        folded = line.lower()
        if b"unsupported url" in folded:
            return b"[YTDLP_UNSUPPORTED_URL] yt-dlp reported an unsupported URL.\n"
        if b"ffmpeg could not be found" in folded:
            # Only the isolated transfer hides FFmpeg from yt-dlp.
            return (b"[YTDLP_FFMPEG_REFUSED] This stream needs FFmpeg to open its private URL. "
                    b"The transfer was refused; choose another format or source.\n")
        if b"requested format is not available" in folded:
            return b"[YTDLP_FORMAT_UNAVAILABLE] yt-dlp reported that the requested format is unavailable.\n"
        if b"http error" in folded:
            match = re.search(rb"http error (400|401|403|404|408|410|429|500|502|503|504)(?![0-9])", folded)
            # This finite lookup emits constants, never a matched text slice.
            for code in (b"400", b"401", b"403", b"404", b"408", b"410", b"429", b"500", b"502", b"503", b"504"):
                if match is not None and match[1] == code:
                    return b"[YTDLP_HTTP_ERROR] yt-dlp reported an HTTP error (code " + code + b").\n"
            return b"[YTDLP_HTTP_ERROR] yt-dlp reported an HTTP error.\n"
        return b"[YTDLP_DIAGNOSTIC] yt-dlp reported an external diagnostic; details withheld for privacy.\n"

    while True:
        # Bounded reads also drain an unterminated line or unlimited chatter.
        # After the emission ceiling there is no parsing, timeout or early EOF.
        if limited:
            if not sys.stdin.buffer.read(4096):
                break
            continue
        line = sys.stdin.buffer.readline(line_limit + 1)
        if not line:
            break
        terminated = line.endswith(b"\n")
        if discarding:
            discarding = not terminated
            continue
        if len(line) > line_limit:
            emit(b"[YTDLP_DIAGNOSTIC_TRUNCATED] yt-dlp diagnostic line exceeded the size limit; details withheld for privacy.\n")
            discarding = not terminated
        else:
            emit(classify(line))
except BaseException:
    # Exceptions may contain external bytes. The supervising shell reports a
    # constant failure after collecting both statuses; no traceback is safe.
    os._exit(70)
PY_YTDLP_DIAGNOSTICS
    )

    # The quoted program is intentionally evaluated by the supervised shell.
    # shellcheck disable=SC2016
    run_supervised_command bash -c '
        set +e -o pipefail # Always collect PIPESTATUS, even with inherited errexit.
        trap ":" HUP INT TERM
        diagnostic_filter=$1
        shift
        exec 3>&1
        {
            "$@" 2>&1 1>&3 3>&-
        } | (
            # Ignore group cancellation until producer and descendants close
            # stderr, avoiding SIGPIPE in the producer cancellation handler.
            trap "" HUP INT TERM
            exec python3 -I -S -u -c "$diagnostic_filter" 2>/dev/null
        ) >&2
        pipeline_statuses=("${PIPESTATUS[@]}")
        producer_status=${pipeline_statuses[0]:-125}
        redactor_status=${pipeline_statuses[1]:-125}
        exec 3>&-
        if ((redactor_status != 0)); then
            (printf "%s\n" "[YTDLP_DIAGNOSTIC_FILTER_FAILED] Cannot safely process yt-dlp diagnostics." >&2) || :
            exit "${redactor_status}"
        fi
        exit "${producer_status}"
    ' bash "${diagnostic_filter}" "$@"
}

# Bash file predicates also return false on EACCES and I/O errors. Require
# an explicit ENOENT result for each name before treating it as absent.
private_paths_are_absent() {
    (($# > 0)) || return 2
    local result=''
    if ! result=$(
        python3 -I -S -B - "$@" <<'PY_PRIVATE_ABSENCE'
import os
import sys

for path in sys.argv[1:]:
    try:
        os.lstat(path)
    except FileNotFoundError:
        continue
    except OSError:
        raise SystemExit(1) from None
    raise SystemExit(1)
print("absent")
PY_PRIVATE_ABSENCE
    ); then
        return 1
    fi
    [[ ${result} == absent ]]
}

remove_recorded_private_aria2_sensitive_file() {
    local sensitive_path=$1
    local recorded_identity=$2
    local current_identity=''

    [[ -n ${sensitive_path} && -n ${recorded_identity} ]] || return 0
    if [[ ! -e ${sensitive_path} && ! -L ${sensitive_path} ]]; then
        # shellcheck disable=SC2310 # A lookup failure vetoes removal explicitly.
        private_paths_are_absent "${sensitive_path}" || return 1
        return 0
    fi
    # shellcheck disable=SC2310 # Failure preserves the sensitive pathname.
    get_path_identity current_identity "${sensitive_path}" regular-file \
        || return 1
    [[ ${current_identity} == "${recorded_identity}" ]] || return 1
    rm -f -- "${sensitive_path}"
}

# Never let the later recursive cleanup discard a replacement. The parent
# and file are separate authorities even when the basename is unchanged.
remove_owned_url_batch() {
    local parent_identity=''

    [[ -n ${YTDLP_BATCH_FILE_TMP} && -n ${YTDLP_BATCH_FILE_IDENTITY} ]] || return 1
    # shellcheck disable=SC2310 # Either failed observation vetoes removal.
    get_path_identity parent_identity "${YTDLP_BATCH_FILE_TMP%/*}" directory || return 1
    [[ ${parent_identity} == "${YTDLP_BATCH_PARENT_IDENTITY}" ]] || return 1
    # shellcheck disable=SC2310 # Recheck the file immediately before removal.
    remove_recorded_private_aria2_sensitive_file \
        "${YTDLP_BATCH_FILE_TMP}" "${YTDLP_BATCH_FILE_IDENTITY}" || return 1
    YTDLP_BATCH_FILE_TMP=''
    YTDLP_BATCH_FILE_IDENTITY=''
    YTDLP_BATCH_PARENT_IDENTITY=''
}

remove_active_private_aria2_sensitive_metadata() {
    local current_staging_identity=''
    local removal_status=0
    local -a unrecorded_sensitive_names=() unowned_paths=()

    [[ -n ${PRIVATE_ARIA2_METADATA_IDENTITY} ]] || return 1
    # shellcheck disable=SC2310 # Failure preserves the complete staging tree.
    get_path_identity \
        current_staging_identity "${PRIVATE_ARIA2_METADATA}" directory \
        || return 1
    [[ ${current_staging_identity} == "${PRIVATE_ARIA2_METADATA_IDENTITY}" ]] \
        || return 1

    [[ -z ${PRIVATE_ARIA2_PLAN_IDENTITY} && -n ${PRIVATE_ARIA2_PLAN} ]] \
        && unrecorded_sensitive_names+=(plan.json)
    [[ -z ${PRIVATE_ARIA2_COOKIE_JAR_IDENTITY} &&
        -n ${PRIVATE_ARIA2_COOKIE_JAR} ]] \
        && unrecorded_sensitive_names+=(cookies.txt)
    # A directory marker cannot authorize removal of a failed exclusive
    # creation, or a name reused after its registered file was removed.
    [[ -n ${PRIVATE_ARIA2_INPUT_IDENTITY} ]] || unowned_paths+=("${PRIVATE_ARIA2_METADATA}/aria2.input")
    [[ -n ${PRIVATE_ARIA2_MANIFEST_IDENTITY} ]] || unowned_paths+=("${PRIVATE_ARIA2_METADATA}/manifest.json")

    # shellcheck disable=SC2310 # Cleanup aggregates every removal failure.
    remove_recorded_private_aria2_sensitive_file \
        "${PRIVATE_ARIA2_METADATA}/plan.json" "${PRIVATE_ARIA2_PLAN_IDENTITY}" \
        || removal_status=1
    if [[ -n ${ARTE_PLAN_IDENTITY} ]]; then
        # shellcheck disable=SC2310 # A replacement must veto the recursive sweep.
        remove_recorded_private_aria2_sensitive_file \
            "${PRIVATE_ARIA2_METADATA}/arte-plan.json" "${ARTE_PLAN_IDENTITY}" \
            || removal_status=1
    else
        # Atomic creation can fail because this name already belongs to someone else.
        unowned_paths+=("${PRIVATE_ARIA2_METADATA}/arte-plan.json")
    fi
    if [[ -n ${PRIVATE_ARIA2_REPLAY_IDENTITY} ]]; then
        # shellcheck disable=SC2310 # Keep cleaning independent secrets after a mismatch.
        remove_recorded_private_aria2_sensitive_file \
            "${PRIVATE_ARIA2_METADATA}/transfer-plan.json" "${PRIVATE_ARIA2_REPLAY_IDENTITY}" \
            || removal_status=1
    else
        unowned_paths+=("${PRIVATE_ARIA2_METADATA}/transfer-plan.json")
    fi
    # A failed exclusive create cannot grant ownership to the EXIT sweep.
    if [[ -n ${PUBLICATION_RECORD_IDENTITY} ]]; then
        # shellcheck disable=SC2310 # A replaced receipt vetoes the workspace sweep.
        remove_recorded_private_aria2_sensitive_file \
            "${PRIVATE_ARIA2_METADATA}/published-path" "${PUBLICATION_RECORD_IDENTITY}" \
            || removal_status=1
    else
        unowned_paths+=("${PRIVATE_ARIA2_METADATA}/published-path")
    fi
    [[ -n ${RESOURCE_STATE_FILE} ]] || unowned_paths+=("${PRIVATE_ARIA2_METADATA}/resources.json")
    # shellcheck disable=SC2310 # Cleanup aggregates every removal failure.
    remove_recorded_private_aria2_sensitive_file \
        "${PRIVATE_ARIA2_COOKIE_JAR}" "${PRIVATE_ARIA2_COOKIE_JAR_IDENTITY}" \
        || removal_status=1
    # shellcheck disable=SC2310 # Cleanup aggregates every removal failure.
    remove_recorded_private_aria2_sensitive_file \
        "${PRIVATE_ARIA2_INPUT}" "${PRIVATE_ARIA2_INPUT_IDENTITY}" \
        || removal_status=1
    # shellcheck disable=SC2310 # Cleanup aggregates every removal failure.
    remove_recorded_private_aria2_sensitive_file \
        "${PRIVATE_ARIA2_MANIFEST}" "${PRIVATE_ARIA2_MANIFEST_IDENTITY}" \
        || removal_status=1
    # Creation precedes identity recording by a few commands. Remove only the
    # unrecorded names through the ownership marker fallback; an identity-bound
    # file that changed must stay preserved as ambiguous external state.
    # shellcheck disable=SC2310 # Marker cleanup contributes to the aggregate.
    if ((${#unrecorded_sensitive_names[@]} > 0)) \
        && ! remove_marked_private_aria2_sensitive_metadata \
            "${PRIVATE_ARIA2_METADATA}" \
            "${unrecorded_sensitive_names[@]}"; then
        removal_status=1
    fi
    # One probe for every unclaimed name, only if a sweep is still possible.
    # shellcheck disable=SC2310 # Any inconclusive lookup vetoes the sweep.
    if ((removal_status == 0 && ${#unowned_paths[@]} > 0)) \
        && ! private_paths_are_absent "${unowned_paths[@]}"; then
        removal_status=1
    fi
    return "${removal_status}"
}

remove_marked_private_aria2_sensitive_metadata() {
    # Only the ASCII names created by mktemp and the planner grant cleanup.
    local LC_ALL=C
    (($# > 1)) || return 2
    local candidate=$1
    shift
    local candidate_name=${candidate##*/}
    local candidate_owner=''
    local candidate_mode=''
    local candidate_parent=''
    local marker_path="${candidate}/${PRIVATE_ARIA2_STAGING_MARKER}"
    local marker_owner=''
    local marker_mode=''
    local marker_size=''
    local marker_value=''
    local sensitive_name=''
    local sensitive_path=''
    local sensitive_owner=''
    local sensitive_mode=''
    local removal_status=0
    local -a sensitive_names=("$@")

    [[ ${candidate} == "${PRIVATE_ARIA2_METADATA}" ]] || return 1
    [[ ${candidate_name} =~ ^[.]yt-dlp-aria2[.][A-Za-z0-9]{8}$ ]] || return 1
    [[ ! -L ${candidate} && -d ${candidate} ]] || return 1
    candidate_owner=$(stat -c '%u' -- "${candidate}" 2>/dev/null) || return 1
    candidate_mode=$(stat -c '%a' -- "${candidate}" 2>/dev/null) || return 1
    [[ ${candidate_owner} == "${EUID}" && ${candidate_mode} == 700 ]] || return 1
    candidate_parent=$(realpath -e -- "${candidate}/.." 2>/dev/null) || return 1
    [[ ${candidate_parent} == "${OUTPUT_LOCK_ROOT}" ]] || return 1

    [[ ! -L ${marker_path} && -f ${marker_path} ]] || return 1
    marker_owner=$(stat -c '%u' -- "${marker_path}" 2>/dev/null) || return 1
    marker_mode=$(stat -c '%a' -- "${marker_path}" 2>/dev/null) || return 1
    marker_size=$(stat -c '%s' -- "${marker_path}" 2>/dev/null) || return 1
    [[ ${marker_owner} == "${EUID}" && ${marker_mode} == 600 ]] || return 1
    [[ ${marker_size} == "$((${#PRIVATE_ARIA2_STAGING_MARKER_VALUE} + 1))" ]] \
        || return 1
    IFS= read -r marker_value <"${marker_path}" || return 1
    [[ ${marker_value} == "${PRIVATE_ARIA2_STAGING_MARKER_VALUE}" ]] || return 1

    for sensitive_name in "${sensitive_names[@]}"; do
        case ${sensitive_name} in
            plan.json | cookies.txt) ;;
            *) return 2 ;;
        esac
        sensitive_path="${candidate}/${sensitive_name}"
        if [[ ! -e ${sensitive_path} && ! -L ${sensitive_path} ]]; then
            # shellcheck disable=SC2310 # Aggregate failed lookups and continue with other secrets.
            private_paths_are_absent "${sensitive_path}" || removal_status=1
            continue
        fi
        if [[ -L ${sensitive_path} || ! -f ${sensitive_path} ]]; then
            removal_status=1
            continue
        fi
        sensitive_owner=$(stat -c '%u' -- "${sensitive_path}" 2>/dev/null) \
            || {
                removal_status=1
                continue
            }
        sensitive_mode=$(stat -c '%a' -- "${sensitive_path}" 2>/dev/null) \
            || {
                removal_status=1
                continue
            }
        if [[ ${sensitive_owner} != "${EUID}" || ${sensitive_mode} != 600 ]] \
            || ! rm -f -- "${sensitive_path}"; then
            removal_status=1
        fi
    done
    return "${removal_status}"
}

private_aria2_staging_candidate_is_safe() {
    # Only the ASCII names created by mktemp and the planner grant cleanup.
    local LC_ALL=C
    local candidate=$1
    local -n validated_entries=$2
    local candidate_name=${candidate##*/}
    local candidate_owner=''
    local candidate_mode=''
    local candidate_parent=''
    local entry=''
    local entry_name=''
    local entry_owner=''
    local entry_mode=''
    local marker_value=''
    local marker_size=''
    local marker_seen=false
    local previous_pid=''
    local inventory_pid=''
    local inventory_status=0
    local -a inventory=()

    validated_entries=()

    [[ ${candidate_name} =~ ^[.]yt-dlp-aria2[.][A-Za-z0-9]{8}$ ]] || return 1
    [[ ! -L ${candidate} && -d ${candidate} ]] || return 1

    candidate_owner=$(stat -c '%u' -- "${candidate}" 2>/dev/null) || return 1
    candidate_mode=$(stat -c '%a' -- "${candidate}" 2>/dev/null) || return 1
    [[ ${candidate_owner} == "${EUID}" && ${candidate_mode} == 700 ]] || return 1

    candidate_parent=$(realpath -e -- "${candidate}/.." 2>/dev/null) || return 1
    [[ ${candidate_parent} == "${OUTPUT_DIR}" ]] || return 1

    # A process substitution does not propagate find's status to its consumer.
    # Acquire one complete inventory, wait for its producer, then validate every
    # entry before granting any deletion authority. Never rescan for deletion.
    # A failed pipe allocation can leave $! unset or pointing at an old job.
    previous_pid=${!:-}
    # shellcheck disable=SC2312 # The producer's $! is explicitly waited below, separately from mapfile.
    mapfile -d '' -t inventory < <(
        find "${candidate}" -mindepth 1 -maxdepth 1 -print0 2>/dev/null && printf '\0'
    ) || inventory_status=$?
    inventory_pid=${!:-}
    [[ -n ${inventory_pid} && ${inventory_pid} != "${previous_pid}" ]] || return 1
    # Redirection can fail after launch. Still reap the new producer.
    wait "${inventory_pid}" || inventory_status=$?
    ((inventory_status == 0 && ${#inventory[@]} > 0)) || return 1
    # The producer appends an empty record after find succeeds. A partial
    # final pathname consumes that delimiter and leaves no empty record.
    [[ -z ${inventory[-1]} ]] || return 1
    unset 'inventory[-1]'

    for entry in "${inventory[@]}"; do
        entry_name=${entry##*/}
        [[ ! -L ${entry} && -f ${entry} ]] || return 1

        entry_owner=$(stat -c '%u' -- "${entry}" 2>/dev/null) || return 1
        entry_mode=$(stat -c '%a' -- "${entry}" 2>/dev/null) || return 1
        [[ ${entry_owner} == "${EUID}" && ${entry_mode} == 600 ]] || return 1

        case ${entry_name} in
            "${PRIVATE_ARIA2_STAGING_MARKER}")
                [[ ${marker_seen} == false ]] || return 1
                marker_size=$(stat -c '%s' -- "${entry}" 2>/dev/null) || return 1
                [[ ${marker_size} == "$((${#PRIVATE_ARIA2_STAGING_MARKER_VALUE} + 1))" ]] \
                    || return 1
                marker_value=''
                IFS= read -r marker_value <"${entry}" || return 1
                [[ ${marker_value} == "${PRIVATE_ARIA2_STAGING_MARKER_VALUE}" ]] \
                    || return 1
                marker_seen=true
                ;;
            plan.json | cookies.txt | aria2.input | manifest.json | \
                item-[0-9][0-9][0-9].download | \
                item-[0-9][0-9][0-9].download.aria2)
                ;;
            *)
                return 1
                ;;
        esac
    done

    [[ ${marker_seen} == true ]] || return 1
    # shellcheck disable=SC2034 # This nameref returns the fully validated inventory to the caller.
    validated_entries=("${inventory[@]}")
}

remove_private_aria2_staging_candidate() {
    local candidate=$1
    local entry=''
    local -a entries=()

    # shellcheck disable=SC2310 # Predicate explicitly handles failures; validation failure stops deletion.
    private_aria2_staging_candidate_is_safe "${candidate}" entries \
        || return 1

    for entry in "${entries[@]}"; do
        [[ ! -L ${entry} && -f ${entry} ]] || return 1
        rm -f -- "${entry}" || return 1
    done

    rmdir -- "${candidate}"
}

report_abandoned_private_aria2_staging() {
    local candidate=''
    # Old sessions have no retained identity or live descriptor in this process.
    # A marker, owner, age or familiar basename cannot authorize deletion.
    # Only active, descriptor-bound temporaries are removed by cleanup.
    local restore_failglob=false
    if shopt -q failglob; then
        shopt -u failglob
        restore_failglob=true
    fi
    for candidate in "${OUTPUT_DIR}"/.yt-dlp-aria2.????????; do
        [[ -e ${candidate} || -L ${candidate} ]] || continue
        engine_stderr "Warning: preserving legacy staging for manual inspection: ${candidate##*/}"
    done
    if [[ ${restore_failglob} == true ]]; then
        shopt -s failglob
    fi
}

# The engine and a planning or validation helper can receive different
# signals. Honour the engine's own request first, then preserve a helper
# interruption before translating ordinary failures into diagnostics.
preserve_validation_interrupt() {
    case $1 in
        129 | 130 | 143) exit "$1" ;;
        *) return 0 ;;
    esac
}

capture_media_probe() {
    local capture_file="${PRIVATE_ARIA2_METADATA}/probe.json"
    local capture_status=0
    PROBE_OUTPUT_FILE=${capture_file}
    # A redirection can fail before supervision records a new worker status.
    # shellcheck disable=SC2310
    LC_ALL=C run_supervised_command python3 -I -B "${PROCESS_SUPERVISOR}" \
        --timeout 15 --grace 2 -- ffprobe "$@" 2>/dev/null >"${capture_file}" || capture_status=$?
    if [[ -n ${REQUESTED_EXIT_STATUS} ]]; then
        exit "${REQUESTED_EXIT_STATUS}"
    fi
    ((capture_status == 0)) || return "${capture_status}"
    if ((DOWNLOAD_STATUS != 0)); then
        preserve_validation_interrupt "${DOWNLOAD_STATUS}"
        return "${DOWNLOAD_STATUS}"
    fi
    return 0
}

probe_media_summary() {
    local summary_variable=$1 media_path=$2
    local summary_value='' probe_status=0
    local probe_fields='format=start_time,duration:stream=codec_type:stream_disposition=attached_pic'
    if [[ ${ARTE_AUDIO_ONLY} == true ]]; then
        probe_fields='format=start_time,duration:stream=codec_type:stream_disposition:stream_tags'
    fi

    # shellcheck disable=SC2310 # Probe failures become explicit validation results.
    capture_media_probe -v error \
        -show_entries "${probe_fields}" \
        -of json \
        "${media_path}" || probe_status=$?
    # A child can return a timeout status before the supervisor's deadline.
    ((probe_status != 124 && probe_status != 137)) || return 124
    ((probe_status == 0)) || return 1
    if [[ ${ARTE_AUDIO_ONLY} == true ]]; then
        python3 -I -B "${ARTE_MEDIA_HELPER}" check-audio --probe "${PROBE_OUTPUT_FILE}" || {
            preserve_validation_interrupt "$?"
            return 1
        }
    fi
    summary_value=$(python3 -I -B -c '
import json
import sys
from decimal import Decimal, InvalidOperation, ROUND_DOWN, localcontext

try:
    payload = json.load(sys.stdin)
except (TypeError, ValueError, json.JSONDecodeError):
    raise SystemExit(2)

if not isinstance(payload, dict):
    raise SystemExit(2)
streams = payload.get("streams", [])
if not isinstance(streams, list):
    raise SystemExit(2)

audio_present = False
video_present = False
for stream in streams:
    if not isinstance(stream, dict):
        raise SystemExit(2)
    codec_type = stream.get("codec_type")
    if codec_type == "audio":
        audio_present = True
    elif codec_type == "video":
        # Only an explicit integer zero establishes content video. Check
        # every video, including any stream after a valid A/V pair.
        disposition = stream.get("disposition")
        if not isinstance(disposition, dict):
            raise SystemExit(2)
        attached_pic = disposition.get("attached_pic")
        if type(attached_pic) is not int or attached_pic not in (0, 1):
            raise SystemExit(2)
        if attached_pic == 0:
            video_present = True

# Missing timing data permits structural validation. A malformed section does not.
format_info = payload.get("format", {})
if not isinstance(format_info, dict):
    raise SystemExit(2)

limit = Decimal("9000000000000")
scale = Decimal(1000000)

def parse_microseconds(raw_value, *, require_positive):
    try:
        value = Decimal(str(raw_value))
    except (InvalidOperation, ValueError):
        return "-"
    if not value.is_finite() or value.copy_abs() > limit:
        return "-"
    if require_positive and value <= 0:
        return "-"
    # The bounded result has at most 19 integer digits. Rounding towards zero
    # preserves them even when the input has many more fractional digits.
    with localcontext(rounding=ROUND_DOWN):
        return str(int(value * scale))

start_microseconds = parse_microseconds(
    format_info.get("start_time"),
    require_positive=False,
)
duration_microseconds = parse_microseconds(
    format_info.get("duration"),
    require_positive=True,
)

print(
    "true" if video_present else "false",
    "true" if audio_present else "false",
    start_microseconds,
    duration_microseconds,
)
' 2>/dev/null <"${PROBE_OUTPUT_FILE}") || {
        preserve_validation_interrupt "$?"
        return 1
    }
    printf -v "${summary_variable}" '%s' "${summary_value}"
}

probe_duration_microseconds() {
    # FFprobe durations use ASCII decimal fields regardless of the caller locale.
    local LC_ALL=C
    local probe_duration_output_variable=$1
    local media_path=$2
    local probe_duration=''
    local probe_size=''
    local probe_seconds=''
    local probe_fraction=''
    local probe_duration_microseconds=''
    local seconds_bound_comparison=1

    # Compare bytes on the same descriptor. Bash read skips NUL, and a
    # partial first line or a second record must not supply a duration.
    # shellcheck disable=SC2310 # Missing duration remains an explicit unknown.
    if capture_media_probe -v error -show_entries format=duration \
        -of default=noprint_wrappers=1:nokey=1 "${media_path}" \
        && {
            probe_size=$(stat -Lc '%s' -- /proc/self/fd/0) \
                && IFS= read -r probe_duration \
                && [[ ${probe_size} == "$((${#probe_duration} + 1))" ]]
        } 2>/dev/null <"${PROBE_OUTPUT_FILE}"; then
        if [[ ${probe_duration} =~ ^([0-9]+)(\.([0-9]+))?$ ]]; then
            probe_seconds=${BASH_REMATCH[1]}
            probe_fraction=${BASH_REMATCH[3]:-0}
            normalize_decimal_component probe_seconds "${probe_seconds}"
            compare_decimal_components \
                seconds_bound_comparison "${probe_seconds}" '9000000000000'
            # Bound the entire decimal before dropping sub-microsecond digits.
            if ((seconds_bound_comparison < 0)) \
                || { ((seconds_bound_comparison == 0)) && [[ ${probe_fraction} != *[1-9]* ]]; }; then
                probe_fraction="${probe_fraction}000000"
                probe_fraction=${probe_fraction:0:6}
                probe_duration_microseconds=$((\
                    10#${probe_seconds} * 1000000 + 10#${probe_fraction}))
            fi
        fi
    fi

    printf -v "${probe_duration_output_variable}" '%s' \
        "${probe_duration_microseconds}"
    return 0
}

validate_stream_tail_reaches_target() {
    local media_path=$1
    local selector=$2
    local seek_seconds=$3
    local target_seconds=$4
    local probe_status=0 parser_status=0

    # Exit status contract:
    #   0 = the selected stream reaches the acceptance threshold
    #   1 = probe succeeded but the selected stream ends before the threshold
    #   2 = FFprobe/parser failure; fail closed
    # shellcheck disable=SC2310 # Probe failures become explicit validation results.
    capture_media_probe -v error \
        -read_intervals "${seek_seconds}%${PROBE_INTERVAL_END}" \
        -select_streams "${selector}" \
        -show_packets \
        -show_entries packet=pts_time,dts_time,duration_time \
        -of json \
        "${media_path}" || probe_status=$?
    ((probe_status == 0)) || return 2
    python3 -I -B -c '
import json
import sys
from decimal import Decimal, InvalidOperation, Overflow, ROUND_FLOOR, getcontext

# The threshold has at most 19 significant digits. Rounding an endpoint up
# could accept a packet ending strictly before that representable threshold.
getcontext().rounding = ROUND_FLOOR
threshold = Decimal(sys.argv[1])
try:
    payload = json.load(sys.stdin)
except (TypeError, ValueError, json.JSONDecodeError):
    raise SystemExit(2)

if not isinstance(payload, dict):
    raise SystemExit(2)
packets = payload.get("packets")
if not isinstance(packets, list) or any(not isinstance(packet, dict) for packet in packets):
    raise SystemExit(2)

for packet in packets:
    raw_timestamp = packet.get("pts_time")
    if raw_timestamp in (None, "N/A"):
        raw_timestamp = packet.get("dts_time")
    if raw_timestamp in (None, "N/A"):
        continue

    try:
        timestamp = Decimal(str(raw_timestamp))
    except (InvalidOperation, ValueError):
        continue
    if not timestamp.is_finite():
        continue

    packet_duration = Decimal(0)
    raw_duration = packet.get("duration_time")
    if raw_duration not in (None, "N/A"):
        try:
            candidate = Decimal(str(raw_duration))
            if candidate.is_finite() and candidate > 0:
                packet_duration = candidate
        except (InvalidOperation, ValueError):
            pass

    try:
        endpoint = timestamp + packet_duration
    except Overflow:
        raise SystemExit(2)
    if endpoint >= threshold:
        raise SystemExit(0)

# Reserve a distinct internal result for an observed short stream.
# A failed input redirection or interpreter error can also return 1.
raise SystemExit(3)
' "${target_seconds}" 2>/dev/null <"${PROBE_OUTPUT_FILE}" || parser_status=$?
    preserve_validation_interrupt "${parser_status}"
    case ${parser_status} in
        0) return 0 ;;
        3) return 1 ;;
        *) return 2 ;;
    esac
}

validate_media_tail_consistency() {
    local media_path=$1
    local mode=$2
    local start_microseconds=$3
    local duration_microseconds=$4
    local tolerance_microseconds=0
    local target_microseconds=0
    local seek_microseconds=0
    local max_positive_start=0
    local target_seconds=''
    local seek_seconds=''
    local tail_probe_status=0

    MEDIA_TAIL_VALIDATION_REASON=''

    [[ ${start_microseconds} =~ ^-?[0-9]+$ ]] || return 0
    [[ ${duration_microseconds} =~ ^[1-9][0-9]*$ ]] || return 0

    tolerance_microseconds=$((duration_microseconds / 50))
    if ((tolerance_microseconds < 1000000)); then
        tolerance_microseconds=1000000
    fi
    if ((duration_microseconds <= tolerance_microseconds)); then
        return 0
    fi

    target_microseconds=$((duration_microseconds - tolerance_microseconds))

    if ((start_microseconds > 0)); then
        max_positive_start=$((9000000000000000000 - target_microseconds))
        if ((start_microseconds > max_positive_start)); then
            return 0
        fi
    fi
    target_microseconds=$((start_microseconds + target_microseconds))
    if ((target_microseconds <= 0)); then
        return 0
    fi

    seek_microseconds=$((target_microseconds - 10000000))
    if ((seek_microseconds < 0)); then
        seek_microseconds=0
    fi

    printf -v target_seconds '%d.%06d' \
        "$((target_microseconds / 1000000))" \
        "$((target_microseconds % 1000000))"
    printf -v seek_seconds '%d.%06d' \
        "$((seek_microseconds / 1000000))" \
        "$((seek_microseconds % 1000000))"

    case ${mode} in
        video)
            validate_stream_tail_reaches_target \
                "${media_path}" 'V:0' "${seek_seconds}" "${target_seconds}"
            tail_probe_status=$?
            case ${tail_probe_status} in
                0) return 0 ;;
                1) ;;
                *)
                    MEDIA_TAIL_VALIDATION_REASON='probe-tail-error'
                    return 1
                    ;;
            esac

            validate_stream_tail_reaches_target \
                "${media_path}" 'a:0' "${seek_seconds}" "${target_seconds}"
            tail_probe_status=$?
            if ((tail_probe_status != 0)); then
                if ((tail_probe_status == 1)); then
                    MEDIA_TAIL_VALIDATION_REASON='tail-inconsistent'
                else
                    MEDIA_TAIL_VALIDATION_REASON='probe-tail-error'
                fi
                return 1
            fi
            return 0
            ;;
        audio)
            validate_stream_tail_reaches_target \
                "${media_path}" 'a:0' "${seek_seconds}" "${target_seconds}"
            tail_probe_status=$?
            if ((tail_probe_status != 0)); then
                if ((tail_probe_status == 1)); then
                    MEDIA_TAIL_VALIDATION_REASON='tail-inconsistent'
                else
                    MEDIA_TAIL_VALIDATION_REASON='probe-tail-error'
                fi
                return 1
            fi
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

report_arte_probe_stop() {
    engine_stderr '[MEDIA_VALIDATION] Track verification stopped. A timeout or an early process exit is possible. Inspect the media and available storage before retrying.'
}

validate_arte_media_file() {
    local media_path=$1
    local phase=${2:-final}
    local probe_file="${PRIVATE_ARIA2_METADATA}/arte-probe-${phase}.json"
    local -a validation_options=(--components "${ARTE_COMPONENT_RECORDS}")
    local -a probe_options=()

    if [[ ${phase} == source ]]; then
        validation_options+=(--source)
        probe_options+=(--source)
    else
        validation_options+=(--baseline "${PRIVATE_ARIA2_METADATA}/arte-probe-source.json")
        if [[ -n ${ARTE_SUBTITLE_REFERENCE} ]]; then
            validation_options+=(--reference "${ARTE_SUBTITLE_REFERENCE}")
            probe_options+=(--reference "${ARTE_SUBTITLE_REFERENCE}")
        fi
    fi
    FINAL_MEDIA_VALIDATION_REASON=track-validation
    run_supervised_command python3 -I -B "${PROCESS_SUPERVISOR}" \
        --timeout 2400 --grace 2 -- python3 -I -B "${ARTE_MEDIA_HELPER}" probe \
        --expected "${ARTE_EXPECTATION}" --input "${media_path}" --output "${probe_file}" \
        "${probe_options[@]}"
    if [[ ${SHUTDOWN_REQUESTED} == true ]]; then
        exit "${REQUESTED_EXIT_STATUS:-143}"
    fi
    if ((DOWNLOAD_STATUS != 0)); then
        preserve_validation_interrupt "${DOWNLOAD_STATUS}"
        if ((DOWNLOAD_STATUS == 124 || DOWNLOAD_STATUS == 137)); then
            FINAL_MEDIA_VALIDATION_REASON=probe-timeout
        fi
        return 1
    fi
    python3 -I -B "${ARTE_MEDIA_HELPER}" validate --expected "${ARTE_EXPECTATION}" \
        --plan "${PRIVATE_ARIA2_PLAN}" --probe "${probe_file}" \
        "${validation_options[@]}" || {
        preserve_validation_interrupt "$?"
        return 1
    }
    FINAL_MEDIA_VALIDATION_REASON=ok
}

validate_final_media_file() {
    local final_path=$1
    local mode=$2
    local media_summary=''
    local video_present=false
    local audio_present=false
    local start_microseconds='-'
    local duration_microseconds='-'
    # Match the probe's bound before the tail check uses Bash arithmetic.
    local magnitude='([123456789][0123456789]{0,17}|[12345678][0123456789]{18}|9000000000000000000)'
    local media_summary_status=0
    local tail_status=0

    FINAL_MEDIA_VALIDATION_REASON='unknown'
    if [[ ! -f ${final_path} || ! -s ${final_path} ]]; then
        FINAL_MEDIA_VALIDATION_REASON='missing-or-empty-file'
        return 1
    fi
    if [[ ${ARTE_ENABLED} == true ]]; then
        validate_arte_media_file "${final_path}" final
        return $?
    fi

    # probe_media_summary supervises the probe before parsing; failure is
    # deliberately converted into a stable validation reason.
    # shellcheck disable=SC2310
    probe_media_summary media_summary "${final_path}" \
        || media_summary_status=$?
    if ((media_summary_status != 0)); then
        if ((media_summary_status == 124)); then
            FINAL_MEDIA_VALIDATION_REASON='probe-timeout'
        else
            FINAL_MEDIA_VALIDATION_REASON='probe-error'
        fi
        return 1
    fi
    if ! IFS=' ' read -r video_present audio_present start_microseconds duration_microseconds <<<"${media_summary}" \
        || [[ ${media_summary} != "${video_present} ${audio_present} ${start_microseconds} ${duration_microseconds}" ]] \
        || [[ ${video_present} != true && ${video_present} != false ]] \
        || [[ ${audio_present} != true && ${audio_present} != false ]] \
        || [[ ! ${start_microseconds} =~ ^(-|0|-?${magnitude})$ ]] \
        || [[ ! ${duration_microseconds} =~ ^(-|0|${magnitude})$ ]]; then
        FINAL_MEDIA_VALIDATION_REASON='probe-error'
        return 1
    fi

    case ${mode} in
        video)
            if [[ ${video_present} != true ]]; then
                FINAL_MEDIA_VALIDATION_REASON='missing-content-video'
                return 1
            fi
            if [[ ${audio_present} != true ]]; then
                FINAL_MEDIA_VALIDATION_REASON='missing-audio'
                return 1
            fi
            ;;
        audio)
            if [[ ${audio_present} != true ]]; then
                FINAL_MEDIA_VALIDATION_REASON='missing-audio'
                return 1
            fi
            if [[ ${video_present} != false ]]; then
                FINAL_MEDIA_VALIDATION_REASON='unexpected-content-video'
                return 1
            fi
            ;;
        *)
            FINAL_MEDIA_VALIDATION_REASON='invalid-mode'
            return 2
            ;;
    esac

    validate_media_tail_consistency \
        "${final_path}" "${mode}" \
        "${start_microseconds}" "${duration_microseconds}"
    tail_status=$?
    if ((tail_status != 0)); then
        FINAL_MEDIA_VALIDATION_REASON=${MEDIA_TAIL_VALIDATION_REASON:-tail-inconsistent}
        return 1
    fi
    FINAL_MEDIA_VALIDATION_REASON='ok'
    return 0
}

normalize_path_record() {
    local LC_ALL=C
    local record_file=$1
    local output_dir=$2
    local candidate=''
    local final_path=''
    local record_size=''
    local bytes=0

    # Bash read discards NUL. Count the bytes and actual LF delimiters so
    # a shortened record cannot silently name a different existing file.
    [[ -f ${record_file} && -s ${record_file} ]] || return 1
    record_size=$(LC_ALL=C stat -Lc '%s' -- "${record_file}" 2>/dev/null) || return 1
    # A loop's status loses the final read error, even with errexit.
    while :; do
        IFS= read -r candidate || {
            (($? == 1)) || return 1
            break
        }
        bytes=$((bytes + ${#candidate} + 1))
        if [[ -n ${candidate} ]]; then
            final_path=${candidate}
        fi
    done <"${record_file}" || return 1
    if [[ -n ${candidate} ]]; then
        bytes=$((bytes + ${#candidate}))
        final_path=${candidate}
    fi
    test "${bytes}" = "${record_size}" || return 1

    # A reported symlink cannot authorize remux or cleanup of its target.
    [[ -n ${final_path} && ! -L ${final_path} ]] || return 1
    if ! final_path=$(realpath -e -- "${final_path}" 2>/dev/null && printf '.') \
        || [[ ${final_path} != /*$'\n.' ]]; then
        return 1
    fi
    final_path=${final_path%$'\n.'}
    [[ ${final_path} != *$'\n'* && ${final_path} != *$'\r'* &&
        -f ${final_path} && ! -L ${final_path} ]] || return 1
    # The directory boundary must stay byte-exact under nocasematch.
    [[ ${output_dir} == / ]] || test "${final_path:0:${#output_dir}+1}" = "${output_dir}/" || return 1

    printf '%s\n' "${final_path}" >"${record_file}" || return 2
    return 0
}

# Parse only the public CLI surface. Semantic URL/mode validation is kept in
# dedicated phases so main() remains an orchestration function.
parse_arguments() {
    OUTPUT_DIR=''
    MODE='video'
    MACHINE_PROGRESS=false
    YOUTUBE_HLS_FIREFOX=false
    RESULT_FILE=''
    URL_FILE=''
    URL=''
    IS_YOUTUBE_URL=false
    POSITIONAL_ARGUMENTS=()

    while (($# > 0)); do
        case $1 in
            -h | --help)
                usage
                exit 0
                ;;
            -V | --version)
                printf '%s version %s\n' "${SCRIPT_NAME}" "${VERSION}"
                exit 0
                ;;
            -o | --output-dir)
                require_value "$1" "${2-}"
                OUTPUT_DIR=$2
                shift 2
                ;;
            --output-dir=*)
                OUTPUT_DIR=${1#*=}
                require_value '--output-dir' "${OUTPUT_DIR}"
                shift
                ;;
            -m | --mode)
                require_value "$1" "${2-}"
                MODE=$2
                shift 2
                ;;
            --mode=*)
                MODE=${1#*=}
                require_value '--mode' "${MODE}"
                shift
                ;;
            --machine-progress)
                MACHINE_PROGRESS=true
                shift
                ;;
            --track-catalog | --arte-catalog)
                require_value "$1" "${2-}"
                ARTE_CATALOG=$2
                shift 2
                ;;
            --track-selection | --arte-selection)
                require_value "$1" "${2-}"
                ARTE_SELECTION=$2
                shift 2
                ;;
            --tracks-auto | --all-tracks | --arte-all | --arte-original-fr)
                if [[ -n ${ARTE_PRESET} ]]; then
                    error 'choose only one track preset.'
                    exit 64
                fi
                if [[ $1 == --arte-all || $1 == --all-tracks ]]; then
                    ARTE_PRESET=all
                elif [[ $1 == --tracks-auto ]]; then
                    ARTE_PRESET=auto
                else
                    ARTE_PRESET=original-fr
                fi
                shift
                ;;
            --no-subtitles)
                ARTE_NO_SUBTITLES=true
                shift
                ;;
            --youtube-hls-firefox)
                YOUTUBE_HLS_FIREFOX=true
                shift
                ;;
            --result-file)
                require_value "$1" "${2-}"
                RESULT_FILE=$2
                shift 2
                ;;
            --result-file=*)
                RESULT_FILE=${1#*=}
                require_value '--result-file' "${RESULT_FILE}"
                shift
                ;;
            --url-file)
                require_value "$1" "${2-}"
                URL_FILE=$2
                shift 2
                ;;
            --url-file=*)
                URL_FILE=${1#*=}
                require_value '--url-file' "${URL_FILE}"
                shift
                ;;
            --)
                shift
                POSITIONAL_ARGUMENTS+=("$@")
                break
                ;;
            -*)
                # An unsupported spelling may contain a request URL or
                # arbitrary text. Only echo a conventional option name.
                local option_name=${1%%=*}
                if [[ ${option_name} =~ ^--?[abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-]+$ ]]; then
                    # A short option can have a value attached without an equals sign.
                    if [[ ${option_name} != --* ]]; then
                        option_name=${option_name:0:2}
                        case ${option_name} in
                            -h | -V | -m | -o) exit_usage_error "unsupported option form: ${option_name}" ;;
                            *) ;;
                        esac
                    fi
                    exit_usage_error "unknown option: ${option_name}"
                fi
                exit_usage_error 'unknown option'
                ;;
            *)
                POSITIONAL_ARGUMENTS+=("$1")
                shift
                ;;
        esac
    done
}

# DNS host matching must use ASCII case folding, including under Turkish locales.
normalize_url_host() {
    local LC_ALL=C
    URL_HOST=${URL_HOST,,}
}

# File admission needs Python before the complete runtime preflight.
require_engine_command() {
    local command_name=$1
    if ! command -v "${command_name}" >/dev/null 2>&1; then
        error "required command \"${command_name}\" was not found."
        engine_stderr '[DEPENDENCY_MISSING] Dependency check failed. Install the package providing the command named above, then retry.'
        exit 127
    fi
}

# Resolve the single URL from argv or its private file and classify its host.
resolve_requested_url() {
    local url_control_pattern=$'[\001-\037\177]'
    local request_status=0
    local url_authority=''

    if [[ -n ${URL_FILE} ]]; then
        if ((${#POSITIONAL_ARGUMENTS[@]} != 0)); then
            error 'do not combine --url-file with a positional URL.'
            exit 2
        fi
        if [[ -L ${URL_FILE} || ! -f ${URL_FILE} || ! -r ${URL_FILE} ]]; then
            error 'the URL file must be a readable regular file and not a symbolic link.'
            exit 2
        fi
        require_engine_command python3
        # Bind admission and the complete read to one open file. A Bash read
        # alone cannot distinguish a final unterminated line from a read error.
        URL=$(
            python3 -I -S -B - "${URL_FILE}" <<'PY_PRIVATE_REQUEST'
import os
import stat
import sys


def open_request(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)


try:
    with open(sys.argv[1], "rb", opener=open_request) as request:
        info = os.fstat(request.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise SystemExit(1)
        if info.st_uid != os.geteuid():
            raise SystemExit(3)
        if info.st_mode & 0o077:
            raise SystemExit(4)
        line = request.readline()
        if b"\x00" in line or b"\x1f" in line:
            raise SystemExit(5)
        if not line or request.read(1):
            raise SystemExit(6)
        if len(line) != info.st_size:
            raise SystemExit(1)
    # The suffix survives command substitution and detects a missing tail.
    record = line.removesuffix(b"\n") + b"\x1f"
    if sys.stdout.buffer.write(record) != len(record):
        raise SystemExit(1)
    sys.stdout.buffer.flush()
except OSError:
    raise SystemExit(1) from None
PY_PRIVATE_REQUEST
        ) || request_status=$?
        case ${request_status} in
            0)
                if [[ ${URL} != *$'\037' ]]; then
                    error 'unable to read the complete URL file.'
                    exit 2
                fi
                URL=${URL%$'\037'}
                ;;
            3) error 'the URL file must be owned by the current user.' ;;
            4) error 'the URL file must not be accessible by group or other users.' ;;
            5) error 'the URL must not contain control characters.' ;;
            6) error 'the URL file must contain exactly one line.' ;;
            *) error 'unable to read the complete URL file.' ;;
        esac
        if ((request_status != 0)); then
            exit 2
        fi
    else
        if ((${#POSITIONAL_ARGUMENTS[@]} == 0)); then
            exit_usage_error 'a video URL is required.'
        fi
        if ((${#POSITIONAL_ARGUMENTS[@]} != 1)); then
            exit_usage_error 'exactly one video URL is required.'
        fi
        URL=${POSITIONAL_ARGUMENTS[0]}
    fi

    # Match the GUI's space class regardless of the invoking shell's locale.
    local LC_ALL=C.UTF-8
    if [[ ${URL} == *$'\n'* || ${URL} == *$'\r'* ]]; then
        error 'the URL must not contain line breaks.'
        exit 2
    fi
    if [[ ${URL} =~ ${url_control_pattern} ]]; then
        error 'the URL must not contain control characters.'
        exit 2
    fi
    if [[ ! ${URL} =~ ^https?://[^[:space:]]+$ ]]; then
        error 'provide a URL beginning with http:// or https://.'
        exit 2
    fi

    url_authority=${URL#*://}
    url_authority=${url_authority%%/*}
    url_authority=${url_authority%%\?*}
    url_authority=${url_authority%%\#*}
    if [[ ${url_authority} == *@* ]]; then
        error 'URLs containing user information are not accepted.'
        exit 2
    fi
    URL_HOST=${url_authority%%:*}
    normalize_url_host
    URL_HOST=${URL_HOST%.}
    case ${URL_HOST} in
        youtube.com | *.youtube.com | youtu.be | *.youtu.be | \
            youtube-nocookie.com | *.youtube-nocookie.com)
            IS_YOUTUBE_URL=true
            ;;
        *)
            IS_YOUTUBE_URL=false
            ;;
    esac
    readonly URL_HOST IS_YOUTUBE_URL
}

# Validate option combinations after URL classification is available.
validate_mode_selection() {
    case ${MODE} in
        video | audio) ;;
        *)
            error '--mode must be video or audio.'
            exit 2
            ;;
    esac

    # Reject an incompatible explicit profile before inferring any track preset.
    if [[ ${YOUTUBE_HLS_FIREFOX} == true ]]; then
        if [[ ${MODE} != video ]]; then
            error '--youtube-hls-firefox is available only with --mode video.'
            exit 2
        fi

        if [[ ${IS_YOUTUBE_URL} != true ]]; then
            error '--youtube-hls-firefox requires a YouTube URL.'
            exit 2
        fi
    fi

    if [[ ${ARTE_NO_SUBTITLES} == true ]]; then
        if [[ -n ${ARTE_CATALOG}${ARTE_SELECTION} || ${ARTE_PRESET} == original-fr ]]; then
            error '--no-subtitles cannot override a structured selection or the legacy subtitle preset.'
            exit 64
        fi
        ARTE_PRESET=${ARTE_PRESET:-auto}
    fi
    # A missing track option must not reopen an unfiltered extractor fallback.
    # Preserve the ordinary CLI default of no subtitles.
    if [[ -z ${ARTE_CATALOG}${ARTE_SELECTION}${ARTE_PRESET} ]]; then
        case ${URL_HOST} in
            arte.tv | *.arte.tv)
                if [[ ${MODE} == audio ]]; then
                    ARTE_AUDIO_ONLY=true
                else
                    ARTE_PRESET=auto
                    ARTE_NO_SUBTITLES=true
                fi
                ;;
            *) ;;
        esac
    fi
    if [[ -n ${ARTE_CATALOG}${ARTE_SELECTION}${ARTE_PRESET} ]]; then
        if [[ ${MODE} != video || ${YOUTUBE_HLS_FIREFOX} == true ]]; then
            error 'track selection requires the ordinary video profile.'
            exit 64
        fi
        case ${URL_HOST} in
            arte.tv | *.arte.tv) ;;
            *)
                error 'track selection is not supported for this site.'
                exit 64
                ;;
        esac
        if [[ -n ${ARTE_PRESET} && -n ${ARTE_SELECTION} ]] \
            || [[ -n ${ARTE_CATALOG} && -z ${ARTE_SELECTION} ]]; then
            error 'combine --track-catalog with --track-selection, or use one track preset.'
            exit 64
        fi
        ARTE_ENABLED=true
    fi
}

is_supported_download_platform() (
    local machine='' rpm_arch=''
    grep -Eqx 'ID=(fedora|"fedora")' /etc/os-release || return 1
    grep -Eqx 'VERSION_ID=(45|"45")' /etc/os-release || return 1
    machine=$(uname -m) || return 1
    rpm_arch=$(rpm --eval '%{_arch}') || return 1
    [[ ${machine} == x86_64 && ${rpm_arch} == x86_64 ]]
)

# Resolve required commands, adjacent helpers, and managed runtime executables.
initialize_runtime_dependencies() {
    local command_name
    local script_path
    local script_dir
    local runtime_manager
    local runtime_action
    local pending_attestation='' attestation_attributes=''
    local attestation_fd
    local runtime_status=0

    # shellcheck disable=SC2310 # Both managed and external runtimes require this platform.
    if ! is_supported_download_platform; then
        error 'downloads require Fedora 45 x86_64.'
        exit 69
    fi

    for command_name in aria2c env ffmpeg ffprobe python3 sed stdbuf tr realpath grep ln mktemp mv rm rmdir chmod flock mkdir sha256sum stat setsid sleep timeout find; do
        require_engine_command "${command_name}"
    done
    check_env_capabilities
    check_setsid_capabilities

    script_path=$(realpath -e -- "${BASH_SOURCE[0]}") || {
        error 'unable to resolve the engine path.'
        exit 66
    }
    script_dir=${script_path%/*}
    if [[ ! -f ${script_dir}/private-process-signals.sh || -L ${script_dir}/private-process-signals.sh || ! -r ${script_dir}/private-process-signals.sh ]]; then
        error 'process signal library is missing or unsafe.'
        exit 66
    fi
    # shellcheck source=private-process-signals.sh
    source "${script_dir}/private-process-signals.sh" || exit 66
    runtime_manager="${script_dir}/runtime-manager.sh"
    PRIVATE_ARIA2_HELPER="${script_dir}/private-aria2-plan.py"
    ARTE_TRACKS_HELPER="${script_dir}/private-art-tracks.py"
    ARTE_MEDIA_HELPER="${script_dir}/private-art-media.py"
    ARTE_SUBTITLES_HELPER="${script_dir}/private-art-subtitle.py"
    if [[ ${ARTE_ENABLED} == true || ${ARTE_AUDIO_ONLY} == true ]]; then
        for command_name in "${ARTE_TRACKS_HELPER}" "${ARTE_MEDIA_HELPER}" "${ARTE_SUBTITLES_HELPER}"; do
            if [[ ! -f ${command_name} || -L ${command_name} || ! -r ${command_name} ]]; then
                error 'a track helper is missing or unsafe.'
                exit 66
            fi
        done
    fi

    if [[ -L ${PRIVATE_ARIA2_HELPER} ||
        ! -f ${PRIVATE_ARIA2_HELPER} ||
        ! -r ${PRIVATE_ARIA2_HELPER} ]]; then
        error "private aria2 helper is missing or unsafe: ${PRIVATE_ARIA2_HELPER}"
        exit 66
    fi
    PROCESS_SUPERVISOR="${script_dir}/private-process-supervisor.py"
    if [[ ! -f ${PROCESS_SUPERVISOR} || -L ${PROCESS_SUPERVISOR} || ! -r ${PROCESS_SUPERVISOR} ]]; then
        error 'the timed-command supervisor is missing or unsafe.'
        exit 66
    fi
    readonly PROCESS_SUPERVISOR
    readonly PRIVATE_ARIA2_HELPER
    if ! python3 -I -B "${PROCESS_SUPERVISOR}" --check-capabilities; then
        error 'Linux process supervision is unavailable; refusing to start a download.'
        exit 69
    fi

    if [[ ${YTDLP_ARIA2_SKIP_RUNTIME_UPDATE:-0} == 1 ]]; then
        YTDLP_BIN=${YTDLP_ARIA2_YTDLP_BIN:-$(command -v yt-dlp 2>/dev/null || true)}
        DENO_BIN=${YTDLP_ARIA2_DENO_BIN:-$(command -v deno 2>/dev/null || true)}
    else
        if [[ ! -x ${runtime_manager} ]]; then
            error "runtime manager is missing: ${runtime_manager}"
            exit 66
        fi
        runtime_action='update'
        case ${YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE:-1} in
            1 | '') ;;
            0) runtime_action='require' ;;
            *)
                error 'YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE must be 0 or 1.'
                exit 64
                ;;
        esac
        # shellcheck disable=SC2310 # Failure becomes a bounded setup diagnostic.
        if ! resolve_lock_root OUTPUT_LOCK_ROOT true || [[ -z ${OUTPUT_LOCK_ROOT} ]]; then
            error 'unable to resolve the runtime-attestation directory.'
            exit 73
        fi
        # Failed allocation can still print a path. Keep it out of both
        # the runtime redirection and EXIT cleanup until ownership is clear.
        begin_signal_registration
        if ! pending_attestation=$(mktemp \
            --tmpdir="${OUTPUT_LOCK_ROOT}" \
            '.runtime-attestation.XXXXXXXX') \
            || [[ ${pending_attestation%/*} != "${OUTPUT_LOCK_ROOT}" ||
                ${pending_attestation##*/} != .runtime-attestation.???????? ||
                -L ${pending_attestation} || ! -f ${pending_attestation} ]] \
            || ! attestation_attributes=$(LC_ALL=C stat -c '%u:%a:%h:%s:%d:%i' -- "${pending_attestation}" 2>/dev/null) \
            || [[ ! ${attestation_attributes} =~ ^${EUID}:600:1:0:([0123456789]+:[0123456789]+)$ ]]; then
            finish_signal_registration
            error 'unable to create the private runtime attestation file.'
            exit 70
        fi
        RUNTIME_ATTESTATION_IDENTITY=${BASH_REMATCH[1]}
        RUNTIME_ATTESTATION_TMP=${pending_attestation}
        finish_signal_registration
        if ! { exec {attestation_fd}>"${RUNTIME_ATTESTATION_TMP}"; } 2>/dev/null; then
            error 'unable to open the private runtime attestation file.'
            exit 70
        fi
        run_supervised_command \
            "${runtime_manager}" prepare "${runtime_action}" \
            1>&"${attestation_fd}" {attestation_fd}>&-
        close_supervised_capture "${attestation_fd}"
        runtime_status=${DOWNLOAD_STATUS}
        if ((runtime_status != 0)); then
            if [[ ${SHUTDOWN_REQUESTED} == true ]]; then
                exit "${REQUESTED_EXIT_STATUS:-143}"
            fi
            error 'unable to initialize the managed yt-dlp and Deno runtimes.'
            exit 69
        fi
        # shellcheck disable=SC2310 # The parser checks every assignment and reports bounded diagnostics.
        if ! parse_managed_runtime_attestation "${RUNTIME_ATTESTATION_TMP}"; then
            error 'unable to resolve the attested managed runtimes.'
            exit 69
        fi
        # shellcheck disable=SC2310 # Preserve the first failure even if EXIT can retry successfully.
        remove_recorded_private_aria2_sensitive_file \
            "${RUNTIME_ATTESTATION_TMP}" "${RUNTIME_ATTESTATION_IDENTITY}" || {
            runtime_status=$?
            error 'unable to confirm initial removal of the private runtime attestation.'
            exit "${runtime_status}"
        }
        RUNTIME_ATTESTATION_TMP=''
        RUNTIME_ATTESTATION_IDENTITY=''
    fi
    readonly YTDLP_BIN DENO_BIN MANAGED_RUNTIME_ATTESTED
    readonly MANAGED_YTDLP_VERSION MANAGED_DENO_VERSION

    if [[ ! -x ${YTDLP_BIN} ]]; then
        error 'the selected yt-dlp runtime is not executable.'
        exit 127
    fi

    # Keep this as a simple command: placing it in an if/|| context would disable
    # errexit inside the function body under Bash's documented rules.
    check_runtime_compatibility
    readonly ARIA2_SUPPORTS_NO_NETRC
    readonly ARIA2_HTTPS_DIRECT_SAFE
}

# A canonical directory chain may cross a shared location such as /tmp only
# when sticky-bit ownership rules prevent another user from replacing its
# descendants. This makes later pathname-based private staging safe against a
# different UID without excluding root-owned system parents or user mounts.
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

# Canonicalize and lock the destination before creating any transfer state.
prepare_output_directory() {
    local storage=''
    local opened_identity=''
    local literal_dollar='%(id&$|$)s'
    if [[ -z ${OUTPUT_DIR} ]]; then
        OUTPUT_DIR=${PWD}
    fi

    if [[ ${OUTPUT_DIR} == *$'\n'* || ${OUTPUT_DIR} == *$'\r'* ]]; then
        error 'the destination path must not contain line breaks.'
        exit 2
    fi

    if [[ ! -d ${OUTPUT_DIR} ]]; then
        error "destination directory does not exist: ${OUTPUT_DIR}"
        exit 1
    fi

    # Keep any LF in the target name distinct from realpath's line ending.
    if ! OUTPUT_DIR=$(realpath -e -- "${OUTPUT_DIR}" && printf '.') \
        || [[ ${OUTPUT_DIR} != /*$'\n.' ]]; then
        error 'unable to resolve the destination directory.'
        exit 1
    fi
    OUTPUT_DIR=${OUTPUT_DIR%$'\n.'}
    if [[ ${OUTPUT_DIR} == *$'\n'* || ${OUTPUT_DIR} == *$'\r'* ]]; then
        error 'the destination path must not contain line breaks.'
        exit 2
    fi
    FINAL_OUTPUT_DIR=${OUTPUT_DIR}
    readonly FINAL_OUTPUT_DIR
    if [[ ! -w ${OUTPUT_DIR} || ! -x ${OUTPUT_DIR} ]]; then
        error "destination directory is not writable: ${OUTPUT_DIR}"
        exit 13
    fi
    # Record the chosen media directory before selecting any local workspace.
    # shellcheck disable=SC2310 # A changed directory cannot receive a result.
    if ! exec {FINAL_OUTPUT_FD}<"${OUTPUT_DIR}" \
        || ! get_path_identity FINAL_OUTPUT_IDENTITY "${OUTPUT_DIR}" directory \
        || ! opened_identity=$(LC_ALL=C stat -Lc '%d:%i' -- "/proc/${BASHPID}/fd/${FINAL_OUTPUT_FD}") \
        || [[ ${opened_identity} != "${FINAL_OUTPUT_IDENTITY}" ]]; then
        error 'unable to authenticate the destination directory.'
        exit 73
    fi
    readonly FINAL_OUTPUT_IDENTITY
    acquire_output_lock "${OUTPUT_DIR}"

    # Exit 1 alone can also mean the interpreter failed before inspection.
    # shellcheck disable=SC2310 # Capture the helper status before selecting a workspace.
    capture_aria2_reply storage media-local-safe --output-dir "${OUTPUT_DIR}" --print-verdict || {
        preserve_validation_interrupt "$?"
        error 'unable to select the media workspace.'
        exit 73
    }
    if [[ ${storage} == local ]]; then
        report_abandoned_private_aria2_staging
    else
        local media_root=''
        # shellcheck disable=SC2310 # An invalid disk-root reply forbids workspace creation.
        capture_aria2_reply media_root private-root --disk || {
            preserve_validation_interrupt "$?"
            error 'this destination requires a private local disk workspace, but none is usable.'
            exit 73
        }
        begin_signal_registration
        if ! MEDIA_WORKSPACE=$(mktemp -d --tmpdir="${media_root}" '.media-work.XXXXXXXX'); then
            finish_signal_registration
            error 'unable to create a private local media workspace.'
            exit 73
        fi
        # shellcheck disable=SC2310 # Register the new exclusive directory before replaying signals.
        if ! exec {MEDIA_WORKSPACE_FD}<"${MEDIA_WORKSPACE}" \
            || ! get_path_identity MEDIA_WORKSPACE_IDENTITY "${MEDIA_WORKSPACE}" directory \
            || ! opened_identity=$(LC_ALL=C stat -Lc '%d:%i' -- "/proc/${BASHPID}/fd/${MEDIA_WORKSPACE_FD}") \
            || [[ ${opened_identity} != "${MEDIA_WORKSPACE_IDENTITY}" ]]; then
            # A pathname observed after open may identify a replacement, not
            # the allocated directory. It must not grant cleanup authority.
            MEDIA_WORKSPACE_IDENTITY=''
            finish_signal_registration
            error 'unable to authenticate the local media workspace.'
            exit 73
        fi
        finish_signal_registration
        OUTPUT_DIR=${MEDIA_WORKSPACE}
        if [[ ${MACHINE_PROGRESS} == true ]]; then
            printf '%s\n' 'YTDLP_STORAGE|local-disk'
        fi
        print_human_line 'The selected destination requires local disk staging. Media will be copied there after validation.'
        print_human_line "Local media workspace: ${MEDIA_WORKSPACE}"
        print_human_line 'Allow space for downloaded streams and merged/remuxed output on this local disk.'
        # Old destination staging has no authenticated identity in this session.
        # Never scan or delete similarly named residues on the shared filesystem.
    fi
    readonly OUTPUT_DIR
    OUTPUT_DIR_TEMPLATE=${OUTPUT_DIR//%/%%}
    # yt-dlp expands environment variables before its metadata templates. Emit
    # dollars during template evaluation, after escaping the literal percents.
    OUTPUT_DIR_TEMPLATE=${OUTPUT_DIR_TEMPLATE//\$/"${literal_dollar}"}
    readonly OUTPUT_DIR_TEMPLATE
}

# Create private path records and aria2/yt-dlp transfer metadata.
prepare_private_work_files() {
    local batch_path=''
    local result_name
    local result_parent
    local staging_marker_path
    local opened_identity=''

    begin_signal_registration
    if ! PRIVATE_ARIA2_METADATA=$(mktemp -d \
        --tmpdir="${OUTPUT_LOCK_ROOT}" '.yt-dlp-aria2.XXXXXXXX'); then
        finish_signal_registration
        error 'unable to create the local private metadata directory.'
        exit 73
    fi
    # shellcheck disable=SC2310 # Identity is registered before signal delivery.
    if ! exec {PRIVATE_ARIA2_METADATA_FD}<"${PRIVATE_ARIA2_METADATA}" \
        || ! get_path_identity PRIVATE_ARIA2_METADATA_IDENTITY \
            "${PRIVATE_ARIA2_METADATA}" directory \
        || ! opened_identity=$(LC_ALL=C stat -Lc '%d:%i' -- "/proc/${BASHPID}/fd/${PRIVATE_ARIA2_METADATA_FD}") \
        || [[ ${opened_identity} != "${PRIVATE_ARIA2_METADATA_IDENTITY}" ]]; then
        PRIVATE_ARIA2_METADATA_IDENTITY=''
        finish_signal_registration
        error 'unable to authenticate the local private metadata directory.'
        exit 73
    fi
    finish_signal_registration
    staging_marker_path="${PRIVATE_ARIA2_METADATA}/${PRIVATE_ARIA2_STAGING_MARKER}"
    printf '%s\n' "${PRIVATE_ARIA2_STAGING_MARKER_VALUE}" >"${staging_marker_path}"
    # Firefox extraction makes its own temporary cookie database copies.
    # Override ambient locations only after the shared allocator has validated
    # this local private root; downstream tools inherit the same confinement.
    export TMPDIR="${PRIVATE_ARIA2_METADATA}"
    export TMP="${PRIVATE_ARIA2_METADATA}" TEMP="${PRIVATE_ARIA2_METADATA}"

    if [[ -n ${RESULT_FILE} ]]; then
        if [[ ${RESULT_FILE} == *$'\n'* || ${RESULT_FILE} == *$'\r'* ]]; then
            error 'the result-file path must not contain line breaks.'
            exit 2
        fi

        result_parent=${RESULT_FILE%/*}
        result_name=${RESULT_FILE##*/}
        if [[ ${result_parent} == "${RESULT_FILE}" ]]; then
            result_parent='.'
        elif [[ -z ${result_parent} ]]; then
            result_parent='/'
        fi

        if [[ -z ${result_name} || ${result_name} == . || ${result_name} == .. ]] \
            || ! result_parent=$(realpath -e -- "${result_parent}" 2>/dev/null && printf '.') \
            || [[ ${result_parent} != /*$'\n.' ]]; then
            error 'the result-file directory is not writable.'
            exit 13
        fi
        # A trailing LF in a symlink target must never redirect the receipt to a sibling.
        result_parent=${result_parent%$'\n.'}
        if [[ ${result_parent} == *$'\n'* || ${result_parent} == *$'\r'* ]]; then
            error 'the result-file path must not contain line breaks.'
            exit 2
        fi
        if [[ ! -d ${result_parent} || ! -w ${result_parent} || ! -x ${result_parent} ]]; then
            error 'the result-file directory is not writable.'
            exit 13
        fi
        # shellcheck disable=SC2310 # Failure is a fatal result-path trust check.
        if ! private_directory_chain_is_safe "${result_parent}"; then
            error 'the result-file directory or one of its ancestors is unsafe.'
            exit 13
        fi
        RESULT_FILE="${result_parent%/}/${result_name}"
        RESULT_FILE_PARENT=${result_parent}
        # shellcheck disable=SC2310 # Failure rejects an unstable parent.
        if ! get_path_identity \
            RESULT_FILE_PARENT_IDENTITY "${RESULT_FILE_PARENT}" directory; then
            error 'unable to authenticate the result-file directory.'
            exit 13
        fi

        if [[ -e ${RESULT_FILE} || -L ${RESULT_FILE} ]]; then
            error 'the result-file already exists; refusing to overwrite it.'
            exit 13
        fi

        # Defer signals until cleanup can identify the newly created inode.
        begin_signal_registration
        # shellcheck disable=SC2310 # The reader rejects incomplete records explicitly.
        if ! RESULT_FILE_TMP=$(mktemp \
            --tmpdir="${result_parent}" \
            '.yt-dlp-result.XXXXXXXX' | read_media_temp_name "${result_parent}" result); then
            finish_signal_registration
            error 'unable to create the temporary result file.'
            exit 13
        fi
    else
        # Only a request without an external record uses the internal path.
        begin_signal_registration
        # shellcheck disable=SC2310 # The reader rejects incomplete records explicitly.
        if ! INTERNAL_PATH_FILE_TMP=$(mktemp \
            --tmpdir="${PRIVATE_ARIA2_METADATA}" \
            '.yt-dlp-path.XXXXXXXX' | read_media_temp_name "${PRIVATE_ARIA2_METADATA}" path); then
            PRIVATE_ARIA2_METADATA_CLEANUP_SAFE=false
            finish_signal_registration
            error 'unable to create the internal result-path file.'
            exit 13
        fi
    fi

    PATH_RECORD_TMP=${RESULT_FILE_TMP:-${INTERNAL_PATH_FILE_TMP}}
    # shellcheck disable=SC2310 # Failure is a fatal private-record trust check.
    if ! open_private_path_record "${PATH_RECORD_TMP}"; then
        finish_signal_registration
        error 'unable to authenticate the private result-path file.'
        exit 13
    fi
    finish_signal_registration

    # A failed allocator's stdout never grants authority to remove a file.
    begin_signal_registration
    if ! batch_path=$(mktemp \
        --tmpdir="${PRIVATE_ARIA2_METADATA}" \
        '.url-batch.XXXXXXXX'); then
        finish_signal_registration
        error 'unable to create the private yt-dlp URL batch file.'
        exit 13
    fi
    # shellcheck disable=SC2310 # Authenticate the allocated file before writing the URL.
    if [[ ${batch_path%/*} != "${PRIVATE_ARIA2_METADATA}" ]] \
        || ! get_path_identity YTDLP_BATCH_PARENT_IDENTITY "${PRIVATE_ARIA2_METADATA}" directory \
        || [[ ${YTDLP_BATCH_PARENT_IDENTITY} != "${PRIVATE_ARIA2_METADATA_IDENTITY}" ]] \
        || ! get_path_identity YTDLP_BATCH_FILE_IDENTITY "${batch_path}" regular-file; then
        PRIVATE_ARIA2_METADATA_CLEANUP_SAFE=false
        finish_signal_registration
        error 'unable to authenticate the private yt-dlp URL batch file.'
        exit 13
    fi
    YTDLP_BATCH_FILE_TMP=${batch_path}
    finish_signal_registration
    if ! printf '%s\n' "${URL}" >"${YTDLP_BATCH_FILE_TMP}" \
        || ! chmod -- 600 "${YTDLP_BATCH_FILE_TMP}"; then
        error 'unable to secure the private yt-dlp URL batch file.'
        exit 13
    fi
    unset URL

    # Replay catchable signals only after cleanup can authenticate both the
    # allocated staging directory and its complete ownership marker.
    begin_signal_registration
    if ! PRIVATE_ARIA2_STAGING=$(mktemp -d \
        --tmpdir="${OUTPUT_DIR}" \
        '.yt-dlp-aria2.XXXXXXXX'); then
        finish_signal_registration
        error 'unable to create the private aria2 staging directory.'
        exit 13
    fi
    if ! chmod -- 700 "${PRIVATE_ARIA2_STAGING}"; then
        finish_signal_registration
        error 'unable to secure the private aria2 staging directory.'
        exit 13
    fi
    # shellcheck disable=SC2310 # Failure rejects the newly created directory.
    if ! exec {PRIVATE_ARIA2_STAGING_FD}<"${PRIVATE_ARIA2_STAGING}" \
        || ! get_path_identity \
            PRIVATE_ARIA2_STAGING_IDENTITY \
            "${PRIVATE_ARIA2_STAGING}" directory \
        || ! opened_identity=$(LC_ALL=C stat -Lc '%d:%i' -- "/proc/${BASHPID}/fd/${PRIVATE_ARIA2_STAGING_FD}") \
        || [[ ${opened_identity} != "${PRIVATE_ARIA2_STAGING_IDENTITY}" ]]; then
        PRIVATE_ARIA2_STAGING_IDENTITY=''
        finish_signal_registration
        error 'unable to identify the private aria2 staging directory.'
        exit 13
    fi

    staging_marker_path="${PRIVATE_ARIA2_STAGING}/${PRIVATE_ARIA2_STAGING_MARKER}"
    if ! printf '%s\n' "${PRIVATE_ARIA2_STAGING_MARKER_VALUE}" \
        >"${staging_marker_path}" \
        || ! chmod -- 600 "${staging_marker_path}"; then
        finish_signal_registration
        error 'unable to initialize private aria2 staging ownership metadata.'
        exit 13
    fi
    finish_signal_registration

    PRIVATE_ARIA2_PLAN="${PRIVATE_ARIA2_METADATA}/plan.json"
    PRIVATE_ARIA2_COOKIE_JAR="${PRIVATE_ARIA2_METADATA}/cookies.txt"
    PRIVATE_ARIA2_INPUT="${PRIVATE_ARIA2_METADATA}/aria2.input"
    PRIVATE_ARIA2_MANIFEST="${PRIVATE_ARIA2_METADATA}/manifest.json"

    # shellcheck disable=SC2310 # Failure rejects partially initialized state.
    if ! : >"${PRIVATE_ARIA2_PLAN}" \
        || ! chmod -- 600 "${PRIVATE_ARIA2_PLAN}" \
        || ! get_path_identity \
            PRIVATE_ARIA2_PLAN_IDENTITY \
            "${PRIVATE_ARIA2_PLAN}" regular-file; then
        error 'unable to initialize the private transfer plan.'
        exit 13
    fi
    # shellcheck disable=SC2310 # Failure rejects partially initialized state.
    if ! printf '%s\n' '# Netscape HTTP Cookie File' \
        >"${PRIVATE_ARIA2_COOKIE_JAR}" \
        || ! chmod -- 600 "${PRIVATE_ARIA2_COOKIE_JAR}" \
        || ! get_path_identity \
            PRIVATE_ARIA2_COOKIE_JAR_IDENTITY \
            "${PRIVATE_ARIA2_COOKIE_JAR}" regular-file; then
        error 'unable to initialize the private transfer cookie jar.'
        exit 13
    fi
}

# Build immutable aria2 arguments and the mutable yt-dlp execution option set.
configure_download_options() {
    local video_format

    print_human_line "${SCRIPT_NAME} version ${VERSION}"
    print_human_line "Download directory: ${FINAL_OUTPUT_DIR}"
    print_human_line "Mode: ${MODE}"
    if [[ ${YOUTUBE_HLS_FIREFOX} == true ]]; then
        print_human_line 'YouTube access: Firefox cookies with web_safari HLS'
    fi

    ARIA2_DIRECT_OPTIONS=(
        -x 8 -s 8 -k 1M
        --file-allocation=none
        --no-conf=true
    )
    if [[ ${ARIA2_SUPPORTS_NO_NETRC} == true ]]; then
        ARIA2_DIRECT_OPTIONS+=(--no-netrc=true)
    fi
    ARIA2_DIRECT_OPTIONS+=(
        --allow-overwrite=false
        --auto-file-renaming=false
        --max-concurrent-downloads=1
        --console-log-level=warn
        --enable-color=false
        --truncate-console-readout=false
    )
    if [[ ${MACHINE_PROGRESS} == true ]]; then
        # aria2c's periodic readout must remain on stdout to reach the GUI log
        # during a successful transfer.
        ARIA2_DIRECT_OPTIONS+=(
            --summary-interval=1
            --show-console-readout=true
            --stderr=false
        )
    else
        ARIA2_DIRECT_OPTIONS+=(--summary-interval=0)
    fi
    readonly -a ARIA2_DIRECT_OPTIONS

    YT_DLP_OPTIONS=(
        --ignore-config
        --no-plugin-dirs
        --no-update
        --no-playlist
        --break-match-filters '!playlist_index'
        --no-overwrites
        --no-post-overwrites
        --cookies "${PRIVATE_ARIA2_COOKIE_JAR}"
        --parse-metadata ':(?P<meta_purl>)'
        --parse-metadata ':(?P<meta_comment>)'
        --socket-timeout 30
        --retries 10
        --fragment-retries 10
        --abort-on-unavailable-fragments
        --extractor-retries 3
        --retry-sleep 2
        --output "${OUTPUT_DIR_TEMPLATE}/%(title).160B [%(id).64B].%(ext)s"
        --continue
        --progress-delta 1
        # Fragmented DASH/HLS transfers remain on yt-dlp's native downloader.
        --downloader 'dash,m3u8:native'
        --concurrent-fragments 1
    )
    # These options need FFmpeg. Keep them out of a transfer isolated from it.
    YT_DLP_MEDIA_OPTIONS=(--embed-metadata)
    # The private metadata directory holds no program, so yt-dlp finds no
    # FFmpeg there. The media pass merges and repairs, so only its warnings
    # are relevant.
    YT_DLP_ISOLATED_OPTIONS=(
        --ffmpeg-location "${PRIVATE_ARIA2_METADATA}"
        --fixup never
        --no-warnings
    )

    if [[ ${JS_RUNTIME_AVAILABLE} == true ]]; then
        YT_DLP_OPTIONS+=(--js-runtimes "deno:${DENO_BIN}")
    fi

    if [[ ${YOUTUBE_HLS_FIREFOX} == true ]]; then
        YT_DLP_OPTIONS+=(
            --cookies-from-browser firefox
            --extractor-args 'youtube:player_client=web_safari'
        )
        YT_DLP_MEDIA_OPTIONS+=(--fixup force)
    fi

    if [[ ${MODE} == video ]]; then
        if [[ ${YOUTUBE_HLS_FIREFOX} == true ]]; then
            video_format='(bv*+ba/b)[protocol^=m3u8]'
        else
            video_format='bv*+ba/b'
        fi
        YT_DLP_OPTIONS+=(--format "${video_format}")
        if [[ ${YOUTUBE_HLS_FIREFOX} != true ]]; then
            YT_DLP_OPTIONS+=(--merge-output-format mkv)
            YT_DLP_MEDIA_OPTIONS+=(--remux-video mkv)
        fi
    else
        YT_DLP_OPTIONS+=(--format 'ba/b')
        YT_DLP_MEDIA_OPTIONS+=(
            --extract-audio
            --audio-format best
            --audio-quality 0
        )
    fi
}

# Check immediately after supervision, before a later step can replace its status.
check_track_command() {
    if [[ ${SHUTDOWN_REQUESTED} == true ]]; then
        exit "${REQUESTED_EXIT_STATUS:-143}"
    fi
    if ((DOWNLOAD_STATUS != 0)); then
        preserve_validation_interrupt "${DOWNLOAD_STATUS}"
        error "$1"
        exit "${DOWNLOAD_STATUS}"
    fi
}

# Catalogue, selection and execution are separate private documents. Only the
# public catalogue crosses to the GUI; the engine enforces policy again when
# freezing the actual transfer, including choices from an older session.
prepare_arte_selection() {
    local catalogue="${PRIVATE_ARIA2_METADATA}/arte-catalogue.json"
    local selected_plan="${PRIVATE_ARIA2_METADATA}/arte-plan.json"
    local options="${PRIVATE_ARIA2_METADATA}/arte-options.json"
    local arguments="${PRIVATE_ARIA2_METADATA}/arte-arguments"
    local deadline=$((SECONDS + 1800))
    local argument=''
    local read_status=0
    local -a arte_options=()
    local -a selection_options=()

    print_human_line 'Analysing available audio and subtitle tracks...'
    run_supervised_command python3 -I -B "${PROCESS_SUPERVISOR}" \
        --timeout 180 --grace 2 -- python3 -I -B "${ARTE_TRACKS_HELPER}" catalogue \
        --plan "${PRIVATE_ARIA2_PLAN}" --output "${catalogue}"
    check_track_command 'track analysis failed; no media was downloaded.'
    if [[ -n ${ARTE_CATALOG} ]]; then
        python3 -I -B "${ARTE_TRACKS_HELPER}" public \
            --catalogue "${catalogue}" --output "${ARTE_CATALOG}"
        print_human_line 'Waiting for audio and subtitle choices...'
        while [[ ! -e ${ARTE_SELECTION} && ! -L ${ARTE_SELECTION} ]]; do
            if ((SECONDS >= deadline)); then
                error 'track selection timed out; start again and choose the tracks.'
                exit 75
            fi
            sleep 0.2
        done
    elif [[ -n ${ARTE_PRESET} ]]; then
        ARTE_SELECTION="${PRIVATE_ARIA2_METADATA}/arte-selection.json"
        if [[ ${ARTE_PRESET} == original-fr ]]; then
            selection_options=(--preset original-fr)
        elif [[ ${ARTE_PRESET} == all ]]; then
            selection_options=(--audio-mode all --subtitle-mode all)
        else
            selection_options=(--audio-mode auto --subtitle-mode auto)
        fi
        if [[ ${ARTE_NO_SUBTITLES} == true ]]; then
            selection_options=(--audio-mode "${ARTE_PRESET}" --subtitle-mode none)
        fi
        python3 -I -B "${ARTE_TRACKS_HELPER}" select --catalogue "${catalogue}" \
            "${selection_options[@]}" --output "${ARTE_SELECTION}"
    fi
    ARTE_EXPECTATION="${PRIVATE_ARIA2_METADATA}/arte-expected.json"
    run_supervised_command python3 -I -B "${PROCESS_SUPERVISOR}" \
        --timeout 180 --grace 2 -- python3 -I -B "${ARTE_TRACKS_HELPER}" apply --plan "${PRIVATE_ARIA2_PLAN}" \
        --catalogue "${catalogue}" --selection "${ARTE_SELECTION}" \
        --output "${selected_plan}" --expectation "${ARTE_EXPECTATION}" \
        --options "${options}"
    check_track_command 'track selection could not be verified; no audio or video was downloaded.'
    register_arte_plan "${selected_plan}"
    python3 -I -B "${ARTE_TRACKS_HELPER}" verified-summary --plan "${selected_plan}" \
        --expectation "${ARTE_EXPECTATION}" --options "${options}" >"${arguments}"
    # mapfile also accepts a final field missing its NUL terminator.
    while :; do
        IFS= LC_ALL=C read -r -d '' argument || {
            read_status=$?
            break
        }
        if [[ -z ${argument} ]] || ((${#arte_options[@]} >= 6)); then
            arte_options=()
            break
        fi
        arte_options+=("${argument}")
    done <"${arguments}" || read_status=0
    if ((read_status != 1 || ${#arte_options[@]} != 6)) || [[ -n ${argument} ]] || ! test "${arte_options[5]}" = --no-embed-subs; then
        error 'invalid transfer options.'
        exit 65
    fi
    # Preserve the shared source timeline during the native merger. Metadata
    # and optional timestamp fixups are unnecessary here; the final validated
    # remux writes only the selected public track labels and dispositions.
    YT_DLP_OPTIONS+=("${arte_options[@]}" --abort-on-unavailable-fragments)
    YT_DLP_MEDIA_OPTIONS+=(--fixup never --no-embed-metadata
        --postprocessor-args 'Merger+ffmpeg_i1:-copyts'
        --postprocessor-args 'Merger+ffmpeg_o:-avoid_negative_ts disabled')
}

# Authenticate both selected video and audio-only plans for cleanup.
register_arte_plan() {
    local selected_plan=$1

    begin_signal_registration
    # shellcheck disable=SC2310 # Bind the selected plan before any further consumer.
    if ! get_path_identity ARTE_PLAN_IDENTITY "${selected_plan}" regular-file; then
        PRIVATE_ARIA2_METADATA_CLEANUP_SAFE=false
        finish_signal_registration
        error 'unable to authenticate the transfer plan.'
        exit 65
    fi
    PRIVATE_ARIA2_PLAN=${selected_plan}
    finish_signal_registration
}

# Validate one reply before command substitution can discard NUL or trailing
# LF. Mark a valid reply with a final dot, including the empty selection.
# Silence means malformed input. Leave a producer failure visible to pipefail.
read_arte_subtitle_record() {
    local LC_ALL=C
    local record='' key
    local -a keys=()

    # 32 ASCII keys of at most 96 bytes, 31 commas and one LF.
    if IFS= read -r -d '' -n 3105 record; then
        return 0
    elif (($? != 1)) || [[ ${record} != *$'\n' ]]; then
        return 0
    fi
    record=${record%$'\n'}
    if [[ -n ${record} ]]; then
        [[ ${record} != *$'\n'* && ${record} != *, ]] || return 0
        IFS=, read -r -a keys <<<"${record}" || return 0
        ((${#keys[@]} <= 32)) || return 0
        # This reader runs in the capture pipeline's subshell.
        shopt -u nocasematch
        for key in "${keys[@]}"; do
            [[ ${key} =~ ^[a-z][a-z0-9-]{0,95}$ ]] || return 0
        done
    fi
    printf '%s.' "${record}"
}

# Retain original WebVTT and native HLS fragments in the private metadata
# workspace. The independently parsed cue reference must precede conversion
# and media transfer; neither FFmpeg's exit status nor nonempty output proves
# subtitle completeness.
prepare_arte_subtitles() {
    local subtitle_directory="${PRIVATE_ARIA2_METADATA}/selected-subtitles"
    local subtitle_languages=''
    local subtitle_template=''

    python3 -I -B "${ARTE_TRACKS_HELPER}" check-replay --plan "${PRIVATE_ARIA2_PLAN}" \
        --replay "${PRIVATE_ARIA2_METADATA}/transfer-plan.json" --expectation "${ARTE_EXPECTATION}"
    python3 -I -B "${PRIVATE_ARIA2_HELPER}" check-native-final \
        --plan "${PRIVATE_ARIA2_PLAN}" --output-dir "${OUTPUT_DIR}" \
        --final-output-dir "${FINAL_OUTPUT_DIR}" \
        --final-output-identity "${FINAL_OUTPUT_IDENTITY}" --mode "${MODE}" \
        --ownership "${RESOURCE_STATE_FILE}" >/dev/null
    subtitle_languages=$(python3 -I -B "${ARTE_TRACKS_HELPER}" subtitle-languages \
        --expected "${ARTE_EXPECTATION}" | read_arte_subtitle_record)
    if [[ ${subtitle_languages} != *. ]]; then
        error 'invalid subtitle language selection.'
        exit 65
    fi
    subtitle_languages=${subtitle_languages%.}
    # An explicit empty selection never enters subtitle acquisition, reference
    # construction or conversion. Media validation still requires zero tracks.
    if [[ -z ${subtitle_languages} ]]; then
        ARTE_SUBTITLE_REFERENCE=''
        return 0
    fi
    if [[ ${MACHINE_PROGRESS} == true ]]; then
        printf '%s\n' 'YTDLP_PREPARE|subtitles'
    fi
    if ! mkdir -m 700 -- "${subtitle_directory}"; then
        error 'unable to create the private subtitle workspace.'
        exit 73
    fi
    ARTE_SUBTITLE_REFERENCE="${subtitle_directory}/reference.json"
    # Metadata paths may contain literal template/environment metacharacters.
    subtitle_template=${subtitle_directory//%/%%}
    subtitle_template=${subtitle_template//\$/\%\(id\&\$\|\$\)s}
    subtitle_template+='/source.%(ext)s'
    print_human_line 'Downloading the selected subtitle sources...'
    # This pass precedes progress/result reporting and downloads no video or
    # audio. The same frozen, policy-checked plan and native HLS downloader
    # supply every original subtitle; conversion/embedding are disabled.
    run_supervised_ytdlp "${YTDLP_BIN}" "${YT_DLP_OPTIONS[@]}" \
        --ffmpeg-location "${PRIVATE_ARIA2_METADATA}" \
        --skip-download --write-subs --no-write-auto-subs --no-embed-subs \
        --convert-subs none --no-embed-metadata --keep-fragments \
        --abort-on-unavailable-fragments --sub-format vtt \
        --sub-langs "${subtitle_languages}" --output "${subtitle_template}" \
        --load-info-json "${PRIVATE_ARIA2_METADATA}/transfer-plan.json"
    check_track_command 'subtitle source acquisition failed; no video or audio was downloaded.'
    print_human_line 'Checking subtitle text and timing before media download...'
    run_supervised_command python3 -I -B "${PROCESS_SUPERVISOR}" \
        --timeout 240 --grace 2 -- python3 -I -B "${ARTE_SUBTITLES_HELPER}" build \
        --expected "${ARTE_EXPECTATION}" --plan "${PRIVATE_ARIA2_PLAN}" \
        --directory "${subtitle_directory}" --output "${ARTE_SUBTITLE_REFERENCE}"
    check_track_command 'subtitle preparation did not complete. No video or audio was downloaded.'
}

# Run the metadata-only PLAN pass and validate the transport classifier output.
plan_selected_transport() {
    local plan_status plan_fd
    local classification_output=''
    local classification_line
    local classification_error=''
    local read_status=0 consumed=0
    local -a classifier_security_options=()
    local -a plan_options=(
        "${YT_DLP_OPTIONS[@]}" "${YT_DLP_MEDIA_OPTIONS[@]}"
        --skip-download
        --no-clean-info-json
        --dump-single-json
        # An extractor can request a test transfer of an uncertain format.
        --ffmpeg-location "${PRIVATE_ARIA2_METADATA}"
    )

    if ! { exec {plan_fd}>"${PRIVATE_ARIA2_PLAN}"; } 2>/dev/null; then
        error 'unable to open the private transfer plan.'
        exit 13
    fi
    run_supervised_ytdlp \
        "${YTDLP_BIN}" \
        "${plan_options[@]}" \
        --batch-file "${YTDLP_BATCH_FILE_TMP}" \
        1>&"${plan_fd}" {plan_fd}>&-
    close_supervised_capture "${plan_fd}"

    plan_status=${DOWNLOAD_STATUS}
    if ((plan_status != 0)); then
        engine_stderr '' "Download failed during format planning with exit code ${plan_status}."
        if [[ ${SHUTDOWN_REQUESTED} != true ]] \
            && ((plan_status != 129 && plan_status != 130 && plan_status != 143)); then
            engine_stderr '[ENGINE_PLAN] Format planning failed. The exit status alone does not distinguish access, network or format-selection problems. Review the diagnostic output before retrying.'
        fi
        exit "${plan_status}"
    fi

    if [[ ${ARTE_ENABLED} == true ]]; then
        prepare_arte_selection
    elif [[ ${ARTE_AUDIO_ONLY} == true ]]; then
        run_supervised_command python3 -I -B "${PROCESS_SUPERVISOR}" \
            --timeout 180 --grace 2 -- python3 -I -B "${ARTE_TRACKS_HELPER}" audio-plan \
            --plan "${PRIVATE_ARIA2_PLAN}" --output "${PRIVATE_ARIA2_METADATA}/arte-plan.json"
        check_track_command 'unable to select an admissible audio track. No media was downloaded.'
        register_arte_plan "${PRIVATE_ARIA2_METADATA}/arte-plan.json"
    fi
    if [[ ${ARIA2_HTTPS_DIRECT_SAFE} == true ]]; then
        classifier_security_options+=(--allow-https-direct)
    fi
    # shellcheck disable=SC2310 # Any helper or frame error forbids transport.
    capture_aria2_reply classification_output classify \
        "${classifier_security_options[@]}" \
        --plan "${PRIVATE_ARIA2_PLAN}" || {
        preserve_validation_interrupt "$?"
        error 'unable to classify the selected download transport.'
        exit 65
    }
    if [[ -z ${classification_output} ]]; then
        error 'the private transfer classifier returned no output.'
        exit 65
    fi

    PRIVATE_TRANSPORT=''
    PRIVATE_TRANSFER_COUNT=''
    # Read the complete reply before freezing either decision. A later
    # record can contradict a valid-looking pair of fields.
    while :; do
        IFS= read -r classification_line || {
            read_status=$?
            break
        }
        consumed=$((consumed + ${#classification_line} + 1))
        case ${classification_line} in
            transport=*)
                if [[ -n ${PRIVATE_TRANSPORT} ]]; then
                    classification_error='the private transfer classifier returned duplicate transports.'
                    break
                fi
                PRIVATE_TRANSPORT=${classification_line#transport=}
                case ${PRIVATE_TRANSPORT} in
                    direct | native | isolated) ;;
                    *)
                        classification_error='the private transfer classifier returned an invalid transport.'
                        break
                        ;;
                esac
                ;;
            transfer_count=*)
                if [[ -n ${PRIVATE_TRANSFER_COUNT} ]]; then
                    classification_error='the private transfer classifier returned duplicate transfer counts.'
                    break
                fi
                PRIVATE_TRANSFER_COUNT=${classification_line#transfer_count=}
                if [[ ! ${PRIVATE_TRANSFER_COUNT} =~ ^([1-9]|1[0-6])$ ]]; then
                    classification_error='the private transfer classifier returned an invalid transfer count.'
                    break
                fi
                ;;
            *)
                classification_error='the private transfer classifier returned unexpected output.'
                break
                ;;
        esac
    done <<<"${classification_output}" || read_status=0

    if [[ -n ${classification_error} ]]; then
        error "${classification_error}"
        exit 65
    fi
    if ((read_status != 1 || consumed != ${#classification_output} + 1)); then
        error 'unable to classify the selected download transport.'
        exit 65
    fi
    if [[ -z ${PRIVATE_TRANSPORT} ]]; then
        error 'the private transfer classifier did not return a transport.'
        exit 65
    fi
    if [[ -z ${PRIVATE_TRANSFER_COUNT} ]]; then
        error 'the private transfer classifier did not return a transfer count.'
        exit 65
    fi

    if [[ (${ARTE_ENABLED} == true || ${ARTE_AUDIO_ONLY} == true) &&
        ${PRIVATE_TRANSPORT} == direct ]]; then
        # HLS video, audio and WebVTT are all handled by the native downloader.
        PRIVATE_TRANSPORT=native
    fi
    if [[ ${PRIVATE_TRANSPORT} == isolated && ${ARTE_ENABLED} != true ]]; then
        # yt-dlp repairs HLS timestamps only for media transferred by the same
        # process. The media pass receives the completed isolated transfer.
        YT_DLP_MEDIA_OPTIONS+=(--fixup force)
    fi
    readonly PRIVATE_TRANSPORT PRIVATE_TRANSFER_COUNT
}

# Add progress and final-path reporting only after the PLAN option set is fixed.
configure_download_reporting() {
    local path_record_template
    local plan_record='before_dl:YTDLP_PLAN|%(id|unknown)s|%(format_id|unknown)s|%(requested_formats.0.format_id|)s|%(requested_formats.1.format_id|)s'

    if [[ ${MACHINE_PROGRESS} == true ]]; then
        YT_DLP_OPTIONS+=(
            --newline
            --progress
            --color never
            --progress-template 'download:YTDLP_PROGRESS_V2|%(info.id|unknown)s|%(info.format_id|unknown)s|%(progress.status|unknown)s|%(progress.downloaded_bytes|0)s|%(progress.total_bytes|0)s|%(progress.total_bytes_estimate|0)s|%(progress.fragment_index|0)s|%(progress.fragment_count|0)s|%(progress._percent_str|)s|%(progress._speed_str|)s|%(progress._eta_str|)s'
            --progress-template 'postprocess:YTDLP_POSTPROCESS|%(progress.status|unknown)s|%(progress.postprocessor|unknown)s'
        )
        if [[ ${ARTE_ENABLED} == true ]]; then
            python3 -I -B "${PRIVATE_ARIA2_HELPER}" progress-plan --plan "${PRIVATE_ARIA2_PLAN}"
        else
            # The before_dl print makes yt-dlp quiet, routing postprocessor
            # templates to closed-filtered stderr. Report the real phase on
            # stdout with a constant, without changing the multitrack route's
            # quiet mode or injecting a media field or synthetic percentage.
            if [[ ${PRIVATE_TRANSPORT} == isolated ]]; then
                # A second plan record would restart the displayed components.
                YT_DLP_ISOLATED_OPTIONS+=(--print "${plan_record}")
            else
                YT_DLP_OPTIONS+=(--print "${plan_record}")
            fi
            YT_DLP_MEDIA_OPTIONS+=(
                --print 'post_process:YTDLP_POSTPROCESS|started|MediaPostprocessing'
            )
        fi
    fi

    if [[ -n ${PATH_RECORD_FD_PATH} ]]; then
        # The FILE argument is itself an output template.
        path_record_template=${PATH_RECORD_FD_PATH//%/%%}
        YT_DLP_MEDIA_OPTIONS+=(
            --print-to-file 'after_move:%(filepath)s' "${path_record_template}"
        )
    fi
}

# Only the final native transfer or post-aria2 replay produces a result.
# Discard any planning or aria2 status before a startup signal can see it.
# Native output options, if present, precede the fixed replay plan.
run_final_ytdlp_transfer() {
    # Only the native transfer or replay after a successful direct commit
    # can account for new files in the reserved destination.
    RESOURCE_PREFLIGHT_PENDING=false
    if [[ ${PRIVATE_TRANSPORT} == isolated ]]; then
        # yt-dlp can delegate a manifest to FFmpeg after reading it. Transfer
        # every component while FFmpeg is unavailable, so its arguments never
        # receive a private URL, then process the completed local files below.
        run_supervised_ytdlp "${YTDLP_BIN}" "${YT_DLP_OPTIONS[@]}" \
            "${YT_DLP_ISOLATED_OPTIONS[@]}" "$@" \
            --load-info-json "${PRIVATE_ARIA2_METADATA}/transfer-plan.json"
        ((DOWNLOAD_STATUS == 0)) || return 0
    fi
    if [[ -n ${MEDIA_WORKSPACE} ]]; then
        DOWNLOAD_WAITED_STATUS=''
        if [[ ${ARTE_ENABLED} == true ]]; then
            ARTE_AV_TRANSFER_ACTIVE=true
        else
            SINGLE_MEDIA_TRANSFER_ACTIVE=true
        fi
    fi
    run_supervised_ytdlp "${YTDLP_BIN}" "${YT_DLP_OPTIONS[@]}" \
        "${YT_DLP_MEDIA_OPTIONS[@]}" "$@" \
        --load-info-json "${PRIVATE_ARIA2_METADATA}/transfer-plan.json"
}

# Execute either the private aria2 direct path or yt-dlp's native transport.
execute_selected_transport() {
    local aria2_status
    local build_status=0
    local build_receipt='' visible_files=''
    local commit_status
    local native_preflight_status=0
    local native_output_template=''
    local native_audio_extension=''
    local -a builder_security_options=()
    local -a native_output_options=()

    if [[ ${ARTE_ENABLED} == true ]]; then
        python3 -I -B "${ARTE_TRACKS_HELPER}" check-replay --plan "${PRIVATE_ARIA2_PLAN}" \
            --replay "${PRIVATE_ARIA2_METADATA}/transfer-plan.json" --expectation "${ARTE_EXPECTATION}"
    elif [[ ${ARTE_AUDIO_ONLY} == true ]]; then
        python3 -I -B "${ARTE_TRACKS_HELPER}" check-audio-replay --plan "${PRIVATE_ARIA2_PLAN}" \
            --replay "${PRIVATE_ARIA2_METADATA}/transfer-plan.json"
    fi
    if [[ ${PRIVATE_TRANSPORT} == direct ]]; then
        if [[ ${MACHINE_PROGRESS} == true ]]; then
            printf 'ARIA2_PLAN|%s\n' "${PRIVATE_TRANSFER_COUNT}"
        fi
        if [[ ${ARIA2_HTTPS_DIRECT_SAFE} == true ]]; then
            builder_security_options+=(--allow-https-direct)
        fi
        if [[ ${MODE} == video && ${YOUTUBE_HLS_FIREFOX} != true ]]; then
            # Ordinary video always remuxes to MKV. Check the actual final
            # directory before transferring its components, including when the
            # plan itself points into a private local workspace.
            builder_security_options+=(
                --final-output-dir "${FINAL_OUTPUT_DIR}"
                --final-output-identity "${FINAL_OUTPUT_IDENTITY}"
                --final-extension mkv
            )
        fi
        begin_signal_registration
        # shellcheck disable=SC2310 # Keep destination collisions distinct from other failures.
        capture_aria2_reply build_receipt build --with-identities \
            "${builder_security_options[@]}" \
            --plan "${PRIVATE_ARIA2_PLAN}" \
            --output-dir "${OUTPUT_DIR}" \
            --staging-dir "${PRIVATE_ARIA2_STAGING}" \
            --private-dir "${PRIVATE_ARIA2_METADATA}" \
            --aria2-input "${PRIVATE_ARIA2_INPUT}" \
            --manifest "${PRIVATE_ARIA2_MANIFEST}" || build_status=$?
        if ((build_status != 0)); then
            finish_signal_registration
            preserve_validation_interrupt "${build_status}"
            if ((build_status == 1)); then
                error 'final media destination already exists; refusing to overwrite it.'
                exit "${build_status}"
            fi
            error 'unable to build the private aria2 transfer plan.'
            exit 65
        fi
        # Register both exclusive creations before checking either path. A
        # replacement must never receive chmod or authorize recursive cleanup.
        if [[ ${build_receipt} == *$'\n.' && ${build_receipt%$'\n.'} =~ ${PRIVATE_OUTPUT_IDENTITIES} ]]; then
            PRIVATE_ARIA2_INPUT_IDENTITY=${BASH_REMATCH[1]}
            PRIVATE_ARIA2_MANIFEST_IDENTITY=${BASH_REMATCH[2]}
        else
            finish_signal_registration
            error 'invalid ownership receipt for the private aria2 transfer files.'
            exit 65
        fi
        # Check both private modes and identities in one probe, without following links.
        if [[ -L ${PRIVATE_ARIA2_INPUT} || ! -f ${PRIVATE_ARIA2_INPUT} ||
            -L ${PRIVATE_ARIA2_MANIFEST} || ! -f ${PRIVATE_ARIA2_MANIFEST} ]] \
            || ! visible_files=$(LC_ALL=C stat -c '%d:%i:%u:%a' -- "${PRIVATE_ARIA2_INPUT}" "${PRIVATE_ARIA2_MANIFEST}") \
            || [[ ${visible_files} != "${PRIVATE_ARIA2_INPUT_IDENTITY}:${EUID}:600"$'\n'"${PRIVATE_ARIA2_MANIFEST_IDENTITY}:${EUID}:600" ]]; then
            PRIVATE_ARIA2_METADATA_CLEANUP_SAFE=false
            finish_signal_registration
            error 'unable to authenticate the private aria2 transfer files.'
            exit 13
        fi
        finish_signal_registration

        # Redact every HTTP(S) token from aria2 diagnostics.
        # shellcheck disable=SC2016 # Expanded by the intentionally nested shell.
        run_supervised_command bash -c '
            set +e -o pipefail # Always collect PIPESTATUS, even with inherited errexit.
            trap ":" HUP INT TERM
            # Keep both filters alive during cooperative cancellation so the
            # producer can finish its signal handler without a broken pipe.
            # Bytewise matching also redacts malformed diagnostic URL tokens.
            "$@" 2>&1 |
                (
                    trap "" HUP INT TERM
                    LC_ALL=C exec stdbuf -o0 tr "\r" "\n"
                ) | (
                    trap "" HUP INT TERM
                LC_ALL=C exec sed -u -E "s#https?://[^[:space:]]+#[REDACTED_URL]#gI"
                )
            pipeline_statuses=("${PIPESTATUS[@]}")
            producer_status=${pipeline_statuses[0]:-125}
            normalizer_status=${pipeline_statuses[1]:-125}
            redactor_status=${pipeline_statuses[2]:-125}
            # Diagnostic normalization/redaction failures remain fatal;
            # otherwise preserve the exact aria2c result.
            if ((redactor_status != 0)); then
                exit "${redactor_status}"
            fi
            if ((normalizer_status != 0)); then
                exit "${normalizer_status}"
            fi
            exit "${producer_status}"
        ' bash \
            aria2c \
            --input-file="${PRIVATE_ARIA2_INPUT}" \
            --dir="${PRIVATE_ARIA2_STAGING}" \
            --load-cookies="${PRIVATE_ARIA2_COOKIE_JAR}" \
            "${ARIA2_DIRECT_OPTIONS[@]}"

        aria2_status=${DOWNLOAD_STATUS}

        if [[ -n ${DOWNLOAD_WORKER_PID} || -n ${DOWNLOAD_WORKER_PGID} ]]; then
            # An unconfirmed shutdown still owns the private input and cookies.
            # Finalization propagates the failure; cleanup preserves everything.
            return 0
        fi

        # shellcheck disable=SC2310 # A changed inode is a hard preservation path.
        if ! remove_recorded_private_aria2_sensitive_file \
            "${PRIVATE_ARIA2_INPUT}" "${PRIVATE_ARIA2_INPUT_IDENTITY}"; then
            error 'unable to remove the private aria2 input file.'
            # Preserve the primary transfer status for finalize_download.
            ((aria2_status == 0)) || return 0
            exit 13
        fi
        PRIVATE_ARIA2_INPUT=''
        PRIVATE_ARIA2_INPUT_IDENTITY=''

        if ((aria2_status == 0)); then
            commit_status=0
            python3 -I -B "${PRIVATE_ARIA2_HELPER}" commit \
                --manifest "${PRIVATE_ARIA2_MANIFEST}" \
                >/dev/null || commit_status=$?

            if ((commit_status != 0)); then
                # The foreground helper may be the only signal recipient.
                # Preserve its interruption status through EXIT without replay.
                if ((commit_status == 129 || commit_status == 130 || commit_status == 143)); then
                    exit "${commit_status}"
                fi
                if ((commit_status == 1)); then
                    error 'final media destination already exists; refusing to overwrite it.'
                    exit "${commit_status}"
                fi

                error 'unable to publish the completed aria2 transfer.'
                exit 65
            fi

            # shellcheck disable=SC2310 # A changed inode is a hard preservation path.
            if ! remove_recorded_private_aria2_sensitive_file \
                "${PRIVATE_ARIA2_MANIFEST}" \
                "${PRIVATE_ARIA2_MANIFEST_IDENTITY}"; then
                error 'unable to remove the private aria2 transfer manifest.'
                exit 13
            fi
            PRIVATE_ARIA2_MANIFEST=''
            PRIVATE_ARIA2_MANIFEST_IDENTITY=''

            run_final_ytdlp_transfer
        else
            DOWNLOAD_STATUS=${aria2_status}
        fi
    else
        # No-overwrites does not prevent yt-dlp's metadata postprocessor
        # from rewriting an existing MKV or native audio input. Bind every
        # native extraction/retry to the preflighted basename before transfer.
        # shellcheck disable=SC2310 # Preserve the helper status for the profile-specific refusal below.
        read_native_output_template native_output_template || native_preflight_status=$?
        if [[ ${YOUTUBE_HLS_FIREFOX} == true ]]; then
            ((native_preflight_status == 0)) || exit "${native_preflight_status}"
        elif ((native_preflight_status == 1)); then
            error 'final media destination already exists; refusing to overwrite it.'
            exit 1
        elif ((native_preflight_status != 0)); then
            preserve_validation_interrupt "${native_preflight_status}"
            error 'unable to validate the native media destination.'
            exit 65
        fi
        native_output_options=(--output "${native_output_template}")
        if [[ ${MODE} == audio ]]; then
            native_audio_extension=${native_output_template##*.}
            if [[ ! ${native_audio_extension} =~ ^[A-Za-z0-9]+$ ]]; then
                error 'unable to validate the native audio extension.'
                exit 65
            fi
            # A metadata refresh may change the available audio container.
            # Keep selection and its checked input name paired; fail before
            # transfer rather than reuse a different existing audio file.
            native_output_options+=(--format "(ba/b)[ext=${native_audio_extension}]")
        fi
        if [[ ${ARTE_ENABLED} == true ]]; then
            # Retain each selected component until per-download packet evidence
            # proves that the merger preserved the common source clock.
            native_output_options+=(--keep-video)
        fi
        run_final_ytdlp_transfer "${native_output_options[@]}"
    fi

    if [[ -n ${DOWNLOAD_WORKER_PID} || -n ${DOWNLOAD_WORKER_PGID} ]]; then
        # Native download or direct replay may still consume this private URL.
        return 0
    fi
    # Protect the completed result through URL cleanup and path normalization,
    # until validation or remux binds its name and identity.
    if [[ ${SINGLE_MEDIA_TRANSFER_ACTIVE} == true ]]; then
        if ((DOWNLOAD_STATUS == 0)) || [[ ${DOWNLOAD_WAITED_STATUS} == 0 ]]; then
            MEDIA_WORKSPACE_HANDOFF_PENDING=true
        fi
        SINGLE_MEDIA_TRANSFER_ACTIVE=false
    fi
    if [[ ${ARTE_ENABLED} == true ]] && ((DOWNLOAD_STATUS == 0)); then
        # Completed native sources are evidence for every later validation.
        # Preserve them on a probe/remux/publication failure; an interrupted
        # partial transfer never reaches this retention boundary.
        if [[ -n ${MEDIA_WORKSPACE} ]]; then
            ARTE_MEDIA_VALIDATION_PENDING=true
        fi
        ARTE_AV_TRANSFER_ACTIVE=false
        ARTE_COMPONENT_RECORDS="${PRIVATE_ARIA2_METADATA}/arte-components.json"
        run_supervised_command python3 -I -B "${PROCESS_SUPERVISOR}" \
            --timeout 600 --grace 2 -- python3 -I -B "${ARTE_MEDIA_HELPER}" probe-components \
            --expected "${ARTE_EXPECTATION}" --plan "${PRIVATE_ARIA2_PLAN}" \
            --output "${ARTE_COMPONENT_RECORDS}"
        check_track_command 'Source component timing could not be verified; refusing publication.'
    fi
    begin_signal_registration
    # shellcheck disable=SC2310 # Do not retry an ambiguous name in the EXIT trap.
    if ! remove_owned_url_batch; then
        PRIVATE_ARIA2_METADATA_CLEANUP_SAFE=false
        YTDLP_BATCH_FILE_TMP=''
        error 'unable to remove the private yt-dlp URL batch file.'
        finish_signal_registration
        # finalize_download reports the primary transfer failure or cancellation.
        ((DOWNLOAD_STATUS == 0)) || return 0
        exit 13
    fi
    finish_signal_registration
}

# Normalize yt-dlp's last reported result and enforce destination containment.
normalize_successful_path_record() {
    local path_record_status

    [[ -n ${PATH_RECORD_FD_PATH} ]] || return 0

    set +e
    normalize_path_record "${PATH_RECORD_FD_PATH}" "${OUTPUT_DIR}"
    path_record_status=$?
    set -e
    case ${path_record_status} in
        0) ;;
        1)
            error 'yt-dlp did not report a valid final media path inside the destination directory.'
            exit 1
            ;;
        *)
            error 'unable to normalize the final media path record.'
            exit 13
            ;;
    esac
}

# Reject a remux whose verified duration loses more than the bounded tolerance.
validate_hls_duration_parity() {
    local source_duration_us=$1
    local final_duration_us=$2
    local source_path=$3
    local hls_duration_tolerance_us
    local hls_duration_loss_us

    ((final_duration_us < source_duration_us)) || return 0

    # Permit 2% timestamp loss, with a 0.5 s floor and 5 s ceiling.
    hls_duration_tolerance_us=$((source_duration_us / 50))
    if ((hls_duration_tolerance_us < 500000)); then
        hls_duration_tolerance_us=500000
    elif ((hls_duration_tolerance_us > 5000000)); then
        hls_duration_tolerance_us=5000000
    fi
    hls_duration_loss_us=$((source_duration_us - final_duration_us))
    if ((hls_duration_loss_us <= hls_duration_tolerance_us)); then
        return 0
    fi

    emit_machine_postprocess error FFmpegVideoRemuxer
    error 'the remuxed MKV is substantially shorter than its source.'
    engine_stderr \
        "Source duration: ${source_duration_us} us; remuxed duration: ${final_duration_us} us; allowed loss: ${hls_duration_tolerance_us} us." \
        "Last known remux source path (verify before use): ${source_path}"
    exit 65
}

hls_remux_temp_identity_matches() {
    local current_remux_identity=''
    local opened_remux_identity=''

    [[ -n ${HLS_REMUX_TMP} && -n ${HLS_REMUX_TMP_IDENTITY} &&
        -n ${HLS_REMUX_FD} && -n ${HLS_REMUX_FD_PATH} ]] || return 1
    # shellcheck disable=SC2310 # Failure is the false identity predicate.
    get_path_identity \
        current_remux_identity "${HLS_REMUX_TMP}" regular-file || return 1
    opened_remux_identity=$(LC_ALL=C stat -Lc '%d:%i' -- \
        "${HLS_REMUX_FD_PATH}" 2>/dev/null) || return 1
    [[ ${opened_remux_identity} =~ ^[0123456789]+:[0123456789]+$ &&
        ${current_remux_identity} == "${HLS_REMUX_TMP_IDENTITY}" &&
        ${opened_remux_identity} == "${HLS_REMUX_TMP_IDENTITY}" ]]
}

close_hls_remux_fd() {
    if [[ -n ${HLS_REMUX_FD} ]]; then
        if ! { exec {HLS_REMUX_FD}>&-; } 2>/dev/null; then
            engine_stderr 'Warning: unable to close the authenticated MKV remux descriptor.'
        fi
    fi
    HLS_REMUX_FD=''
    HLS_REMUX_FD_PATH=''
    return 0
}

remove_owned_hls_remux_temp() {
    [[ -n ${HLS_REMUX_TMP} ]] || return 0
    if [[ ! -e ${HLS_REMUX_TMP} && ! -L ${HLS_REMUX_TMP} ]]; then
        # shellcheck disable=SC2310 # Keep the name and descriptor for EXIT on failure.
        if ! private_paths_are_absent "${HLS_REMUX_TMP}"; then
            MEDIA_WORKSPACE_CLEANUP_SAFE=false
            return 1
        fi
        HLS_REMUX_TMP=''
        HLS_REMUX_TMP_IDENTITY=''
        close_hls_remux_fd
        return 0
    fi
    # shellcheck disable=SC2310 # Failure preserves an identity-changed path.
    if ! hls_remux_temp_identity_matches; then
        MEDIA_WORKSPACE_CLEANUP_SAFE=false
        engine_stderr "Warning: preserving a changed temporary MKV remux: ${HLS_REMUX_TMP}"
        HLS_REMUX_TMP=''
        HLS_REMUX_TMP_IDENTITY=''
        close_hls_remux_fd
        return 1
    fi
    if ! rm -f -- "${HLS_REMUX_TMP}"; then
        MEDIA_WORKSPACE_CLEANUP_SAFE=false
        return 1
    fi
    HLS_REMUX_TMP=''
    HLS_REMUX_TMP_IDENTITY=''
    close_hls_remux_fd
}

# Retain a verified remux for diagnosis when final publication cannot complete.
# This does not publish the final media or update the private result record.
preserve_verified_hls_remux() {
    local retained_remux_path=${HLS_REMUX_TMP}
    local retained_remux_dir=${HLS_REMUX_TMP%/*}
    local retained_remux_name=''
    local retained_remux_candidate=''
    local current_retained_identity=''
    local retained_remux_identity=''

    [[ -n ${retained_remux_path} ]] || return 0
    # EXIT must see either the original temporary or the complete retained
    # pair. In particular it must not sweep the workspace after mv but before
    # the new name and identity have been registered.
    begin_signal_registration
    # shellcheck disable=SC2310 # A replacement must not be moved or removed.
    if ! hls_remux_temp_identity_matches \
        || ! private_directory_chain_is_safe "${retained_remux_dir:-/}" \
        || [[ -L ${retained_remux_path} || ! -f ${retained_remux_path} ]]; then
        MEDIA_WORKSPACE_CLEANUP_SAFE=false
        engine_stderr "Warning: preserving a changed temporary MKV remux in place: ${retained_remux_path}"
    else
        retained_remux_identity=${HLS_REMUX_TMP_IDENTITY}
        retained_remux_name=${retained_remux_path##*/}
        if [[ ${retained_remux_name} == .yt-dlp-remux.*.mkv ]]; then
            retained_remux_name=${retained_remux_name/#.yt-dlp-remux./.yt-dlp-retained-remux.}
            retained_remux_candidate="${retained_remux_dir}/${retained_remux_name}"
            if mv -nT -- \
                "${retained_remux_path}" "${retained_remux_candidate}" \
                && [[ ! -e ${retained_remux_path} &&
                    ! -L ${retained_remux_path} ]]; then
                retained_remux_path=${retained_remux_candidate}
            fi
        fi
        # The moved inode must still be the remux that was verified. If the
        # pathname changed again, leave it untouched and report only that the
        # ambiguous path was preserved.
        current_retained_identity=''
        # shellcheck disable=SC2310 # Failure leaves the ambiguous path untouched.
        if ! get_path_identity \
            current_retained_identity "${retained_remux_path}" regular-file \
            || [[ ${current_retained_identity} != "${retained_remux_identity}" ]]; then
            MEDIA_WORKSPACE_CLEANUP_SAFE=false
            engine_stderr "Warning: preserving an identity-changed retained MKV remux: ${retained_remux_path}"
        else
            if [[ -n ${MEDIA_WORKSPACE} ]]; then
                MEDIA_RETAINED_PATHS+=("${retained_remux_path}")
                MEDIA_RETAINED_IDENTITIES+=("${retained_remux_identity}")
            fi
            engine_stderr "The verified remuxed MKV was retained at: ${retained_remux_path}"
        fi
    fi
    HLS_REMUX_TMP=''
    HLS_REMUX_TMP_IDENTITY=''
    close_hls_remux_fd
    finish_signal_registration
    return 0
}

publish_hls_remux_result() {
    HLS_REMUX_PUBLICATION_PENDING=true
    local source_path=$1
    local final_path=$2
    local source_identity=$3
    local remux_parent=${final_path%/*}
    local current_remux_identity=''
    local current_source_identity=''
    local opened_remux_identity=''

    # shellcheck disable=SC2310 # Failure preserves the repaired source.
    if ! get_path_identity \
        current_source_identity "${source_path}" regular-file \
        || [[ ${current_source_identity} != "${source_identity}" ]]; then
        emit_machine_postprocess error FFmpegVideoRemuxer
        error 'the source changed during remuxing; refusing publication.'
        preserve_verified_hls_remux
        exit 13
    fi
    # shellcheck disable=SC2310 # A changed temporary inode forbids publication.
    if ! hls_remux_temp_identity_matches; then
        emit_machine_postprocess error FFmpegVideoRemuxer
        error 'the temporary MKV remux changed before publication.'
        preserve_verified_hls_remux
        exit 13
    fi
    if [[ ! -f ${HLS_REMUX_FD_PATH} ]] \
        || ! opened_remux_identity=$(LC_ALL=C stat -Lc '%d:%i' -- "${HLS_REMUX_FD_PATH}" 2>/dev/null) \
        || [[ ! ${opened_remux_identity} =~ ^[0123456789]+:[0123456789]+$ ]] \
        || [[ ${opened_remux_identity} != "${HLS_REMUX_TMP_IDENTITY}" ]]; then
        emit_machine_postprocess error FFmpegVideoRemuxer
        error 'the temporary MKV remux changed while it was opened for publication.'
        preserve_verified_hls_remux
        exit 13
    fi
    # Hard-link from the authenticated descriptor so a pathname replacement
    # after the last check cannot become the published media inode. Filesystems
    # without hard links retain the compatible no-clobber rename path only
    # after the safe directory chain and source identity are revalidated.
    # A final name can appear before ln or mv returns. Keep the workspace
    # until that name is accounted for, independently of temporary cleanup.
    MEDIA_WORKSPACE_HANDOFF_PENDING=true
    if ! ln -LT -- "${HLS_REMUX_FD_PATH}" "${final_path}"; then
        if [[ -e ${final_path} || -L ${final_path} ]]; then
            # A known collision can be spared while removing unrelated scratch.
            # shellcheck disable=SC2310 # An uncertain entry keeps the whole workspace.
            if [[ -n ${MEDIA_WORKSPACE} ]] \
                && get_path_identity MEDIA_RETAINED_IDENTITY "${final_path}" regular-file; then
                MEDIA_RETAINED_PATH=${final_path}
                MEDIA_WORKSPACE_HANDOFF_PENDING=false
            fi
            emit_machine_postprocess error FFmpegVideoRemuxer
            error "the final MKV appeared during publication; refusing to overwrite it: ${final_path}"
            preserve_verified_hls_remux
            exit 13
        fi
        # A failed link can outlive the earlier directory admission.
        # shellcheck disable=SC2310 # An unconfirmed parent forbids the fallback move.
        if ! private_directory_chain_is_safe "${remux_parent:-/}"; then
            emit_machine_postprocess error FFmpegVideoRemuxer
            error 'the MKV remux directory changed before fallback publication.'
            preserve_verified_hls_remux
            exit 13
        fi
        # shellcheck disable=SC2310 # A changed pathname forbids the fallback move.
        if ! hls_remux_temp_identity_matches; then
            emit_machine_postprocess error FFmpegVideoRemuxer
            error 'the temporary MKV remux changed during publication.'
            preserve_verified_hls_remux
            exit 13
        fi
        if ! mv -nT -- "${HLS_REMUX_TMP}" "${final_path}" \
            || [[ -e ${HLS_REMUX_TMP} || -L ${HLS_REMUX_TMP} ]]; then
            emit_machine_postprocess error FFmpegVideoRemuxer
            error 'unable to publish the final MKV without overwriting an existing path.'
            preserve_verified_hls_remux
            exit 13
        fi
    fi
    # shellcheck disable=SC2310 # Failure rejects the publication identity.
    if ! get_path_identity \
        current_remux_identity "${final_path}" regular-file \
        || [[ ${current_remux_identity} != "${opened_remux_identity}" ]]; then
        emit_machine_postprocess error FFmpegVideoRemuxer
        error 'the final MKV identity changed during publication.'
        preserve_verified_hls_remux
        exit 13
    fi
    if [[ -n ${MEDIA_WORKSPACE} ]]; then
        MEDIA_RETAINED_PATH=${final_path}
        MEDIA_RETAINED_IDENTITY=${opened_remux_identity}
        MEDIA_WORKSPACE_HANDOFF_PENDING=false
    fi
    # The final name now anchors the verified inode. Remove only an unchanged
    # temporary name; an injected replacement remains external state.
    HLS_REMUX_PUBLICATION_PENDING=false
    # shellcheck disable=SC2310 # A changed path is deliberately preserved.
    if ! remove_owned_hls_remux_temp && [[ -n ${HLS_REMUX_TMP} ]]; then
        engine_stderr "Warning: unable to remove the published MKV remux temporary name: ${HLS_REMUX_TMP}"
    fi
    if ! printf '%s\n' "${final_path}" >"${PATH_RECORD_FD_PATH}"; then
        error 'unable to record the final MKV path.'
        engine_stderr "Last known remux source path (verify before use): ${source_path}"
        exit 13
    fi
    emit_machine_postprocess finished FFmpegVideoRemuxer
    HLS_SOURCE_TO_CLEAN=${source_path}
    HLS_SOURCE_TO_CLEAN_IDENTITY=${source_identity}
}

remove_repaired_hls_source() {
    local current_source_identity=''

    [[ -n ${HLS_SOURCE_TO_CLEAN} ]] || return 0
    # shellcheck disable=SC2310 # Failure preserves a changed source.
    if ! get_path_identity \
        current_source_identity "${HLS_SOURCE_TO_CLEAN}" regular-file \
        || [[ ${current_source_identity} != "${HLS_SOURCE_TO_CLEAN_IDENTITY}" ]]; then
        MEDIA_WORKSPACE_CLEANUP_SAFE=false
        engine_stderr "Warning: preserving a changed remux source: ${HLS_SOURCE_TO_CLEAN}"
    elif ! rm -f -- "${HLS_SOURCE_TO_CLEAN}"; then
        MEDIA_WORKSPACE_CLEANUP_SAFE=false
        engine_stderr "Warning: unable to remove the intermediate file: ${HLS_SOURCE_TO_CLEAN}"
    fi
    HLS_SOURCE_TO_CLEAN=''
    HLS_SOURCE_TO_CLEAN_IDENTITY=''
}

# mapfile accepts an unterminated final argument. Count its framing bytes
# against the same open file before exposing any options to FFmpeg.
read_arte_remux_options() {
    local LC_ALL=C
    local source=$1
    local -n destination=$2
    local size='' count='' bytes=0 field=''
    local -a fields=()

    [[ -f ${source} && ! -L ${source} ]] || return 1
    {
        size=$(stat -Lc '%s' -- /proc/self/fd/0) || return 1
        [[ ${size} =~ ^[1-9][0-9]{0,6}$ ]] && ((size <= 1048576)) || return 1
        IFS= read -r -d '' count || return 1
        mapfile -d '' -n 513 -t fields || return 1
    } 2>/dev/null <"${source}" || return 1
    ((${#fields[@]} >= 1 && ${#fields[@]} <= 512)) || return 1
    test "${count}" = "argc=${#fields[@]}" || return 1
    bytes=$((${#count} + 1))
    for field in "${fields[@]}"; do
        [[ -n ${field} ]] || return 1
        bytes=$((bytes + ${#field} + 1))
    done
    test "${bytes}" = "${size}" || return 1
    # shellcheck disable=SC2034 # The nameref returns only the complete argument vector.
    destination=("${fields[@]}")
}

# Validate the complete mktemp reply before command substitution can discard
# NUL or trailing newlines. The caller also checks the producer via pipefail.
read_media_temp_name() {
    local LC_ALL=C
    local parent=$1 kind=$2 record='' suffix=''

    case ${kind} in
        result | path) ;;
        remux) suffix='.mkv' ;;
        *) return 1 ;;
    esac

    if IFS= read -r -d '' -n 65536 record; then
        return 1
    elif (($? != 1)) || [[ ${record} != *$'\n' ]]; then
        return 1
    fi
    record=${record%$'\n'}
    [[ ${record##*/} =~ [.]([A-Za-z0-9]{8})([.]mkv)?$ ]] || return 1
    # Keep both the directory and fixed name byte-exact under nocasematch.
    test "${record}" = "${parent%/}/.yt-dlp-${kind}.${BASH_REMATCH[1]}${suffix}" || return 1
    printf '%s' "${record}"
}

# Remux an authenticated intermediate. ARTE additionally validates every
# selected track before publishing the distinct multitrack result name.
remux_hls_result() {
    local hls_source_path
    local hls_source_dir
    local hls_source_name
    local hls_source_stem
    local hls_final_path
    local hls_source_identity=''
    local hls_source_duration_us=''
    local hls_final_duration_us=''
    local pending_remux='' remux_attributes=''
    local ffmpeg_status
    local remux_arguments="${PRIVATE_ARIA2_METADATA}/arte-remux-arguments"
    local -a remux_options=(-map 0 -dn -ignore_unknown -c copy)
    local -a reference_options=()

    # Until both fields are registered, EXIT cannot distinguish the completed
    # source from disposable workspace files, even on a signal during stat.
    MEDIA_WORKSPACE_HANDOFF_PENDING=true
    hls_source_path=$(<"${PATH_RECORD_FD_PATH}") || {
        error 'unable to read the intermediate file path.'
        exit 13
    }

    hls_source_dir=${hls_source_path%/*}
    if [[ ${hls_source_dir} == "${hls_source_path}" ]]; then
        hls_source_dir='.'
    fi
    hls_source_name=${hls_source_path##*/}
    hls_source_stem=${hls_source_name%.*}
    hls_final_path="${hls_source_dir}/${hls_source_stem}.mkv"
    if [[ ${hls_final_path} == "${hls_source_path}" ]]; then
        # A conditional inode replacement is not available through mv. Publish
        # under a distinct no-clobber name and remove the source only after the
        # remuxed result has passed global validation.
        hls_final_path="${hls_source_dir}/${hls_source_stem}.remuxed.mkv"
    fi
    # Authenticate and retain the intermediate before a track validator can
    # refuse it. A refused result remains useful for inspection, not publication.
    # shellcheck disable=SC2310 # Failure rejects an unsafe remux source.
    if ! get_path_identity \
        hls_source_identity "${hls_source_path}" regular-file; then
        error 'the remux source is missing or unsafe.'
        exit 13
    fi
    if [[ -n ${MEDIA_WORKSPACE} ]]; then
        begin_signal_registration
        MEDIA_RETAINED_PATHS+=("${hls_source_path}")
        MEDIA_RETAINED_IDENTITIES+=("${hls_source_identity}")
        MEDIA_WORKSPACE_HANDOFF_PENDING=false
        finish_signal_registration
    fi
    if [[ ${ARTE_ENABLED} == true ]]; then
        hls_final_path="${hls_source_dir}/${hls_source_stem}.tracks.mkv"
        # shellcheck disable=SC2310 # This validator checks each operation explicitly.
        validate_arte_media_file "${hls_source_path}" source || {
            if [[ ${FINAL_MEDIA_VALIDATION_REASON} == probe-timeout ]]; then
                report_arte_probe_stop
            else
                error 'The selected tracks could not be verified in the assembled media. No final file was published.'
            fi
            exit 65
        }
        if [[ -n ${ARTE_SUBTITLE_REFERENCE} ]]; then
            reference_options=(--reference "${ARTE_SUBTITLE_REFERENCE}")
        fi
        python3 -I -B "${ARTE_MEDIA_HELPER}" remux-arguments \
            --expected "${ARTE_EXPECTATION}" --plan "${PRIVATE_ARIA2_PLAN}" \
            "${reference_options[@]}" >"${remux_arguments}"
        # shellcheck disable=SC2310 # Reject the complete vector on any reader failure.
        if ! read_arte_remux_options "${remux_arguments}" remux_options; then
            error 'invalid remux arguments.'
            exit 65
        fi
    fi

    if [[ -e ${hls_final_path} || -L ${hls_final_path} ]]; then
        MEDIA_WORKSPACE_CLEANUP_SAFE=false
        error "the final MKV already exists; refusing to overwrite it: ${hls_final_path}"
        exit 13
    fi

    emit_machine_postprocess started FFmpegVideoRemuxer
    # The probe silences the tool itself. Leave stderr available to EXIT
    # cleanup if either duration check receives an interruption.
    probe_duration_microseconds \
        hls_source_duration_us "${hls_source_path}"
    if [[ ! ${hls_source_duration_us} =~ ^[1-9][0-9]*$ ]]; then
        emit_machine_postprocess error FFmpegVideoRemuxer
        error 'unable to determine the remux source duration; refusing an unverifiable remux.'
        engine_stderr "Last known remux source path (verify before use): ${hls_source_path}"
        exit 65
    fi
    if [[ ${MACHINE_PROGRESS} == true ]]; then
        printf 'FFMPEG_PROGRESS_DURATION|%s\n' "${hls_source_duration_us}"
    fi
    # Keep the temporary pathname, identity and open descriptor one registered
    # resource before a deferred signal can invoke cleanup.
    begin_signal_registration
    # A failed or truncated reply cannot identify a file for
    # chmod, FFmpeg -y or cleanup. A default ACL may restrict owner access
    # further than 0600, so restore those owner bits only after admission.
    # shellcheck disable=SC2310 # The reader checks the complete record explicitly.
    if ! pending_remux=$(mktemp \
        --tmpdir="${hls_source_dir:-/}" \
        --suffix='.mkv' \
        '.yt-dlp-remux.XXXXXXXX' | read_media_temp_name "${hls_source_dir:-/}" remux) \
        || [[ -L ${pending_remux} || ! -f ${pending_remux} ]] \
        || ! remux_attributes=$(LC_ALL=C stat -c '%u:%a:%h:%s' -- "${pending_remux}" 2>/dev/null) \
        || [[ ! ${remux_attributes} =~ ^${EUID}:(0|[246]00):1:0$ ]]; then
        MEDIA_WORKSPACE_CLEANUP_SAFE=false
        finish_signal_registration
        emit_machine_postprocess error FFmpegVideoRemuxer
        error 'unable to create the temporary MKV file.'
        exit 13
    fi
    HLS_REMUX_TMP=${pending_remux}
    # shellcheck disable=SC2310 # Failure rejects an unbound temporary inode.
    if ! chmod -- 600 "${HLS_REMUX_TMP}" \
        || ! get_path_identity \
            HLS_REMUX_TMP_IDENTITY "${HLS_REMUX_TMP}" regular-file; then
        finish_signal_registration
        emit_machine_postprocess error FFmpegVideoRemuxer
        error 'unable to secure the temporary MKV file.'
        exit 13
    fi
    if ! exec {HLS_REMUX_FD}<>"${HLS_REMUX_TMP}"; then
        finish_signal_registration
        emit_machine_postprocess error FFmpegVideoRemuxer
        error 'unable to open the temporary MKV file for authenticated remuxing.'
        exit 13
    fi
    HLS_REMUX_FD_PATH="/proc/${BASHPID}/fd/${HLS_REMUX_FD}"
    # shellcheck disable=SC2310 # Failure rejects an unauthenticated remux descriptor.
    if ! hls_remux_temp_identity_matches; then
        finish_signal_registration
        emit_machine_postprocess error FFmpegVideoRemuxer
        error 'unable to authenticate the temporary MKV descriptor.'
        exit 13
    fi
    finish_signal_registration

    run_supervised_command \
        ffmpeg \
        -hide_banner \
        -loglevel warning \
        -nostdin \
        -nostats \
        -stats_period 0.5 \
        -progress pipe:1 \
        -i "${hls_source_path}" \
        "${remux_options[@]}" \
        -y \
        "${HLS_REMUX_TMP}"
    ffmpeg_status=${DOWNLOAD_STATUS}
    if ((ffmpeg_status != 0)); then
        emit_machine_postprocess error FFmpegVideoRemuxer
        error "unable to remux the intermediate file into MKV (FFmpeg status ${ffmpeg_status})."
        engine_stderr "Last known remux source path (verify before use): ${hls_source_path}"
        exit "${ffmpeg_status}"
    fi
    # Register any cleanup veto before replaying a signal from the probe.
    begin_signal_registration
    # shellcheck disable=SC2310 # A replacement must never reach FFprobe or mv.
    if ! hls_remux_temp_identity_matches; then
        # A later identity check cannot supply the missing duration and
        # track checks. Leave the uncertain name in place, outside cleanup.
        MEDIA_WORKSPACE_CLEANUP_SAFE=false
        HLS_REMUX_TMP=''
        HLS_REMUX_TMP_IDENTITY=''
        close_hls_remux_fd
        finish_signal_registration
        emit_machine_postprocess error FFmpegVideoRemuxer
        error 'the temporary MKV remux changed while FFmpeg was running.'
        exit 13
    fi
    finish_signal_registration

    probe_duration_microseconds \
        hls_final_duration_us "${HLS_REMUX_TMP}"
    if [[ ! ${hls_final_duration_us} =~ ^[1-9][0-9]*$ ]]; then
        emit_machine_postprocess error FFmpegVideoRemuxer
        error 'unable to determine the remuxed MKV duration; refusing to publish an unverifiable result.'
        engine_stderr "Last known remux source path (verify before use): ${hls_source_path}"
        exit 65
    fi
    validate_hls_duration_parity \
        "${hls_source_duration_us}" \
        "${hls_final_duration_us}" \
        "${hls_source_path}"
    if [[ ${ARTE_ENABLED} == true ]]; then
        # shellcheck disable=SC2310 # Failure preserves the unconfirmed source.
        validate_arte_media_file "${HLS_REMUX_TMP}" remux || {
            emit_machine_postprocess error FFmpegVideoRemuxer
            if [[ ${FINAL_MEDIA_VALIDATION_REASON} == probe-timeout ]]; then
                report_arte_probe_stop
            else
                error 'The selected tracks could not be verified in the MKV. No final file was published.'
            fi
            exit 65
        }
    fi
    publish_hls_remux_result \
        "${hls_source_path}" "${hls_final_path}" "${hls_source_identity}"
}

# Leave the creation descriptor in the caller's publication_fd. Scope
# noclobber to this new receipt, never to the existing result-path record.
open_publication_record() {
    local -
    local record=$1
    local created_identity=''

    [[ ! -e ${record} && ! -L ${record} ]] || return 1
    set -C
    # Silence the open failure, leaving EXIT diagnostics visible during
    # the subsequent identity checks.
    { exec {publication_fd}>"${record}"; } 2>/dev/null || return 1
    # shellcheck disable=SC2310 # Only the file just created may be retired by EXIT.
    if ! get_path_identity created_identity "${record}" regular-file \
        || [[ ! ${record} -ef /proc/${BASHPID}/fd/${publication_fd} ]]; then
        exec {publication_fd}>&- || :
        return 1
    fi
    PUBLICATION_RECORD_IDENTITY=${created_identity}
}

publication_record_matches() {
    local LC_ALL=C
    local record=$1 expected=$2 reported='' size
    local descriptor="/proc/${BASHPID}/fd/$3"

    # The helper owes exactly the requested name and one LF. Counting bytes
    # first also catches NULs discarded by read and any additional record.
    [[ -f ${record} && ! -L ${record} && ${record} -ef ${descriptor} ]] || return 1
    size=$(LC_ALL=C stat -Lc '%s' -- "${descriptor}") || return 1
    test "${size}" = "$((${#expected} + 1))" || return 1
    IFS= read -r reported <"${descriptor}" || return 1
    test "${reported}" = "${expected}"
}

# Validate the final media and atomically publish or discard its path record.
validate_and_publish_result() {
    local current_parent_identity=''
    local final_media_path=''
    local opened_record_identity=''
    local published_record_identity=''
    local current_source_identity=''
    local validation_status

    if ! { IFS= read -r final_media_path <"${PATH_RECORD_FD_PATH}"; } 2>/dev/null \
        || [[ -z ${final_media_path} ]]; then
        error 'unable to read the final media path for validation.'
        exit 13
    fi

    if [[ -n ${MEDIA_WORKSPACE} ]]; then
        MEDIA_WORKSPACE_HANDOFF_PENDING=true
        # A remux already bound its final name. Validation must not adopt a
        # replacement between that publication and reading the path record.
        # shellcheck disable=SC2310 # Retain only the validated path's original inode.
        if ! get_path_identity current_source_identity "${final_media_path}" regular-file; then
            error 'the final local media identity is unavailable.'
            exit 73
        fi
        if [[ -n ${MEDIA_RETAINED_PATH} ]] \
            && { ! test "${MEDIA_RETAINED_PATH}" = "${final_media_path}" \
                || [[ ${MEDIA_RETAINED_IDENTITY} != "${current_source_identity}" ]]; }; then
            error 'the remuxed media changed before validation.'
            exit 73
        fi
        MEDIA_RETAINED_PATH=${final_media_path}
        MEDIA_RETAINED_IDENTITY=${current_source_identity}
        MEDIA_WORKSPACE_HANDOFF_PENDING=false
    else
        # shellcheck disable=SC2310 # Preserve validation's reason when the file is absent.
        if ! get_path_identity current_source_identity "${final_media_path}" regular-file; then
            current_source_identity=''
        fi
    fi
    emit_machine_postprocess started MediaValidation

    # Do not invoke validation in a conditional context: Bash would disable
    # errexit throughout the complete validation function.
    set +e
    validate_final_media_file "${final_media_path}" "${MODE}"
    validation_status=$?
    set -e

    if ((validation_status != 0)); then
        emit_machine_postprocess error MediaValidation
        error "the final media file failed validation: ${final_media_path}"
        engine_stderr "Media validation reason: ${FINAL_MEDIA_VALIDATION_REASON:-unknown}"
        case ${FINAL_MEDIA_VALIDATION_REASON:-unknown} in
            missing-or-empty-file)
                engine_stderr '[MEDIA_VALIDATION] Final media validation failed: the file is missing or empty. Inspect the reported media location before retrying.'
                ;;
            missing-audio)
                engine_stderr '[MEDIA_VALIDATION] Final media validation found no audio stream. Inspect the reported media location and selected format before retrying.'
                ;;
            missing-content-video)
                engine_stderr '[MEDIA_VALIDATION] Final media validation found no content video stream. Inspect the reported media location and selected video format before retrying.'
                ;;
            unexpected-content-video)
                engine_stderr '[MEDIA_VALIDATION] Final audio validation found a content video stream. Inspect the reported media location and selected audio format before retrying.'
                ;;
            probe-timeout)
                if [[ ${ARTE_ENABLED} == true ]]; then
                    report_arte_probe_stop
                else
                    engine_stderr '[MEDIA_VALIDATION] FFprobe validation stopped. A timeout or an early process exit is possible. Inspect the reported media location and storage availability before retrying.'
                fi
                ;;
            probe-error | probe-tail-error)
                engine_stderr '[MEDIA_VALIDATION] FFprobe could not validate the media contents. Inspect the reported media location before retrying.'
                ;;
            tail-inconsistent)
                engine_stderr '[MEDIA_VALIDATION] Final media validation could not confirm the declared end of the media. Inspect the reported media location before retrying.'
                ;;
            *)
                engine_stderr '[MEDIA_VALIDATION] Final media validation could not confirm a usable result. Inspect the reported media location and diagnostic output before retrying.'
                ;;
        esac
        engine_stderr 'Validation did not confirm a usable media result. Inspect the media location and any remaining files; no successful result was published.'
        if [[ -n ${HLS_SOURCE_TO_CLEAN} ]]; then
            engine_stderr "Last known remux source path (verify before use): ${HLS_SOURCE_TO_CLEAN}"
        fi
        exit 65
    fi
    if [[ -z ${MEDIA_WORKSPACE} ]]; then
        # Extraction can change the extension. Veto a later resume of this
        # validated local name even if sharing fails before the result receipt.
        RESOURCE_COMPLETED_PATH=${final_media_path}
    fi
    emit_machine_postprocess finished MediaValidation

    if [[ -n ${MEDIA_WORKSPACE} ]]; then
        local publication_record="${PRIVATE_ARIA2_METADATA}/published-path"
        local publication_fd
        local receipt_failed=false
        # Preserve the validated local source on failed/ambiguous network publication.
        MEDIA_RETAINED_PATH=${final_media_path}
        # shellcheck disable=SC2310 # A swapped source cannot be published or deleted.
        if ! get_path_identity current_source_identity "${final_media_path}" regular-file \
            || [[ ${current_source_identity} != "${MEDIA_RETAINED_IDENTITY}" ]]; then
            error 'the validated local media changed before publication.'
            exit 73
        fi
        emit_machine_postprocess started MediaPublication
        # shellcheck disable=SC2310 # Refuse the copy before admitting a worker.
        if ! open_publication_record "${publication_record}"; then
            emit_machine_postprocess error MediaPublication
            error 'unable to open the private media publication record.'
            engine_stderr "Media passed validation before publication. Recheck the local recovery location before use: ${MEDIA_RETAINED_PATH}"
            exit 73
        fi
        run_supervised_command python3 -I -B "${PRIVATE_ARIA2_HELPER}" publish-media \
            --source "${final_media_path}" --source-identity "${MEDIA_RETAINED_IDENTITY}" \
            --output-dir "${FINAL_OUTPUT_DIR}" \
            --output-identity "${FINAL_OUTPUT_IDENTITY}" 1>&"${publication_fd}" {publication_fd}>&-
        final_media_path="${FINAL_OUTPUT_DIR%/}/${final_media_path##*/}"
        # Check the restored descriptor while it still pins the original file.
        # shellcheck disable=SC2310 # A failed observation cannot authorize a result.
        if ((DOWNLOAD_STATUS == 0)) && ! publication_record_matches \
            "${publication_record}" "${final_media_path}" "${publication_fd}"; then
            DOWNLOAD_STATUS=73
            receipt_failed=true
        fi
        close_supervised_capture "${publication_fd}"
        if ((DOWNLOAD_STATUS != 0)); then
            emit_machine_postprocess error MediaPublication
            if [[ ${receipt_failed} == true ]]; then
                error 'unable to record the published media destination.'
            else
                error "unable to publish the final media safely (status ${DOWNLOAD_STATUS})."
            fi
            engine_stderr "Media passed validation before publication. Recheck the local recovery location before use: ${MEDIA_RETAINED_PATH}"
            exit "${DOWNLOAD_STATUS}"
        fi
        # shellcheck disable=SC2310 # Each result check explicitly propagates failure.
        if ! printf '%s\n' "${final_media_path}" >"${PATH_RECORD_FD_PATH}" \
            || ! normalize_path_record "${PATH_RECORD_FD_PATH}" "${FINAL_OUTPUT_DIR}"; then
            emit_machine_postprocess error MediaPublication
            error 'unable to record the published media destination.'
            exit 73
        fi
        MEDIA_RETAINED_PATH=''
        MEDIA_RETAINED_IDENTITY=''
        MEDIA_RETAINED_PATHS=()
        MEDIA_RETAINED_IDENTITIES=()
        emit_machine_postprocess finished MediaPublication
        RESOURCE_COMPLETED_PATH=${final_media_path}
    else
        local share_status=0
        if [[ -n ${current_source_identity} ]]; then
            python3 -I -B "${PRIVATE_ARIA2_HELPER}" share-media \
                --source "${final_media_path}" --source-identity "${current_source_identity}" \
                --state "${RESOURCE_STATE_FILE}" || share_status=$?
            preserve_validation_interrupt "${share_status}"
        fi
        if [[ -z ${current_source_identity} ]] || ((share_status != 0)); then
            error 'unable to confirm the final local media for read access.'
            exit 73
        fi
    fi

    if [[ -n ${RESULT_FILE} ]]; then
        # Reauthenticate both endpoints immediately before publication. The
        # hard link is sourced from the open descriptor so a pathname swap
        # after validation cannot select a different result-record inode.
        # shellcheck disable=SC2310 # Failure rejects an unstable parent.
        if ! get_path_identity \
            current_parent_identity "${RESULT_FILE_PARENT}" directory \
            || [[ ${current_parent_identity} != "${RESULT_FILE_PARENT_IDENTITY}" ]]; then
            error 'the result-file directory changed before publication.'
            exit 13
        fi
        opened_record_identity=$(LC_ALL=C stat -Lc '%d:%i' -- \
            "${PATH_RECORD_FD_PATH}" 2>/dev/null) || {
            error 'unable to reauthenticate the private result-path file.'
            exit 13
        }
        if [[ ${opened_record_identity} != "${PATH_RECORD_IDENTITY}" ]]; then
            error 'the private result-path identity changed before publication.'
            exit 13
        fi
        if ! ln -LT -- "${PATH_RECORD_FD_PATH}" "${RESULT_FILE}"; then
            if [[ -e ${RESULT_FILE} || -L ${RESULT_FILE} ]]; then
                error 'the result file appeared during publication; refusing to overwrite it.'
                exit 13
            fi
            # shellcheck disable=SC2310 # Recheck the parent after the failed link.
            if ! private_directory_chain_is_safe "${RESULT_FILE_PARENT}" \
                || ! get_path_identity current_parent_identity "${RESULT_FILE_PARENT}" directory \
                || [[ ${current_parent_identity} != "${RESULT_FILE_PARENT_IDENTITY}" ]]; then
                error 'the result-file directory changed before fallback publication.'
                exit 13
            fi
            # shellcheck disable=SC2310 # A changed pathname forbids fallback publication.
            if ! path_record_temp_identity_matches "${PATH_RECORD_TMP}"; then
                error 'the private result-path pathname changed during publication.'
                exit 13
            fi
            if ! mv -nT -- "${PATH_RECORD_TMP}" "${RESULT_FILE}" \
                || [[ -e ${PATH_RECORD_TMP} || -L ${PATH_RECORD_TMP} ]]; then
                error 'unable to publish the result file without overwriting an existing path.'
                exit 13
            fi
        fi
        # shellcheck disable=SC2310 # Failure rejects a changed publication.
        if ! get_path_identity \
            published_record_identity "${RESULT_FILE}" regular-file \
            || [[ ${published_record_identity} != "${opened_record_identity}" ]]; then
            error 'the published result-file identity changed during publication.'
            exit 13
        fi
    fi

    # The authenticated descriptor, rather than this mutable pathname, owns
    # the record. Never remove an injected replacement at the temporary name.
    # shellcheck disable=SC2310 # A changed pathname is deliberately preserved.
    if ! remove_owned_path_record_temp "${PATH_RECORD_TMP}"; then
        if [[ -n ${PRIVATE_ARIA2_METADATA} &&
            ${PATH_RECORD_TMP%/*} == "${PRIVATE_ARIA2_METADATA}" ]]; then
            PRIVATE_ARIA2_METADATA_CLEANUP_SAFE=false
        fi
        engine_stderr "Warning: preserving a changed temporary path record: ${PATH_RECORD_TMP}"
    fi
    RESULT_FILE_TMP=''
    INTERNAL_PATH_FILE_TMP=''
    PATH_RECORD_TMP=''
    if ! exec {PATH_RECORD_FD}>&-; then
        engine_stderr 'Warning: unable to close the private result-path descriptor.'
    fi
    PATH_RECORD_FD=''
    PATH_RECORD_FD_PATH=''
    PATH_RECORD_IDENTITY=''

    if [[ -n ${HLS_SOURCE_TO_CLEAN} ]]; then
        remove_repaired_hls_source
    fi
}

# Convert transport status into the final validated success/failure contract.
finalize_download() {
    local status

    if ((DOWNLOAD_STATUS != 0)); then
        status=${DOWNLOAD_STATUS}
        engine_stderr '' "Download failed with exit code ${status}."
        if [[ ${SHUTDOWN_REQUESTED} != true ]] \
            && ((status != 129 && status != 130 && status != 143)); then
            engine_stderr '[ENGINE_DOWNLOAD] Media transfer failed. The exit status alone does not distinguish access, network or format-selection problems. Review the diagnostic output before retrying.'
        fi
        exit "${status}"
    fi

    normalize_successful_path_record
    if [[ ${YOUTUBE_HLS_FIREFOX} == true || ${ARTE_ENABLED} == true ]]; then
        remux_hls_result
    fi
    validate_and_publish_result
    if [[ ${ARTE_ENABLED} == true ]]; then
        if ! python3 -I -B "${ARTE_MEDIA_HELPER}" cleanup-components \
            --expected "${ARTE_EXPECTATION}" --plan "${PRIVATE_ARIA2_PLAN}" \
            --records "${ARTE_COMPONENT_RECORDS}"; then
            MEDIA_WORKSPACE_CLEANUP_SAFE=false
            engine_stderr 'Warning: the validated MKV was published. Source component cleanup could not be confirmed.'
        fi
        ARTE_MEDIA_VALIDATION_PENDING=false
    fi
    print_human_line ''
    print_human_line 'Download completed successfully.'
}

main() {
    # Engine protocol words and file identities remain literal even when the
    # launching shell exports nocasematch through BASHOPTS.
    shopt -u nocasematch
    trap cleanup EXIT
    trap 'request_shutdown HUP 129' HUP
    trap 'request_shutdown INT 130' INT
    trap 'request_shutdown TERM 143' TERM
    trap 'if [[ ${SHUTDOWN_REQUESTED} == true && ${DOWNLOAD_FORCE_STOP} != true ]]; then signal_download_worker KILL; fi' CONT

    parse_arguments "$@"
    resolve_requested_url
    validate_mode_selection
    initialize_runtime_dependencies

    prepare_output_directory

    prepare_private_work_files

    configure_download_options
    plan_selected_transport
    acquire_resource_reservations
    if [[ -n ${MEDIA_WORKSPACE} ]]; then
        python3 -I -B "${PRIVATE_ARIA2_HELPER}" check-space \
            --plan "${PRIVATE_ARIA2_PLAN}" --output-dir "${OUTPUT_DIR}" || {
            preserve_validation_interrupt "$?"
            error 'unable to confirm available space for the local media workspace.'
            exit 73
        }
    fi
    if [[ ${ARTE_ENABLED} == true ]]; then
        prepare_arte_subtitles
    fi
    configure_download_reporting
    execute_selected_transport
    finalize_download

}

main "$@"
