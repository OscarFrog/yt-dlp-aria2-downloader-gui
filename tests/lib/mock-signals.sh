#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/lib/mock-signals.sh
# Purpose     : Qualify CLI and GUI signal registration, shutdown, and descendants.
# ==============================================================================

# Source-only signal fixtures skip the startup path that normally loads the library.
write_mock_signal_functions() {
    sed '$d' "${PROJECT_DIR}/src/$1" || return $?
    cat -- "${PROJECT_DIR}/src/private-process-signals.sh"
}

# Caller-owned globals: declare names without assigning values or changing
# their existing readonly/export/array attributes, including function sourcing.
declare -g \
    TEST_ROOT PROJECT_DIR OUTPUT_DIR MOCK_GROUP \
    MOCK_PLAN_CALL_LOG MOCK_POST_CALL_LOG \
    ASSERT_OUTPUT REAL_SETSID CLI_SIGNAL_REGISTRATION_UNDER_TEST \
    MOCK_RUNTIME_MANAGER_LOG MANAGED_ENGINE_UNDER_TEST RUNTIME_DIR \
    GUI_UNDER_TEST GUI_SIGNAL_UNDER_TEST GUI_SIGNAL_REGISTRATION_UNDER_TEST \
    GUI_GROUP_CHILD_UNDER_TEST GUI_GROUP_DESCENDANT_UNDER_TEST ASSERT_STDERR

# Sourced by mock-integration.sh in the same Bash process. Helpers and tests
# share its PROJECT_DIR, private TEST_ROOT paths, command doubles and assertions;
# invocation remains under the entry point's options, traps and group dispatch.

test_mock_signal_cli_download() {
    local cli_engine_pid cli_engine_status cli_signal_log cli_started_marker
    local cli_termination_marker

    # A signal sent only to the CLI wrapper PID must reach the isolated yt-dlp
    # process group and must not leave aria2c/FFmpeg-style descendants behind.
    cli_started_marker="${TEST_ROOT}/cli-worker-started"
    cli_termination_marker="${TEST_ROOT}/cli-worker-terminated"
    cli_signal_log="${TEST_ROOT}/cli-signal.log"
    prepare_argument_log 'cli-signal-forwarding'
    env MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_LONG_DOWNLOAD=1 \
        MOCK_STARTED_MARKER="${cli_started_marker}" \
        MOCK_TERMINATION_MARKER="${cli_termination_marker}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=cli-signal' \
        >"${cli_signal_log}" 2>&1 &
    cli_engine_pid=$!
    wait_for_file "${cli_started_marker}" 10 'CLI worker startup'
    wait_for_worker_registration_cleanup 5 \
        'CLI worker readiness cleanup'
    kill -TERM -- "${cli_engine_pid}"
    cli_engine_status=0
    wait "${cli_engine_pid}" || cli_engine_status=$?
    assert_equals '143' "${cli_engine_status}" 'CLI TERM exit status'
    wait_for_file "${cli_termination_marker}" 10 'CLI child process receives TERM'
    assert_mock_term_receipt "${cli_termination_marker}" "CLI download"
    assert_no_test_processes 'CLI signal forwarding left worker processes'
}

test_mock_signal_cli_aria2_diagnostic() {
    local engine_pid engine_status signal_log started_marker termination_marker

    # Cooperative cancellation must drain aria2 diagnostics until its handler
    # completes. Closing either filter early would break the producer's pipe.
    started_marker="${TEST_ROOT}/aria2-signal-diagnostic-started"
    termination_marker="${TEST_ROOT}/aria2-signal-diagnostic-terminated"
    signal_log="${TEST_ROOT}/aria2-signal-diagnostic.log"
    prepare_argument_log 'aria2-signal-diagnostic'
    env MOCK_LONG_DOWNLOAD=1 MOCK_ARIA2_SIGNAL_DIAGNOSTIC=1 \
        MOCK_STARTED_MARKER="${started_marker}" \
        MOCK_TERMINATION_MARKER="${termination_marker}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=aria2-signal-diagnostic' \
        >"${signal_log}" 2>&1 &
    engine_pid=$!
    wait_for_file "${started_marker}" 10 'aria2 diagnostic producer startup'
    wait_for_worker_registration_cleanup 5 'aria2 diagnostic worker readiness cleanup'
    kill -TERM -- "${engine_pid}"
    engine_status=0
    wait "${engine_pid}" || engine_status=$?
    assert_equals '143' "${engine_status}" 'aria2 diagnostic cancellation status'
    wait_for_file "${termination_marker}" 10 'aria2 diagnostic signal handler completion'
    assert_mock_term_receipt "${termination_marker}" "CLI aria2 diagnostic"
    assert_file_contains "${signal_log}" \
        'Final aria2 diagnostic: [REDACTED_URL]' \
        'aria2 signal diagnostic drains through both filters'
    assert_file_not_contains "${signal_log}" 'cancel-token' \
        'aria2 signal diagnostic remains private'
    assert_no_test_processes 'aria2 signal diagnostic left worker processes'
}

test_mock_signal_cleanup_requires_quiescence() {
    local source_copy="${TEST_ROOT}/download-video-cleanup-quiescence.sh"
    local fixture_script="${TEST_ROOT}/cleanup-quiescence-fixture.sh"
    local case_root diagnostic_log lock_file retained_lock_fd stop_status
    local fixture_status relative_path lock_status expected staging
    local -a active_paths=(
        worker.pgid worker.pgid.tmp worker.ready worker.ready.tmp
        runtime.attestation url.batch
        output/path.record output/remux.mkv
        output/.yt-dlp-aria2.AbcD1234/plan.json
        output/.yt-dlp-aria2.AbcD1234/item-001.download
        output/.yt-dlp-aria2.AbcD1234/.yt-dlp-aria2-owner-v1
    )

    write_mock_signal_functions download-video.sh >"${source_copy}"
    chmod 0600 -- "${source_copy}"
    cat >"${fixture_script}" <<'EOF_CLEANUP_QUIESCENCE'
#!/usr/bin/env bash
set -euo pipefail

# Load the real cleanup and identity checks without starting a download.
# shellcheck disable=SC1090
source "$1"
fixture_root=$2
MOCK_STOP_STATUS=$3
OUTPUT_LOCK_FD=$4
OUTPUT_DIR="${fixture_root}/output"
mkdir -m 700 -- "${OUTPUT_DIR}"
DOWNLOAD_PGID_FILE="${fixture_root}/worker.pgid"
DOWNLOAD_READY_FILE="${fixture_root}/worker.ready"
RUNTIME_ATTESTATION_TMP="${fixture_root}/runtime.attestation"
YTDLP_BATCH_FILE_TMP="${fixture_root}/url.batch"
PATH_RECORD_TMP="${OUTPUT_DIR}/path.record"
HLS_REMUX_TMP="${OUTPUT_DIR}/remux.mkv"
PRIVATE_ARIA2_STAGING="${OUTPUT_DIR}/.yt-dlp-aria2.AbcD1234"
mkdir -m 700 -- "${PRIVATE_ARIA2_STAGING}"
PRIVATE_ARIA2_PLAN="${PRIVATE_ARIA2_STAGING}/plan.json"
for active_path in \
    "${DOWNLOAD_PGID_FILE}" "${DOWNLOAD_PGID_FILE}.tmp" \
    "${DOWNLOAD_READY_FILE}" "${DOWNLOAD_READY_FILE}.tmp" \
    "${RUNTIME_ATTESTATION_TMP}" "${YTDLP_BATCH_FILE_TMP}" \
    "${PATH_RECORD_TMP}" "${HLS_REMUX_TMP}" "${PRIVATE_ARIA2_PLAN}" \
    "${PRIVATE_ARIA2_STAGING}/item-001.download"; do
    printf 'active state\n' >"${active_path}"
done
printf '%s\n' "${PRIVATE_ARIA2_STAGING_MARKER_VALUE}" \
    >"${PRIVATE_ARIA2_STAGING}/${PRIVATE_ARIA2_STAGING_MARKER}"
open_private_path_record "${PATH_RECORD_TMP}"
get_path_identity RUNTIME_ATTESTATION_IDENTITY "${RUNTIME_ATTESTATION_TMP}" regular-file
get_path_identity YTDLP_BATCH_PARENT_IDENTITY "${YTDLP_BATCH_FILE_TMP%/*}" directory
get_path_identity YTDLP_BATCH_FILE_IDENTITY "${YTDLP_BATCH_FILE_TMP}" regular-file
get_path_identity HLS_REMUX_TMP_IDENTITY "${HLS_REMUX_TMP}" regular-file
exec {HLS_REMUX_FD}<>"${HLS_REMUX_TMP}"
HLS_REMUX_FD_PATH="/proc/${BASHPID}/fd/${HLS_REMUX_FD}"
get_path_identity PRIVATE_ARIA2_STAGING_IDENTITY \
    "${PRIVATE_ARIA2_STAGING}" directory
get_path_identity PRIVATE_ARIA2_PLAN_IDENTITY \
    "${PRIVATE_ARIA2_PLAN}" regular-file

# Simulate the bounded wait result, without signaling any process or requiring
# an uninterruptible kernel I/O operation. Every cleanup operation stays real.
DOWNLOAD_WORKER_PID=${BASHPID}
stop_download_worker() {
    return "${MOCK_STOP_STATUS}"
}
trap cleanup EXIT
exit 42
EOF_CLEANUP_QUIESCENCE

    printf '%s\n' 'Mock scenario: cleanup-requires-worker-quiescence'
    for stop_status in 1 0; do
        case_root="${TEST_ROOT}/cleanup-quiescence-${stop_status}"
        diagnostic_log="${TEST_ROOT}/cleanup-quiescence-${stop_status}.log"
        mkdir -m 700 -- "${case_root}"
        lock_file="${case_root}/destination.lock"
        # Retain the same open file description as the cleanup subprocess.
        # Closing its copy must preserve our lock; explicit LOCK_UN clears it.
        exec {retained_lock_fd}>"${lock_file}"
        flock --exclusive "${retained_lock_fd}"
        fixture_status=0
        bash "${fixture_script}" "${source_copy}" \
            "${case_root}" "${stop_status}" "${retained_lock_fd}" \
            >"${diagnostic_log}" 2>&1 || fixture_status=$?
        assert_equals 42 "${fixture_status}" \
            "cleanup preserves exit status with stop status ${stop_status}"

        for relative_path in "${active_paths[@]}"; do
            if ((stop_status != 0)); then
                expected='active state'
                if [[ ${relative_path} == */.yt-dlp-aria2-owner-v1 ]]; then
                    expected='yt-dlp-aria2-private-staging-v1'
                fi
                [[ -f ${case_root}/${relative_path} && ! -L ${case_root}/${relative_path} ]] \
                    || fail "Unconfirmed stop lost active file: ${relative_path}"
                assert_file_text_lf "${case_root}/${relative_path}" "${expected}" \
                    "Unconfirmed stop changed active file: ${relative_path}" "Cannot compare ${relative_path}"
            else
                [[ ! -e ${case_root}/${relative_path} && ! -L ${case_root}/${relative_path} ]] \
                    || fail "Confirmed stop retained active state: ${relative_path}"
            fi
        done
        if ((stop_status != 0)); then
            assert_file_contains "${diagnostic_log}" 'Warning:' \
                'unconfirmed stop emits a warning'
            assert_file_contains "${diagnostic_log}" 'preserv' \
                'unconfirmed stop explains state preservation'
        else
            staging="${case_root}/output/.yt-dlp-aria2.AbcD1234"
            [[ ! -e ${staging} && ! -L ${staging} ]] \
                || fail 'Confirmed stop retained the owned private staging directory.'
            [[ ! -s ${diagnostic_log} ]] \
                || fail 'Confirmed cleanup emitted an unexpected warning.'
        fi
        # Only the dedicated conflict status proves that another description holds the lock.
        lock_status=0
        flock --exclusive --nonblock --conflict-exit-code 42 "${lock_file}" true || lock_status=$?
        case ${lock_status} in
            42) ;;
            0) fail "Cleanup released the inherited destination lock (stop status ${stop_status})." ;;
            *) test_error "Unable to inspect the inherited destination lock (flock status ${lock_status})." ;;
        esac
        exec {retained_lock_fd}>&-
        lock_status=0
        flock --exclusive --nonblock --conflict-exit-code 42 "${lock_file}" true || lock_status=$?
        case ${lock_status} in
            0) ;;
            42) fail 'The reservation remained locked after the last descriptor closed.' ;;
            *) test_error "Unable to inspect the destination lock after close (flock status ${lock_status})." ;;
        esac
    done
}

test_mock_signal_unbound_directory_registration() {
    local source_copy="${TEST_ROOT}/download-video-unbound-directory-source.sh"
    local harness_path="${TEST_ROOT}/download-video-unbound-directory-harness.sh"
    local resource case_root expected_status expected_error parent prefix receipt_status
    local -a changed_replacements=() matches=()

    write_mock_signal_functions download-video.sh >"${source_copy}"
    cat >"${harness_path}" <<'EOF_UNBOUND_DIRECTORY_HARNESS'
#!/usr/bin/env bash
set -euo pipefail
# shellcheck disable=SC1090 # The test passes the engine function-only copy.
source "$1"
readonly REGISTRATION_CASE_ROOT=$2
readonly REGISTRATION_RESOURCE=$3
readonly PRIVATE_ARIA2_HELPER=$4
readonly REGISTRATION_OWNER_BASHPID=${BASHPID}
OUTPUT_DIR="${REGISTRATION_CASE_ROOT}/output"
OUTPUT_LOCK_ROOT="${REGISTRATION_CASE_ROOT}/lock"
RESULT_FILE=''
MACHINE_PROGRESS=false
URL='https://example.invalid/registration'
mkdir -m 0700 -- "${OUTPUT_DIR}" "${OUTPUT_LOCK_ROOT}" \
    "${REGISTRATION_CASE_ROOT}/media-root"
trap cleanup EXIT

# Force only workspace selection; acquisition and cleanup use real descriptors
# and the production Python helper. The destination lock has no role here.
acquire_output_lock() { :; }
python3() {
    if [[ $1 == -I && ${2-} == -S ]]; then
        command python3 "$@"
        return
    fi
    [[ $# -ge 3 && $1 == -I && $2 == -B ]] || exit 98
    if [[ $3 == "${PRIVATE_ARIA2_HELPER}" ]]; then
        case ${4:-} in
            media-local-safe)
                [[ $# == 7 && $5 == --output-dir && $7 == --print-verdict ]] || exit 98
                printf 'workspace\n'
                return 0
                ;;
            private-root)
                printf '%s\n' "${REGISTRATION_CASE_ROOT}/media-root"
                return 0
                ;;
        esac
    fi
    command python3 "$@"
}

replace_unbound_directory() {
    local candidate=''
    [[ ${BASHPID} == "${REGISTRATION_OWNER_BASHPID}" ]] || return 0
    case ${REGISTRATION_RESOURCE} in
        metadata)
            [[ -n ${PRIVATE_ARIA2_METADATA_FD} && -z ${PRIVATE_ARIA2_METADATA_IDENTITY} ]] \
                && candidate=${PRIVATE_ARIA2_METADATA}
            ;;
        staging)
            [[ -n ${PRIVATE_ARIA2_STAGING_FD} && -z ${PRIVATE_ARIA2_STAGING_IDENTITY} ]] \
                && candidate=${PRIVATE_ARIA2_STAGING}
            ;;
        workspace)
            [[ -n ${MEDIA_WORKSPACE_FD} && -z ${MEDIA_WORKSPACE_IDENTITY} ]] \
                && candidate=${MEDIA_WORKSPACE}
            ;;
    esac
    [[ -n ${candidate} ]] || return 0
    trap - DEBUG
    printf '%s\n' "${candidate}" >"${REGISTRATION_CASE_ROOT}/created-path"
    mv -- "${candidate}" "${REGISTRATION_CASE_ROOT}/original-directory"
    mkdir -m 0700 -- "${candidate}"
    printf '%s\n' "${PRIVATE_ARIA2_STAGING_MARKER_VALUE}" \
        >"${candidate}/${PRIVATE_ARIA2_STAGING_MARKER}"
    printf 'foreign replacement must survive\n' >"${candidate}/plan.json"
    # Do not interrupt here: the real path probe must first observe the new
    # inode, then reject its mismatch with the descriptor of the old inode.
}

set -T
trap replace_unbound_directory DEBUG
if [[ ${REGISTRATION_RESOURCE} == workspace ]]; then
    prepare_output_directory
else
    prepare_private_work_files
fi
printf 'FAIL: descriptor/path identity mismatch was accepted\n' >&2
exit 99
EOF_UNBOUND_DIRECTORY_HARNESS

    for resource in metadata workspace staging; do
        case_root="${TEST_ROOT}/unbound-directory-${resource}"
        mkdir -m 0700 -- "${case_root}"
        expected_status=73
        prefix=.yt-dlp-aria2
        case ${resource} in
            metadata)
                parent="${case_root}/lock"
                expected_error='unable to authenticate the local private metadata directory.'
                ;;
            workspace)
                parent="${case_root}/media-root"
                prefix=.media-work
                expected_error='unable to authenticate the local media workspace.'
                ;;
            staging)
                parent="${case_root}/output"
                expected_status=13
                expected_error='unable to identify the private aria2 staging directory.'
                ;;
            *) test_error 'Unexpected unbound directory resource.' ;;
        esac
        printf 'Mock scenario: unbound-directory-%s\n' "${resource}"
        assert_status "${expected_status}" \
            "${resource} acquisition rejects mismatched descriptor and pathname" \
            timeout 10 bash "${harness_path}" "${source_copy}" "${case_root}" \
            "${resource}" "${PROJECT_DIR}/src/private-aria2-plan.py"
        assert_text_contains $'\n'"${ASSERT_OUTPUT}"$'\n' $'\n'"Error: ${expected_error}"$'\n' \
            "${resource} acquisition reported its identity mismatch"
        [[ -d ${case_root} && ! -L ${case_root} ]] || fail "Missing or redirected ${resource} case root."
        [[ -d ${case_root}/original-directory && ! -L ${case_root}/original-directory ]] \
            || fail "The original ${resource} descriptor's directory was removed or redirected."

        # Discover the replacement under the fixture parent before trusting the
        # injection receipt. Keep collecting content failures across resources.
        [[ -d ${parent} && ! -L ${parent} ]] || fail "Missing or redirected ${resource} parent."
        matches=("${parent}"/"${prefix}".????????)
        receipt_status=1
        if [[ ${#matches[@]} == 1 && -d ${matches[0]} && ! -L ${matches[0]} ]]; then
            assert_mock_receipt "${case_root}/created-path" "${matches[0]}" \
                "${resource} created path"
            if [[ -f ${matches[0]}/plan.json && ! -L ${matches[0]}/plan.json ]]; then
                receipt_status=0
                # shellcheck disable=SC2310 # Capture the assertion's explicit verdict for aggregation.
                (assert_mock_receipt "${matches[0]}/plan.json" 'foreign replacement must survive' \
                    "${resource} replacement contents") || receipt_status=$?
            fi
        fi
        case ${receipt_status} in
            0) ;;
            1)
                (printf 'FAIL: Missing or changed unbound %s replacement.\n' "${resource}") >&2 || :
                changed_replacements+=("${resource}")
                ;;
            *) exit "${receipt_status}" ;;
        esac
    done
    ((${#changed_replacements[@]} == 0)) \
        || fail "Missing or changed unbound replacement directories: ${changed_replacements[*]}"
}

test_mock_signal_private_media_registration() {
    local source_copy="${TEST_ROOT}/download-video-media-registration-source.sh"
    local harness_path="${TEST_ROOT}/download-video-media-registration-harness.sh"
    local resource checkpoint signal_name case_root created_path expected_status
    local original_identity=''
    local -a checkpoints=()

    write_mock_signal_functions download-video.sh >"${source_copy}"
    chmod 0600 -- "${source_copy}"
    cat >"${harness_path}" <<'EOF_MEDIA_REGISTRATION_HARNESS'
#!/usr/bin/env bash
set -euo pipefail
# shellcheck disable=SC1090 # The test passes the engine function-only copy.
source "$1"
readonly REGISTRATION_CASE_ROOT=$2
readonly REGISTRATION_RESOURCE=$3
readonly REGISTRATION_CHECKPOINT=$4
readonly REGISTRATION_SIGNAL=$5
readonly PRIVATE_ARIA2_HELPER=$6
readonly REGISTRATION_OWNER_BASHPID=${BASHPID}
OUTPUT_DIR="${REGISTRATION_CASE_ROOT}/output"
OUTPUT_LOCK_ROOT="${REGISTRATION_CASE_ROOT}/lock"
RESULT_FILE=''
MACHINE_PROGRESS=false
mkdir -m 0700 -- "${OUTPUT_DIR}" "${OUTPUT_LOCK_ROOT}"
URL='https://example.invalid/registration'

if [[ ${REGISTRATION_RESOURCE} == remux ]]; then
    printf 'repaired source must survive\n' >"${OUTPUT_DIR}/source.ts"
    PATH_RECORD_TMP="${REGISTRATION_CASE_ROOT}/path-record"
    printf '%s\n' "${OUTPUT_DIR}/source.ts" >"${PATH_RECORD_TMP}"
    open_private_path_record "${PATH_RECORD_TMP}"
fi

trap cleanup EXIT
trap 'request_shutdown HUP 129' HUP
trap 'request_shutdown INT 130' INT
trap 'request_shutdown TERM 143' TERM

inject_media_signal() {
    [[ ! -e ${REGISTRATION_CASE_ROOT}/injected ]] || return 0
    printf '%s\n' "${REGISTRATION_SIGNAL}" >"${REGISTRATION_CASE_ROOT}/injected"
    kill "-${REGISTRATION_SIGNAL}" -- "${REGISTRATION_OWNER_BASHPID}"
}

mktemp() {
    local created=''
    created=$(command mktemp "$@") || return
    if [[ ${created%/*} == "${OUTPUT_DIR}" &&
        (${created##*/} == .yt-dlp-aria2.* ||
            ${created##*/} == .yt-dlp-remux.*.mkv) ]]; then
        printf '%s\n' "${created}" >"${REGISTRATION_CASE_ROOT}/created-path"
        if [[ ${REGISTRATION_CHECKPOINT} == create ]]; then
            # Deliver after creation but before the command substitution has
            # returned the path to the engine's registration variable.
            inject_media_signal
        fi
    fi
    printf '%s\n' "${created}"
}

chmod() {
    local candidate=${*: -1}
    if [[ ${REGISTRATION_CHECKPOINT} == chmod-failure &&
        -f ${REGISTRATION_CASE_ROOT}/created-path &&
        ${candidate} == "$(<"${REGISTRATION_CASE_ROOT}/created-path")" ]]; then
        inject_media_signal
        return 1
    fi
    command chmod "$@"
}

stat() {
    local candidate=${*: -1}
    if [[ ${REGISTRATION_CHECKPOINT} == fd-failure && $1 == -Lc &&
        ((${REGISTRATION_RESOURCE} == staging &&
            -n ${PRIVATE_ARIA2_STAGING_FD} &&
            ${candidate} == "/proc/${BASHPID}/fd/${PRIVATE_ARIA2_STAGING_FD}") ||
            (${REGISTRATION_RESOURCE} == remux &&
                -n ${HLS_REMUX_FD_PATH} && ${candidate} == "${HLS_REMUX_FD_PATH}")) ]]; then
        inject_media_signal
        return 1
    fi
    command stat "$@"
}

replace_media_path() {
    if [[ ${REGISTRATION_RESOURCE} == staging ]]; then
        mv -- "${PRIVATE_ARIA2_STAGING}" "${REGISTRATION_CASE_ROOT}/original-staging"
        mkdir -m 0700 -- "${PRIVATE_ARIA2_STAGING}"
        # A plausible marker and allowed child cannot authenticate a changed
        # directory, even when its identity is observed after the FD opened.
        printf '%s\n' "${PRIVATE_ARIA2_STAGING_MARKER_VALUE}" \
            >"${PRIVATE_ARIA2_STAGING}/${PRIVATE_ARIA2_STAGING_MARKER}"
        printf 'foreign replacement must survive\n' \
            >"${PRIVATE_ARIA2_STAGING}/item-001.download"
    else
        mv -- "${HLS_REMUX_TMP}" "${REGISTRATION_CASE_ROOT}/original-remux"
        printf 'foreign replacement must survive\n' >"${HLS_REMUX_TMP}"
    fi
}

inject_media_checkpoint() {
    local command_under_test=$1
    local matched=false
    local complete=false

    [[ ${BASHPID} == "${REGISTRATION_OWNER_BASHPID}" &&
        ! -e ${REGISTRATION_CASE_ROOT}/injected ]] || return 0
    if [[ ${REGISTRATION_RESOURCE} == staging ]]; then
        if [[ -n ${PRIVATE_ARIA2_STAGING_IDENTITY} &&
            -n ${PRIVATE_ARIA2_STAGING_FD} &&
            -f ${PRIVATE_ARIA2_STAGING}/${PRIVATE_ARIA2_STAGING_MARKER} ]]; then
            complete=true
        fi
        case ${REGISTRATION_CHECKPOINT} in
            chmod)
                [[ ${command_under_test} == 'command exec {PRIVATE_ARIA2_STAGING_FD}'* ]] \
                    && matched=true
                ;;
            fd | replacement-before-identity)
                [[ -n ${PRIVATE_ARIA2_STAGING_FD} &&
                    -z ${PRIVATE_ARIA2_STAGING_IDENTITY} ]] && matched=true
                ;;
            identity)
                [[ -n ${PRIVATE_ARIA2_STAGING_IDENTITY} ]] && matched=true
                ;;
            marker)
                [[ ${command_under_test} == 'chmod -- 600 "${staging_marker_path}"' &&
                    ${staging_marker_path:-} == "${PRIVATE_ARIA2_STAGING}/${PRIVATE_ARIA2_STAGING_MARKER}" ]] \
                    && matched=true
                ;;
            finish | replacement)
                [[ ${complete} == true &&
                    (${command_under_test} == finish_signal_registration ||
                        ${command_under_test} == PRIVATE_ARIA2_PLAN=*) ]] && matched=true
                ;;
        esac
    else
        [[ -n ${HLS_REMUX_TMP_IDENTITY} && -n ${HLS_REMUX_FD_PATH} ]] \
            && complete=true
        case ${REGISTRATION_CHECKPOINT} in
            chmod)
                [[ ${command_under_test} == 'get_path_identity HLS_REMUX_TMP_IDENTITY '* ]] \
                    && matched=true
                ;;
            identity | open-failure)
                [[ -n ${HLS_REMUX_TMP_IDENTITY} && -z ${HLS_REMUX_FD} ]] && matched=true
                ;;
            fd)
                [[ -n ${HLS_REMUX_FD} && -z ${HLS_REMUX_FD_PATH} ]] && matched=true
                ;;
            replacement-before-fd)
                [[ ${command_under_test} == 'command exec {HLS_REMUX_FD}'* ]] && matched=true
                ;;
            finish | replacement)
                [[ ${complete} == true &&
                    (${command_under_test} == finish_signal_registration ||
                        ${command_under_test} == run_supervised_command*) ]] && matched=true
                ;;
        esac
    fi
    [[ ${matched} == true ]] || return 0
    trap - DEBUG
    if [[ ${REGISTRATION_CHECKPOINT} == open-failure ]]; then
        mv -- "${HLS_REMUX_TMP}" "${REGISTRATION_CASE_ROOT}/original-remux"
        mkdir -- "${HLS_REMUX_TMP}"
    elif [[ ${REGISTRATION_CHECKPOINT} == replacement* ]]; then
        replace_media_path
    fi
    inject_media_signal
    if [[ ${REGISTRATION_CHECKPOINT} == open-failure ]]; then
        [[ -o posix && ${DEFERRED_SIGNAL_STATUS} == 129 ]] || exit 91
        printf '%s\n' "${HLS_REMUX_TMP_IDENTITY}" >"${REGISTRATION_CASE_ROOT}/deferred"
    fi
}

# Only the duration probe is a stand-in. Acquisition, authentication, signal
# handlers and cleanup are loaded unchanged from the production engine.
probe_duration_microseconds() { printf -v "$1" '%s' 1000000; }
run_supervised_command() {
    printf 'FAIL: remux command started before signal replay\n' >&2
    exit 99
}
set -T
trap 'inject_media_checkpoint "${BASH_COMMAND}"' DEBUG
if [[ ${REGISTRATION_RESOURCE} == staging ]]; then
    prepare_private_work_files
else
    remux_hls_result
fi
printf 'FAIL: test did not inject a signal\n' >&2
exit 99
EOF_MEDIA_REGISTRATION_HARNESS
    chmod 0600 -- "${harness_path}"

    for resource in staging remux; do
        checkpoints=(create chmod identity fd finish replacement chmod-failure fd-failure)
        if [[ ${resource} == staging ]]; then
            checkpoints+=(marker replacement-before-identity)
        else
            checkpoints+=(replacement-before-fd)
        fi
        for checkpoint in "${checkpoints[@]}"; do
            for signal_name in HUP INT TERM; do
                case_root="${TEST_ROOT}/media-registration-${resource}-${checkpoint}-${signal_name}"
                mkdir -m 0700 -- "${case_root}"
                case ${signal_name} in
                    HUP) expected_status=129 ;;
                    INT) expected_status=130 ;;
                    TERM) expected_status=143 ;;
                    *) fail "Unsupported media-registration signal: ${signal_name}" ;;
                esac
                printf 'Mock scenario: media-registration-%s-%s-%s\n' \
                    "${resource}" "${checkpoint}" "${signal_name}"
                assert_status "${expected_status}" \
                    "${resource} ${checkpoint} acquisition preserves ${signal_name} status" \
                    timeout 10 bash "${harness_path}" "${source_copy}" "${case_root}" \
                    "${resource}" "${checkpoint}" "${signal_name}" \
                    "${PROJECT_DIR}/src/private-aria2-plan.py"
                assert_file_has_line "${case_root}/injected" "${signal_name}" \
                    'the requested acquisition signal was actually delivered'
                IFS= read -r created_path <"${case_root}/created-path"
                case ${checkpoint} in
                    replacement*)
                        if [[ ${resource} == staging ]]; then
                            assert_file_has_line "${created_path}/item-001.download" \
                                'foreign replacement must survive' \
                                'acquisition cleanup preserves a replaced staging directory'
                        else
                            assert_file_has_line "${created_path}" \
                                'foreign replacement must survive' \
                                'acquisition cleanup preserves a replaced remux inode'
                        fi
                        ;;
                    chmod-failure | fd-failure)
                        [[ -e ${created_path} ]] \
                            || fail "Failed authentication deleted ambiguous ${resource}: ${created_path}"
                        assert_text_contains "${ASSERT_OUTPUT}" 'preserving' \
                            'failed authentication reports conservative preservation'
                        ;;
                    *)
                        [[ ! -e ${created_path} && ! -L ${created_path} ]] \
                            || fail "Acquisition ${signal_name} stranded authenticated ${resource}: ${created_path}"
                        ;;
                esac
                assert_directory_empty "${case_root}/lock" \
                    'media acquisition signal cleans the authenticated metadata parent'
                if [[ ${resource} == remux ]]; then
                    assert_file_has_line "${case_root}/output/source.ts" \
                        'repaired source must survive' \
                        'remux acquisition cancellation preserves the repaired source'
                fi
            done
        done
    done

    # A regular replacement reaches the identity check. A directory rejects the open.
    case_root="${TEST_ROOT}/media-registration-remux-open-failure-HUP"
    mkdir -m 0700 -- "${case_root}"
    assert_status 129 'POSIX remux open failure preserves HUP' \
        timeout 10 bash -o posix "${harness_path}" "${source_copy}" "${case_root}" \
        remux open-failure HUP "${PROJECT_DIR}/src/private-aria2-plan.py"
    IFS= read -r created_path <"${case_root}/created-path"
    assert_text_contains "${ASSERT_OUTPUT}" "${created_path}:" 'opening the remux file failed'
    assert_directory_empty "${created_path}" 'the remux replacement survives'
    original_identity=$(stat -c '%d:%i' -- "${case_root}/original-remux") \
        || fail 'Unable to inspect the displaced remux file.'
    assert_file_has_line "${case_root}/deferred" "${original_identity}" \
        'HUP was deferred on the original remux inode'
    assert_file_has_line "${case_root}/output/source.ts" 'repaired source must survive' \
        'remux open failure preserves the repaired source'
}

test_mock_signal_private_record_registration() {
    local source_copy="${TEST_ROOT}/download-video-record-registration-source.sh"
    local harness_path="${TEST_ROOT}/download-video-record-registration-harness.sh"
    local record_kind=''
    local checkpoint=''
    local case_root=''
    local expected_status=0
    local record_path=''
    local record_list=''
    local record_count=0
    local batch_path=''

    write_mock_signal_functions download-video.sh >"${source_copy}"
    chmod 0600 -- "${source_copy}"
    cat >"${harness_path}" <<'EOF_RECORD_REGISTRATION_HARNESS'
#!/usr/bin/env bash
set -euo pipefail
# shellcheck disable=SC1090 # The test passes the engine function-only copy.
source "${1}"
readonly PRIVATE_ARIA2_HELPER=${5}
OUTPUT_DIR="${2}/output"
OUTPUT_LOCK_ROOT="${2}/lock"
RESULT_FILE=''
if [[ ${3} == external ]]; then
    RESULT_FILE="${2}/result/result.txt"
fi
URL='https://example.invalid/review'
mkdir -m 0700 -- "${OUTPUT_DIR}" "${OUTPUT_LOCK_ROOT}" "${2}/result"
checkpoint=${4}
readonly REGISTRATION_OWNER_BASHPID="${BASHPID}"
trap cleanup EXIT
trap 'request_shutdown HUP 129' HUP
trap 'request_shutdown TERM 143' TERM
set -T

inject_signal() {
    local matched=false
    local replacement=''

    [[ ${BASHPID} == "${REGISTRATION_OWNER_BASHPID}" ]] || return 0
    case ${checkpoint} in
        creation)
            if [[ ${BASH_COMMAND} == 'RESULT_FILE_TMP=$(mktemp'* ||
                ${BASH_COMMAND} == 'INTERNAL_PATH_FILE_TMP=$(mktemp'* ]]; then
                matched=true
            fi
            ;;
        alias)
            [[ ${BASH_COMMAND} == PATH_RECORD_TMP=* ]] && matched=true
            ;;
        open)
            [[ ${BASH_COMMAND} == 'open_private_path_record "${PATH_RECORD_TMP}"' ]] \
                && matched=true
            ;;
        open-failure)
            [[ -n ${PATH_RECORD_IDENTITY} && -z ${PATH_RECORD_FD} ]] && matched=true
            ;;
        descriptor)
            [[ ${BASH_COMMAND} == PATH_RECORD_FD_PATH=* ]] && matched=true
            ;;
        finish | repeat | replacement)
            if [[ ${BASH_COMMAND} == finish_signal_registration &&
                -n ${PATH_RECORD_IDENTITY} && -n ${PATH_RECORD_FD_PATH} ]]; then
                matched=true
            fi
            ;;
    esac
    [[ ${matched} == true ]] || return 0
    trap - DEBUG
    if [[ ${checkpoint} == open-failure ]]; then
        mv -- "${PATH_RECORD_TMP}" "${RESULT_FILE}.saved"
        mkdir -- "${PATH_RECORD_TMP}"
    elif [[ ${checkpoint} == replacement ]]; then
        replacement=$(mktemp --tmpdir="${PATH_RECORD_TMP%/*}" \
            '.foreign-record.XXXXXXXX')
        printf 'foreign replacement must survive\n' >"${replacement}"
        mv -f -- "${replacement}" "${PATH_RECORD_TMP}"
    fi
    if [[ ${checkpoint} == repeat ]]; then
        kill -HUP -- "${REGISTRATION_OWNER_BASHPID}"
    fi
    kill -TERM -- "${REGISTRATION_OWNER_BASHPID}"
    if [[ ${checkpoint} == open-failure ]]; then
        [[ -o posix && ${DEFERRED_SIGNAL_STATUS} == 143 ]] || exit 91
        printf '%s\n' "${PATH_RECORD_TMP}" >"${RESULT_FILE}.blocked"
    fi
}

trap inject_signal DEBUG
prepare_private_work_files
printf 'FAIL: test did not inject a signal\n' >&2
exit 99
EOF_RECORD_REGISTRATION_HARNESS
    chmod 0600 -- "${harness_path}"

    for record_kind in external internal; do
        for checkpoint in creation alias open descriptor finish repeat replacement; do
            case_root="${TEST_ROOT}/record-registration-${record_kind}-${checkpoint}"
            mkdir -m 0700 -- "${case_root}"
            expected_status=143
            if [[ ${checkpoint} == repeat ]]; then
                expected_status=129
            fi
            printf 'Mock scenario: record-registration-%s-%s\n' \
                "${record_kind}" "${checkpoint}"
            assert_status "${expected_status}" \
                "${record_kind} result-record ${checkpoint} registration signal" \
                bash "${harness_path}" "${source_copy}" "${case_root}" \
                "${record_kind}" "${checkpoint}" "${PROJECT_DIR}/src/private-aria2-plan.py"
            record_list="${case_root}/record-paths.bin"
            if ! find "${case_root}" -type f \
                \( -name '.yt-dlp-result.*' -o -name '.yt-dlp-path.*' \) \
                -print0 >"${record_list}"; then
                fail 'Unable to enumerate result records after initialization signal.'
            fi
            record_count=0
            while IFS= read -r -d '' record_path; do
                ((record_count += 1))
                [[ ${checkpoint} == replacement ]] \
                    || fail "Initialization signal stranded a result record: ${record_path}"
                assert_file_has_line "${record_path}" \
                    'foreign replacement must survive' \
                    'initialization cleanup preserves the replacement inode'
            done <"${record_list}"
            if [[ ${checkpoint} == replacement ]]; then
                assert_equals 1 "${record_count}" \
                    'initialization cleanup preserves exactly one replacement'
                assert_text_contains "${ASSERT_OUTPUT}" \
                    'preserving a changed temporary path record' \
                    'initialization replacement preservation diagnostic'
            else
                assert_equals 0 "${record_count}" \
                    'initialization signal removes every authenticated result record'
            fi
            if [[ ${record_kind} == internal && ${checkpoint} == replacement ]]; then
                # The internal record now lives in the private metadata tree.
                # Its replaced inode must preserve that parent while no URL
                # batch may have been created before deferred signal replay.
                batch_path=$(find "${case_root}/lock" -name '.url-batch.*' -print -quit) \
                    || fail 'Unable to inspect private state after the initialization signal.'
                [[ -z ${batch_path} ]] \
                    || fail 'Initialization signal proceeded to private URL creation.'
            else
                assert_directory_empty "${case_root}/lock" \
                    'initialization signal cleans the authenticated metadata tree'
            fi
        done
    done

    # A directory forces the open itself to fail after TERM was deferred.
    case_root="${TEST_ROOT}/record-registration-external-open-failure"
    mkdir -m 0700 -- "${case_root}"
    assert_status 143 'POSIX result open failure preserves TERM' \
        bash -o posix "${harness_path}" "${source_copy}" "${case_root}" \
        external open-failure "${PROJECT_DIR}/src/private-aria2-plan.py"
    IFS= read -r record_path <"${case_root}/result/result.txt.blocked"
    assert_text_contains "${ASSERT_OUTPUT}" "${record_path}:" 'opening the result record failed'
    assert_directory_empty "${record_path}" 'the result replacement survives'
    [[ -f ${case_root}/result/result.txt.saved && ! -e ${case_root}/result/result.txt ]] \
        || fail 'The refused result open must keep the original and publish nothing.'
    assert_directory_empty "${case_root}/lock" 'result open failure releases private metadata'
}

test_mock_signal_cli_lost_group_leader() {
    # A vanished leader revokes signaling authority, not evidence that a live
    # descendant still owns the private files and inherited destination lock.
    python3 -I - "${PROJECT_DIR}/src" "${TEST_ROOT}" "${REAL_SETSID}" "${MOCK_GROUP}" <<'PY_LOST_GROUP_LEADER'
import ctypes
import errno
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from unittest import mock

project, root = map(Path, sys.argv[1:3])
real_setsid, group = sys.argv[3:5]
requested_signal = None

def remember_signal(number, _frame):
    global requested_signal
    requested_signal = requested_signal or number

def check_interruption():
    if requested_signal:
        raise SystemExit(128 + requested_signal)

for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(number, remember_signal)

source = (project / "download-video.sh").read_text(encoding="utf-8")
entrypoint = 'main "$@"\n'
assert source.endswith(entrypoint)
library = (project / "private-process-signals.sh").read_text(encoding="utf-8")
absence_probe = library.split("<<'PY_GROUP_ABSENT'\n", 1)[1].split("\nPY_GROUP_ABSENT", 1)[0]
# Simulate a complete inventory with one observer outside the target group.
row = "102 (observer) R 1 102 102" + " 0" * 15 + " 14\n"
for outcome, expected_status, expected_scans in (
    (None, 1, 1),
    (ProcessLookupError(errno.ESRCH, "fixture missing group"), 0, 2),
    (PermissionError(errno.EPERM, "fixture permission denied"), 1, 0),
    (OSError(errno.EIO, "fixture unexpected probe failure"), 1, 0),
):
    with (mock.patch.object(sys, "argv", ["group-absence-fixture", "424242"]),
          mock.patch.object(os, "kill", side_effect=outcome) as probe,
          mock.patch.object(os, "getpid", return_value=102),
          mock.patch.object(Path, "iterdir", return_value=[Path("/proc/102")]) as inventory,
          mock.patch.object(Path, "read_text", return_value=row)):
        try:
            exec(compile(absence_probe, "group-absence-fixture", "exec"), {})
        except SystemExit as result:
            assert result.code == expected_status, (outcome, result.code)
        else:
            raise AssertionError("group absence probe did not return its status")
        probe.assert_called_once_with(-424242, 0)
        assert inventory.call_count == expected_scans, (outcome, inventory.call_count)
source_copy = root / "lost-leader-engine-functions.sh"
source_copy.write_text(source[:-len(entrypoint)] + library, encoding="utf-8")
source_copy.chmod(0o600)

# Adopt the deliberately orphaned descendant so cleanup can reap it directly.
# Pipe EOF releases every fixture child even when an assertion fails early.
libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(36, 1, 0, 0, 0) != 0:
    raise OSError(ctypes.get_errno(), "unable to enable child subreaping")

child_program = root / "lost-leader-child.py"
child_program.write_text(r'''
import os
from pathlib import Path
import sys

root = Path(sys.argv[1])
leader_release, descendant_release, lock_fd = map(int, sys.argv[2:5])
child = os.fork()
if child:
    os.close(descendant_release)
    os.read(leader_release, 1)
    os._exit(0)
os.close(leader_release)
with open(os.devnull, "wb", buffering=0) as sink:
    os.dup2(sink.fileno(), 1)
    os.dup2(sink.fileno(), 2)
os.fstat(lock_fd)
fields = Path("/proc/self/stat").read_text().rsplit(") ", 1)[1].split()
(root / "descendant").write_text(
    f"{os.getpid()} {os.getppid()} {os.getpgrp()} {os.getsid(0)} {fields[19]} {lock_fd}\n",
    encoding="ascii",
)
os.read(descendant_release, 1)
os._exit(0)
''', encoding="utf-8")
child_program.chmod(0o600)

wrapper = root / "lost-leader-wrapper.sh"
wrapper.write_text(r'''#!/usr/bin/env bash
set -euo pipefail
# shellcheck disable=SC1090
source "$1"
fixture_root=$2
leader_release=$3
descendant_release=$4
observation_release=$5
fixture_mode=$6
setsid_binary=$7
python_binary=$8
child_program=$9
REUSE_CURRENT_SESSION=false
OUTPUT_LOCK_ROOT=${fixture_root}
YTDLP_BATCH_FILE_TMP="${fixture_root}/active.url"
printf 'active private state\n' >"${YTDLP_BATCH_FILE_TMP}"
get_path_identity YTDLP_BATCH_PARENT_IDENTITY "${YTDLP_BATCH_FILE_TMP%/*}" directory
get_path_identity YTDLP_BATCH_FILE_IDENTITY "${YTDLP_BATCH_FILE_TMP}" regular-file
exec {OUTPUT_LOCK_FD}>"${fixture_root}/destination.lock"
flock --exclusive "${OUTPUT_LOCK_FD}"
trap cleanup EXIT
trap 'exit 143' TERM
"${setsid_binary}" --wait "${python_binary}" "${child_program}" \
    "${fixture_root}" "${leader_release}" "${descendant_release}" \
    "${OUTPUT_LOCK_FD}" &
DOWNLOAD_WORKER_PID=$!
process_is_direct_child_of "${DOWNLOAD_WORKER_PID}" "${BASHPID}" \
    DOWNLOAD_WORKER_START_TIME true
for _ in {1..500}; do
    if [[ -s ${fixture_root}/descendant ]] \
        && process_is_session_group_leader "${DOWNLOAD_WORKER_PID}" "${BASHPID}" \
            DOWNLOAD_WORKER_PGID_START_TIME false; then
        break
    fi
    sleep 0.01
done
[[ -n ${DOWNLOAD_WORKER_PGID_START_TIME} ]]
if [[ ${fixture_mode} == unadopted ]]; then
    DOWNLOAD_WORKER_PGID_START_TIME=''
else
    DOWNLOAD_WORKER_PGID=${DOWNLOAD_WORKER_PID}
fi
DOWNLOAD_PGID_FILE="${fixture_root}/worker.pgid"
DOWNLOAD_READY_FILE="${fixture_root}/worker.ready"
printf '%s\n' "${DOWNLOAD_WORKER_PID}" >"${DOWNLOAD_PGID_FILE}"
printf '%s\n' "${DOWNLOAD_WORKER_PID}" >"${DOWNLOAD_READY_FILE}"
printf '%s\n' "${DOWNLOAD_WORKER_PID}" >"${fixture_root}/registered"
wait "${DOWNLOAD_WORKER_PID}"
[[ ! -e /proc/${DOWNLOAD_WORKER_PID}/stat ]]

# Lost authority forbids dispatch through either Bash or the pidfd helpers.
# Preserve real read-only group probes.
reject_signal_attempt() {
    printf '%s\n' "$*" >>"${fixture_root}/signal-attempts" || exit 70
    return 1
}
kill() {
    if [[ ${1:-} == -0 ]]; then
        builtin kill "$@"
    else
        reject_signal_attempt kill "$@"
    fi
}
signal_owned_process() { reject_signal_attempt signal_owned_process "$@"; }
escalate_owned_process() { reject_signal_attempt escalate_owned_process "$@"; }
if [[ ${fixture_mode} == signal ]]; then
    signal_download_worker TERM
fi

# Only the parent can release the live descendant. In stress runs, record
# each requested pause in the caller's retry budget, including EXIT cleanup.
# Startup, real process discovery and post-release waits keep their clocks.
if [[ ${10} == stress-signals ]]; then
    sleep() {
        if [[ ${FUNCNAME[1]} == wait_for_download_exit && $# == 1 && $1 == 0.1 ]]; then
            printf '%s %s %s\n' "${BASH_SUBSHELL}" "${attempts}" "${DOWNLOAD_FORCE_STOP}" \
                >>"${fixture_root}/pauses" || exit 70
        else
            command sleep "$@"
        fi
    }
fi
wait_status=0
wait_for_download_exit 2 || wait_status=$?
printf '%s\n' "${wait_status}" >"${fixture_root}/wait-observed"
stop_status=0
stop_download_worker || stop_status=$?
printf '%s\n' "${stop_status}" >"${fixture_root}/stop-observed"
run_supervised_command bash -c 'printf started >"$1"' bash \
    "${fixture_root}/unexpected-command"
replacement_status=${DOWNLOAD_STATUS}
cleanup_status=0
(trap cleanup EXIT; exit 7) || cleanup_status=$?
if [[ ${10} == stress-signals ]]; then
    unset -f sleep
fi
printf '%s %s %s %s\n' "${wait_status}" "${stop_status}" \
    "${cleanup_status}" "${replacement_status}" >"${fixture_root}/observed"
IFS= read -r -u "${observation_release}" _ || true
wait_for_download_exit 30
printf 'quiescent\n' >"${fixture_root}/quiescent"
''', encoding="utf-8")
wrapper.chmod(0o700)

def process_fields(pid):
    return Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()

def wait_for_record(path, process, count, *, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        check_interruption()
        try:
            record = path.read_bytes()
        except FileNotFoundError:
            record = b""
        if record.endswith(b"\n"):
            fields = record[:-1].split(b" ")
            if len(fields) != count or not all(field.isdigit() and (field == b"0" or not field.startswith(b"0")) for field in fields):
                raise AssertionError(f"malformed {path.name} receipt")
            return list(map(int, fields))
        if process.poll() is not None:
            stdout, stderr = process.communicate(timeout=2)
            raise AssertionError((path.name, process.returncode, stdout, stderr))
        time.sleep(0.01)
    raise AssertionError(f"fixture did not reach {path.name}")

def reap_descendant(pid, *, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            observed, _status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return
        if observed == pid:
            return
        time.sleep(0.01)
    raise AssertionError("fixture descendant did not exit after pipe release")

for mode in ("wait", "signal", "unadopted"):
    case_root = root / f"lost-leader-{mode}"
    case_root.mkdir(mode=0o700)
    (case_root / "signal-attempts").touch(exist_ok=False)
    pipes = [os.pipe() for _ in range(3)]
    reads = [pair[0] for pair in pipes]
    writes = [pair[1] for pair in pipes]
    process = None
    descendant_pid = None
    try:
        process = subprocess.Popen(
            ["bash", str(wrapper), str(source_copy), str(case_root),
             *map(str, reads), mode, real_setsid, sys.executable, str(child_program), group],
            pass_fds=tuple(reads), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        for descriptor in reads:
            os.close(descriptor)
        reads.clear()
        leader_pid, = wait_for_record(case_root / "registered", process, 1)
        descendant = wait_for_record(case_root / "descendant", process, 6)
        descendant_pid, parent_pid, pgid, sid, start_time, inherited_lock = descendant
        leader = process_fields(leader_pid)
        assert leader[0] not in {"Z", "X"}
        assert list(map(int, leader[1:4])) == [process.pid, leader_pid, leader_pid]
        assert (parent_pid, pgid, sid) == (leader_pid, leader_pid, leader_pid)
        original_child = process_fields(descendant_pid)
        assert int(original_child[19]) == start_time and original_child[0] not in {"Z", "X"}
        assert os.stat(f"/proc/{descendant_pid}/fd/{inherited_lock}").st_ino == (case_root / "destination.lock").stat().st_ino
        os.write(writes[0], b"x")
        # Stop and EXIT cleanup each perform a full bounded shutdown sequence
        # with procfs scans. Observe their boundaries rather than imposing one
        # shared deadline on both independent sequences.
        first_wait, = wait_for_record(case_root / "wait-observed", process, 1)
        first_stop, = wait_for_record(case_root / "stop-observed", process, 1)
        observed = wait_for_record(case_root / "observed", process, 4)
        wait_status, stop_status, cleanup_status, replacement_status = observed
        assert first_wait == wait_status == 1, (mode, "expected wait refusal", first_wait, observed)
        assert first_stop == stop_status == 1, (mode, "expected stop refusal", first_stop, observed)
        assert cleanup_status == 7, "cleanup replaced the original failure status"
        if group == "stress-signals":
            # Force stays latched when EXIT repeats shutdown in a subshell.
            expected = (b"0 2 false\n" * 2 + b"0 30 false\n" * 30 + b"0 20 true\n" * 20
                        + b"1 30 true\n" * 30 + b"1 20 true\n" * 20)
            assert (case_root / "pauses").read_bytes() == expected, (mode, "unexpected shutdown retry sequence")
        else:
            assert not os.path.lexists(case_root / "pauses"), "unexpected simulated wait outside stress"
        assert replacement_status == 125 and not os.path.lexists(case_root / "unexpected-command"), "a new command discarded unresolved group state"
        assert (case_root / "active.url").read_bytes() == b"active private state\n", "cleanup removed live private state"
        for filename in ("worker.pgid", "worker.ready"):
            assert (case_root / filename).read_bytes() == f"{leader_pid}\n".encode("ascii"), "cleanup removed unresolved readiness state"
        assert (case_root / "signal-attempts").read_bytes() == b"", "lost leader attempted a signal"
        child = process_fields(descendant_pid)
        assert child[0] not in {"Z", "X"} and int(child[19]) == start_time
        assert list(map(int, child[2:4])) == [leader_pid, leader_pid]
        with (case_root / "destination.lock").open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                assert error.errno in {errno.EACCES, errno.EAGAIN}
            else:
                raise AssertionError("unconfirmed cleanup explicitly unlocked the inherited file description")
        os.write(writes[1], b"x")
        reap_descendant(descendant_pid)
        descendant_pid = None
        os.write(writes[2], b"\n")
        stdout, stderr = process.communicate(timeout=10)
        check_interruption()
        assert process.returncode == 0, (mode, process.returncode, stdout, stderr)
        assert (case_root / "signal-attempts").read_bytes() == b"", "lost leader attempted a late signal"
        assert not os.path.lexists(case_root / "unexpected-command"), "replacement ran after release"
        assert b"previous command shutdown is unconfirmed; refusing to replace its process tracking." in stderr
        assert b"shutdown could not be confirmed" in stderr and b"preserving active temporary files" in stderr
        assert b"leader identity was lost" in stderr
        assert (case_root / "quiescent").read_bytes() == b"quiescent\n"
        assert not os.path.lexists(case_root / "active.url"), "confirmed shutdown retained active private state"
        for filename in ("worker.pgid", "worker.ready"):
            assert not os.path.lexists(case_root / filename), "confirmed shutdown retained readiness state"
    finally:
        for descriptor in reads + writes:
            os.close(descriptor)
        if process is not None:
            try:
                process.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                # Popen still owns this unreaped direct child; never signal a
                # recycled numeric process group while unwinding a failed test.
                process.terminate()
                try:
                    process.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate(timeout=5)
        if descendant_pid is not None:
            reap_descendant(descendant_pid)
        # Also reap a child whose readiness record was not reached on failure.
        cleanup_deadline = time.monotonic() + 5
        while True:
            try:
                adopted, _status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if adopted == 0:
                if time.monotonic() >= cleanup_deadline:
                    raise AssertionError("fixture cleanup left an adopted live child")
                time.sleep(0.01)
    check_interruption()
    print(f"Lost CLI group leader ({mode}): refusal, state/lock preservation and eventual quiescence passed.")
PY_LOST_GROUP_LEADER
}

test_mock_signal_transport_preserves_active_input() {
    # The transport caller must not unlink authentication inputs while its
    # supervisor still reports an unresolved worker or process group.
    python3 -I -B - "${PROJECT_DIR}/src" "${TEST_ROOT}" <<'PY_ACTIVE_TRANSPORT_INPUT'
import json
from pathlib import Path
import subprocess
import sys

project, root = map(Path, sys.argv[1:3])
source = (project / "download-video.sh").read_text(encoding="utf-8")
entrypoint = 'main "$@"\n'
assert source.endswith(entrypoint)
source_copy = root / "active-transport-engine-functions.sh"
source_copy.write_text(source[:-len(entrypoint)] + (project / "private-process-signals.sh").read_text(), encoding="utf-8")
source_copy.chmod(0o600)
wrapper = r'''
set -euo pipefail
source "$1"
fixture_root=$2
fixture_mode=$3
PRIVATE_ARIA2_HELPER=$4
PRIVATE_TRANSPORT=direct
MACHINE_PROGRESS=false
YOUTUBE_HLS_FIREFOX=false
ARIA2_HTTPS_DIRECT_SAFE=false
MODE=audio
OUTPUT_DIR="${fixture_root}/output"
FINAL_OUTPUT_DIR=${OUTPUT_DIR}
FINAL_OUTPUT_IDENTITY=$(stat -c '%d:%i' -- "${FINAL_OUTPUT_DIR}")
PRIVATE_ARIA2_STAGING="${OUTPUT_DIR}/.yt-dlp-aria2-test"
PRIVATE_ARIA2_METADATA="${fixture_root}/private"
PRIVATE_ARIA2_PLAN="${PRIVATE_ARIA2_METADATA}/plan.json"
PRIVATE_ARIA2_INPUT="${PRIVATE_ARIA2_METADATA}/aria2.input"
PRIVATE_ARIA2_MANIFEST="${PRIVATE_ARIA2_METADATA}/manifest.json"
PRIVATE_ARIA2_COOKIE_JAR="${PRIVATE_ARIA2_METADATA}/cookies.txt"
YTDLP_BATCH_FILE_TMP="${PRIVATE_ARIA2_METADATA}/url.txt"
ARIA2_DIRECT_OPTIONS=()
fixture_files=(
    "${PRIVATE_ARIA2_INPUT}" "${PRIVATE_ARIA2_MANIFEST}"
    "${PRIVATE_ARIA2_COOKIE_JAR}" "${YTDLP_BATCH_FILE_TMP}"
)
if [[ ${fixture_mode} == native-* ]]; then
    PRIVATE_TRANSPORT=native
    YTDLP_BIN=unused-native-fixture
    YT_DLP_OPTIONS=()
    fixture_files=("${PRIVATE_ARIA2_COOKIE_JAR}" "${YTDLP_BATCH_FILE_TMP}")
fi
record_unconfirmed_supervision() {
    sha256sum -- "${fixture_files[@]}" >"${fixture_root}/before.sha256"
    stat -c '%d:%i:%s:%y:%z' -- "${fixture_files[@]}" >"${fixture_root}/before.stat"
    DOWNLOAD_STATUS=125
    # Numeric sentinels model retained state only; no process is launched or
    # signaled by this caller-focused fixture.
    if [[ ${fixture_mode} == pid || ${fixture_mode} == native-pid ]]; then
        DOWNLOAD_WORKER_PID=424242
    else
        DOWNLOAD_WORKER_PGID=424242
    fi
}
run_supervised_command() {
    [[ ${PRIVATE_TRANSPORT} == direct ]]
    record_unconfirmed_supervision
}
run_supervised_ytdlp() {
    [[ ${PRIVATE_TRANSPORT} == native ]] || {
        printf 'unexpected native replay\n' >&2
        return 1
    }
    record_unconfirmed_supervision
}
execute_selected_transport
[[ ${DOWNLOAD_STATUS} == 125 ]]
if [[ ${PRIVATE_TRANSPORT} == direct ]]; then
    [[ -n ${PRIVATE_ARIA2_INPUT} && -n ${PRIVATE_ARIA2_INPUT_IDENTITY} ]]
    [[ -n ${PRIVATE_ARIA2_MANIFEST} && -n ${PRIVATE_ARIA2_MANIFEST_IDENTITY} ]]
else
    [[ ! -e ${PRIVATE_ARIA2_INPUT} && ! -e ${PRIVATE_ARIA2_MANIFEST} ]]
fi
[[ -n ${YTDLP_BATCH_FILE_TMP} ]]
if [[ ${fixture_mode} == pid || ${fixture_mode} == native-pid ]]; then
    [[ ${DOWNLOAD_WORKER_PID} == 424242 && -z ${DOWNLOAD_WORKER_PGID} ]]
else
    [[ ${DOWNLOAD_WORKER_PGID} == 424242 && -z ${DOWNLOAD_WORKER_PID} ]]
fi
sha256sum -- "${fixture_files[@]}" >"${fixture_root}/after.sha256"
stat -c '%d:%i:%s:%y:%z' -- "${fixture_files[@]}" >"${fixture_root}/after.stat"
cmp -- "${fixture_root}/before.sha256" "${fixture_root}/after.sha256"
cmp -- "${fixture_root}/before.stat" "${fixture_root}/after.stat"
'''
for mode in ("pid", "pgid", "native-pid", "native-pgid"):
    case_root = root / f"active-transport-{mode}"
    case_root.mkdir(mode=0o700)
    output = case_root / "output"
    output.mkdir(mode=0o700)
    (output / ".yt-dlp-aria2-test").mkdir(mode=0o700)
    private = case_root / "private"
    private.mkdir(mode=0o700)
    plan = {"requested_downloads": [{
        "filename": str(output / "audio.m4a"),
        "url": "http://example.invalid/audio",
        "protocol": "http",
        "http_headers": {"User-Agent": "private transport fixture"},
    }]}
    for name, content in (("plan.json", json.dumps(plan)),
                          ("cookies.txt", "# Netscape HTTP Cookie File\n"),
                          ("url.txt", "http://example.invalid/watch\n")):
        path = private / name
        path.write_text(content, encoding="utf-8")
        path.chmod(0o600)
    completed = subprocess.run(
        ["bash", "-c", wrapper, "active-transport-fixture", str(source_copy),
         str(case_root), mode, str(project / "private-aria2-plan.py")],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=15,
    )
    assert completed.returncode == 0, (mode, completed.returncode, completed.stdout, completed.stderr)
    assert not (output / "audio.m4a").exists(), "unconfirmed transport published output"
    print(f"Unconfirmed transport ({mode}): private inputs and URL batch preserved unchanged.")
PY_ACTIVE_TRANSPORT_INPUT
}

test_mock_signal_cli_leader_exit_descendant() {
    local cli_engine_pid cli_engine_status descendant_pid descendant_signal_log
    local descendant_started_marker descendant_start_time descendant_term_marker
    local descendant_termination_marker elapsed_milliseconds
    local signal_finished_at signal_started_at

    # Regression guard: keep the authenticated session leader alive after the
    # primary command exits while a same-session descendant remains. The
    # retained leader prevents PGID reuse and authorizes a later wrapper signal.
    descendant_started_marker="${TEST_ROOT}/leader-exit-descendant-started"
    descendant_termination_marker="${TEST_ROOT}/leader-exit-descendant-terminated"
    descendant_signal_log="${TEST_ROOT}/leader-exit-descendant.log"
    rm -f -- \
        "${descendant_started_marker}" \
        "${descendant_termination_marker}" \
        "${descendant_signal_log}"
    prepare_argument_log 'cli-leader-exit-descendant'
    env MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_EXIT_WITH_LIVE_DESCENDANT=1 \
        MOCK_DESCENDANT_STARTED_MARKER="${descendant_started_marker}" \
        MOCK_DESCENDANT_TERMINATION_MARKER="${descendant_termination_marker}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=leader-exit-descendant' \
        >"${descendant_signal_log}" 2>&1 &
    cli_engine_pid=$!
    wait_for_file "${descendant_started_marker}" 10 \
        'leader-exit descendant startup'
    IFS= read -r descendant_pid <"${descendant_started_marker}" \
        || fail 'Cannot read a complete leader-exit descendant PID record.'
    [[ ${descendant_pid} =~ ^[1-9][0-9]*$ ]] \
        || fail "Invalid leader-exit descendant PID: ${descendant_pid}"
    sleep 0.2
    kill -0 -- "${descendant_pid}" 2>/dev/null \
        || fail 'The leader-exit test descendant did not remain alive.'
    kill -0 -- "${cli_engine_pid}" 2>/dev/null \
        || fail 'The CLI released its worker group before quiescence.'
    kill -TERM -- "${cli_engine_pid}"
    cli_engine_status=0
    wait "${cli_engine_pid}" || cli_engine_status=$?
    assert_equals 143 "${cli_engine_status}" \
        'CLI leader-exit descendant TERM status'
    wait_for_file "${descendant_termination_marker}" 10 \
        'leader-exit descendant receives TERM'
    assert_no_test_processes \
        'leader-exit descendant signal left worker processes'

    # A signal-resistant descendant requires the repeated request to KILL the
    # still-authenticated group immediately; the first TERM must not destroy
    # the sentinel and leave the numeric PGID unauthenticated.
    descendant_term_marker="${TEST_ROOT}/leader-exit-resistant-descendant-term"
    rm -f -- \
        "${descendant_started_marker}" \
        "${descendant_term_marker}" \
        "${descendant_termination_marker}" \
        "${descendant_signal_log}"
    prepare_argument_log 'cli-leader-exit-resistant-descendant'
    env MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_EXIT_WITH_LIVE_DESCENDANT=1 \
        MOCK_DESCENDANT_IGNORE_TERM=1 \
        MOCK_DESCENDANT_STARTED_MARKER="${descendant_started_marker}" \
        MOCK_DESCENDANT_TERM_MARKER="${descendant_term_marker}" \
        MOCK_DESCENDANT_TERMINATION_MARKER="${descendant_termination_marker}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=leader-exit-resistant-descendant' \
        >"${descendant_signal_log}" 2>&1 &
    cli_engine_pid=$!
    wait_for_file "${descendant_started_marker}" 10 \
        'leader-exit resistant descendant startup'
    IFS= read -r descendant_pid <"${descendant_started_marker}" \
        || fail 'Cannot read a complete resistant descendant PID record.'
    [[ ${descendant_pid} =~ ^[1-9][0-9]*$ ]] \
        || fail "Invalid resistant descendant PID: ${descendant_pid}"
    # shellcheck disable=SC2310 # Failure is converted to a fixture diagnostic.
    read_mock_process_start_time descendant_start_time "${descendant_pid}" \
        || fail 'Unable to capture the resistant descendant identity.'
    kill -TERM -- "${cli_engine_pid}"
    wait_for_file "${descendant_term_marker}" 10 \
        'leader-exit resistant descendant receives first TERM'
    signal_started_at=$(test_runner_now_ms)
    kill -TERM -- "${cli_engine_pid}"
    cli_engine_status=0
    wait "${cli_engine_pid}" || cli_engine_status=$?
    assert_equals 143 "${cli_engine_status}" \
        'CLI resistant descendant repeated-TERM status'
    wait_for_mock_process_to_stop \
        "${descendant_pid}" "${descendant_start_time}" 5 \
        'Repeated TERM left the signal-resistant descendant alive'
    signal_finished_at=$(test_runner_now_ms)
    elapsed_milliseconds=$((signal_finished_at - signal_started_at))
    ((elapsed_milliseconds < 5000)) \
        || fail "Repeated TERM escalation took ${elapsed_milliseconds}ms."
    assert_no_test_processes \
        'resistant descendant escalation left worker processes'
}

test_mock_signal_cli_worker_registration() {
    local cli_source_copy cli_status elapsed_milliseconds launched_worker_pid
    local index signal_finished_at signal_log signal_name signal_started_at
    local signal_status worker_identity
    local worker_deferred_status_marker worker_launch_state_marker
    local worker_registration_marker
    local -a signal_names=(HUP INT TERM)
    local -a signal_statuses=(129 130 143)

    # Exercise the production critical-section helpers in the vulnerable
    # source order: launch, receive a signal, publish $!, then finish registration.
    cli_source_copy="${TEST_ROOT}/download-video-source-only.sh"
    write_mock_signal_functions download-video.sh >"${cli_source_copy}"
    chmod 0600 -- "${cli_source_copy}"
    printf '%s\n' 'Mock scenario: cli-signal-worker-registration'

    for index in "${!signal_names[@]}"; do
        signal_name=${signal_names[index]}
        signal_status=${signal_statuses[index]}
        signal_log="${TEST_ROOT}/cli-worker-registration-${signal_name}.log"
        worker_launch_state_marker="${TEST_ROOT}/cli-worker-launch-state-${signal_name}"
        worker_deferred_status_marker="${TEST_ROOT}/cli-worker-deferred-status-${signal_name}"
        worker_identity="${TEST_ROOT}/cli-worker-pre-registration-child-${signal_name}"
        worker_registration_marker="${TEST_ROOT}/cli-worker-pre-registration-${signal_name}.pid"

        signal_started_at=$(test_runner_now_ms)
        cli_status=0
        timeout --signal=TERM --kill-after=2s 8s \
            env MOCK_CLI_SOURCE_COPY="${cli_source_copy}" \
            MOCK_WORKER_DEFERRED_STATUS_MARKER="${worker_deferred_status_marker}" \
            MOCK_WORKER_IDENTITY="${worker_identity}" \
            MOCK_WORKER_LAUNCH_STATE_MARKER="${worker_launch_state_marker}" \
            MOCK_WORKER_PRE_REGISTRATION_MARKER="${worker_registration_marker}" \
            MOCK_WORKER_SIGNAL_NAME="${signal_name}" \
            MOCK_WORKER_SIGNAL_STATUS="${signal_status}" \
            "${CLI_SIGNAL_REGISTRATION_UNDER_TEST}" >"${signal_log}" 2>&1 \
            || cli_status=$?
        signal_finished_at=$(test_runner_now_ms)
        elapsed_milliseconds=$((signal_finished_at - signal_started_at))
        assert_equals "${signal_status}" "${cli_status}" \
            "CLI worker pre-registration ${signal_name} is deferred and reaped"
        ((elapsed_milliseconds < 5000)) \
            || fail "CLI pre-registration ${signal_name} handling took ${elapsed_milliseconds}ms."
        assert_file_has_line "${worker_launch_state_marker}" true \
            "CLI ${signal_name} worker launch occurs inside signal-registration critical section"
        assert_file_has_line "${worker_deferred_status_marker}" \
            "${signal_status}" \
            "CLI worker pre-registration handler defers ${signal_name}"
        IFS= read -r launched_worker_pid <"${worker_registration_marker}"
        [[ ${launched_worker_pid} =~ ^[1-9][0-9]*$ ]] \
            || fail "Invalid CLI pre-registration worker PID: ${launched_worker_pid}"
        assert_no_test_processes \
            "CLI worker pre-registration ${signal_name} left descendants"
    done
}

test_mock_signal_cli_runtime_preparation() {
    local cli_engine_pid cli_engine_status elapsed_milliseconds index
    local runtime_signal_log runtime_started_marker runtime_termination_marker
    local signal_finished_at signal_name signal_started_at signal_status
    local -a signal_names=(HUP INT TERM)
    local -a signal_statuses=(129 130 143)

    # Managed runtime preparation is part of launch and must obey the same
    # signal-forwarding and bounded-reaping contract as the media worker.
    for index in "${!signal_names[@]}"; do
        signal_name=${signal_names[index]}
        signal_status=${signal_statuses[index]}
        runtime_started_marker="${TEST_ROOT}/runtime-prepare-${signal_name}-started"
        runtime_termination_marker="${TEST_ROOT}/runtime-prepare-${signal_name}-terminated"
        runtime_signal_log="${TEST_ROOT}/runtime-prepare-${signal_name}.log"
        : >"${MOCK_RUNTIME_MANAGER_LOG}"
        env \
            --default-signal=HUP \
            --default-signal=INT \
            --default-signal=TERM \
            -u YTDLP_ARIA2_SKIP_RUNTIME_UPDATE \
            MOCK_RUNTIME_MANAGER_BLOCK=1 \
            MOCK_RUNTIME_STARTED_MARKER="${runtime_started_marker}" \
            MOCK_RUNTIME_TERMINATION_MARKER="${runtime_termination_marker}" \
            "${MANAGED_ENGINE_UNDER_TEST}" \
            --output-dir "${OUTPUT_DIR}" \
            -- "https://example.com/watch?v=runtime-prepare-${signal_name}" \
            >"${runtime_signal_log}" 2>&1 &
        cli_engine_pid=$!
        wait_for_file "${runtime_started_marker}" 10 \
            "runtime preparation ${signal_name} startup"
        signal_started_at=$(test_runner_now_ms)
        kill "-${signal_name}" -- "${cli_engine_pid}"
        cli_engine_status=0
        wait "${cli_engine_pid}" || cli_engine_status=$?
        signal_finished_at=$(test_runner_now_ms)
        elapsed_milliseconds=$((signal_finished_at - signal_started_at))
        assert_equals "${signal_status}" "${cli_engine_status}" \
            "CLI runtime preparation ${signal_name} exit status"
        ((elapsed_milliseconds < 5000)) \
            || fail "CLI runtime preparation ${signal_name} took ${elapsed_milliseconds}ms."
        wait_for_file "${runtime_termination_marker}" 10 \
            "runtime manager receives ${signal_name}"
        assert_file_has_line "${runtime_termination_marker}" \
            "${signal_name}" \
            "runtime manager records ${signal_name}"
        assert_no_test_processes \
            "CLI runtime preparation ${signal_name} left descendants"
    done
}

# Convert the bounded ASCII seconds used by procfs and the fixtures without rounding.
mock_pre_env_nanoseconds() {
    local text=$1 fraction
    [[ ${text} =~ ^([0-9]{1,12})([.]([0-9]{1,9}))?$ ]] || return 65
    fraction=${BASH_REMATCH[3]}000000000
    printf -v "$2" '%s%s' "${BASH_REMATCH[1]}" "${fraction:0:9}"
}

# Only the custodian retains the child's proc directory across exec and Bash wait.
prepare_mock_pre_env_launch() {
    local started=$1 budget=$2 start_ns budget_ns announced=''
    mock_pre_env_nanoseconds "${started}" start_ns && mock_pre_env_nanoseconds "${budget}" budget_ns || return 65
    coproc PRE_ENV_KEEPER {
        exec python3 -I -B /dev/fd/3 "${start_ns}" "${budget_ns}" 3<<'PY_PRE_ENV_CUSTODY'
import array
import hmac
import os
import select
import socket
import sys
import time

deadline_ns = sum(map(int, sys.argv[1:]))
def remaining():
    ns = deadline_ns - time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    if ns <= 0:
        raise TimeoutError
    return ns / 1_000_000_000

def await_request(endpoint):
    readable, _, _ = select.select([0, endpoint], [], [], remaining())
    if 0 in readable or endpoint not in readable:
        raise RuntimeError("launch abandoned")

def keep():
    key = os.urandom(32)
    anchor = None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
            listener.bind(b"\0mock-pre-env-" + os.urandom(20).hex().encode())
            listener.listen(1)
            print(os.getpid(), listener.getsockname()[1:].decode(), key.hex(), flush=True)
            await_request(listener)
            peer, _ = listener.accept()
            with peer:
                await_request(peer)
                nonce = peer.recv(33)
                if len(nonce) != 32:
                    raise ValueError("invalid birth challenge")
                peer.sendall(hmac.digest(key, b"server" + nonce, "sha256"))
                await_request(peer)
                fds = array.array("i")
                data, control, flags, _ = peer.recvmsg(64, socket.CMSG_SPACE(fds.itemsize),
                                                      socket.MSG_CMSG_CLOEXEC)
                for level, kind, payload in control:
                    if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                        fds.frombytes(payload)
                if len(fds) != 1 or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                    for fd in fds:
                        os.close(fd)
                    raise ValueError("invalid launch transfer")
                anchor = fds[0]
                if not hmac.compare_digest(data, hmac.digest(key, b"birth" + nonce, "sha256")):
                    raise ValueError("wrong launch ticket")
                print("anchored", flush=True)
                pending = None
                launching = True
                while True:
                    readable, _, _ = select.select([0, listener], [], [], remaining() if launching else None)
                    if not readable:
                        raise TimeoutError
                    if 0 in readable:
                        message = os.read(0, 1)
                        if not message:
                            return
                        if message == b"R":
                            pending = os.urandom(32)
                            print(pending.hex(), flush=True)
                            continue
                        if not launching or message != b"G":
                            raise ValueError("invalid launch acknowledgement")
                        remaining()
                        peer.sendall(b"G")
                        launching = False
                    if listener in readable:
                        requester, _ = listener.accept()
                        with requester:
                            # A stalled or closed client must not hold the parent's cleanup open.
                            readable, _, _ = select.select([0, requester], [], [], remaining() if launching else 1)
                            if requester not in readable:
                                continue
                            if pending is None:
                                continue
                            requester.settimeout(1)
                            try:
                                nonce = requester.recv(33)
                                if len(nonce) != 32:
                                    continue
                                requester.sendall(hmac.digest(pending, b"server" + nonce, "sha256"))
                                answer = requester.recv(33)
                                if not hmac.compare_digest(answer, hmac.digest(pending, b"observer" + nonce, "sha256")):
                                    continue
                                pending = None
                                requester.sendmsg([b"A"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                                            array.array("i", [anchor]))])
                            except (ConnectionError, TimeoutError):
                                continue
    finally:
        if anchor is not None:
            os.close(anchor)

try:
    keep()
except (OSError, RuntimeError, ValueError) as error:
    print("PRE_ENV_CUSTODY", type(error).__name__, getattr(error, "errno", None), file=sys.stderr)
    sys.exit(65)
PY_PRE_ENV_CUSTODY
    }
    # shellcheck disable=SC2154 # Bash sets the PID of this named coprocess.
    pre_env_keeper=${PRE_ENV_KEEPER_PID}
    pre_env_launch_budget=${budget}
    pre_env_writer=${PRE_ENV_KEEPER[1]}
    pre_env_reader=${PRE_ENV_KEEPER[0]}
    if IFS=' ' read -r -t "${budget}" -u "${pre_env_reader}" announced pre_env_address pre_env_ticket \
        && [[ ${announced} == "${pre_env_keeper}" && ${#pre_env_ticket} == 64 ]]; then
        return 0
    fi
    close_mock_pre_env_custody || (printf '%s\n' 'PRE_ENV_SECONDARY launch_custody_close') >&2 || :
    return 65
}

# This asynchronous Bash is the child whose status its parent will wait.
# Open self before any fork. Only the transfer helper receives this copy.
run_mock_pre_env_program() {
    local birth_fd status=0
    exec {birth_fd}</proc/self || return 65
    python3 -I -B /dev/fd/3 "${pre_env_keeper}" "${pre_env_address}" "${birth_fd}" \
        4<<<"${pre_env_ticket}" 3<<'PY_PRE_ENV_BIRTH' || status=$?
import array
import hmac
import os
import socket
import struct
import sys

keeper, address, handle = sys.argv[1:]
try:
    key = bytes.fromhex(os.read(4, 66).decode().strip())
    os.close(4)
    fd = int(handle)
    os.set_inheritable(fd, False)
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
        peer.connect(b"\0" + address.encode())
        pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if pid != int(keeper) or uid != os.getuid():
            raise ValueError("different custodian")
        nonce = os.urandom(32)
        peer.sendall(nonce)
        if not hmac.compare_digest(peer.recv(33), hmac.digest(key, b"server" + nonce, "sha256")):
            raise ValueError("different launch")
        peer.sendmsg([hmac.digest(key, b"birth" + nonce, "sha256")],
                     [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))])
        if peer.recv(1) != b"G":
            raise ValueError("launch refused")
except (OSError, ValueError) as error:
    print("PRE_ENV_BIRTH", type(error).__name__, getattr(error, "errno", None), file=sys.stderr)
    sys.exit(65)
PY_PRE_ENV_BIRTH
    exec {birth_fd}<&- || return 65
    ((status == 0)) || return 65
    unset pre_env_ticket
    exec "$@"
}

close_mock_pre_env_custody() {
    local failed=0
    if [[ -n ${pre_env_writer:-} ]]; then
        exec {pre_env_writer}>&- || failed=65
        pre_env_writer=''
    fi
    if [[ -n ${pre_env_keeper:-} ]]; then
        builtin wait "${pre_env_keeper}" || failed=65
        pre_env_keeper=''
    fi
    return "${failed}"
}

# Redirect R and G in the shell that owns the coprocess FD. Only the writer
# subshell may receive SIGPIPE when the keeper closes its input.
capture_mock_pre_env_child() {
    local target=$2 launching_parent=${BASHPID} held=''
    if IFS= read -r -t "${pre_env_launch_budget}" -u "${pre_env_reader}" held && [[ ${held} == anchored ]]; then
        pre_env_ticket=''
        pre_env_proc_fd="${pre_env_keeper}:${pre_env_address}"
        if read_mock_pre_env_result pre_env_identity --capture "${target}" 0 "${launching_parent}" 0 0 launch /dev/null \
            && printf -v "$1" '%s' "${pre_env_identity%%:*}" \
            && { (printf G); } >&"${pre_env_writer}"; then
            return 0
        fi
    fi
    close_mock_pre_env_custody || (printf '%s\n' 'PRE_ENV_SECONDARY launch_custody_close') >&2 || :
    return 65
}

# Only the observer and final timer produce these ASCII records. Make NUL
# visible before Bash drops it and protect the final LF with a sentinel.
mock_pre_env_receipt() {
    local -a codes
    if "$@" | LC_ALL=C tr '\000' '?'; then
        printf .
    else
        codes=("${PIPESTATUS[@]}")
        ((codes[0] == 0)) || return "${codes[0]}"
        return 65
    fi
}

# Observe this shell's child without stealing its wait status. Expiration is a
# test failure even if authenticated diagnostic cleanup subsequently succeeds.
# Only the owning Bash can mint an observation ticket through its coprocess
# pipes. The single-use ticket is scoped to this synchronous observer call.
read_mock_pre_env_result() {
    local destination=$1 answer='' status=0
    local +x pre_env_query=''
    shift
    { (printf R); } >&"${pre_env_writer}" && IFS= read -r -t 1 -u "${pre_env_reader}" pre_env_query || return 65
    [[ ${pre_env_query} =~ ^[0-9a-f]{64}$ ]] || return 65
    # Keep the final LF through command substitution. Empty success is
    # reserved for operations with no result, never for a launch receipt.
    answer=$(mock_pre_env_receipt run_mock_pre_env_observer "$@") || status=$?
    if ((status == 0)); then
        local positive='[123456789][0123456789]{0,19}'
        case $1 in
            --reap | --harvest | --signal-*)
                [[ ${answer} == . ]] || status=65
                answer=''
                ;;
            --capture)
                [[ ${answer} == *$'\n.' ]] || status=65
                answer=${answer%$'\n.'}
                [[ ${answer} =~ ^${positive}:"$2":"$4":(0|${positive}):${positive}$ ]] || status=65
                ;;
            *)
                [[ ${answer} == *$'\n.' ]] || status=65
                answer=${answer%$'\n.'}
                [[ ${answer} =~ ^(0|[123456789][0123456789]{0,17})$ ]] || status=65
                ;;
        esac
    fi
    ((status == 0)) || answer=''
    if [[ -n ${destination} ]]; then
        printf -v "${destination}" '%s' "${answer}" || { ((status != 0)) || status=65; }
    elif [[ -n ${answer} ]]; then
        (printf '%s\n' "${answer}") || status=65
    fi
    return "${status}"
}

wait_for_mock_pre_env_exit() {
    read_mock_pre_env_result '' "$@"
}

run_mock_pre_env_observer() {
    [[ ${pre_env_proc_fd:-} == "${pre_env_keeper}:${pre_env_address}" ]] || return 65
    local observation=exit
    case ${1:-} in
        --capture | --marker | --reap | --harvest | --signal-HUP | --signal-INT | --signal-TERM)
            observation=${1#--}
            shift
            ;;
        *) : ;;
    esac
    local start_ns budget_ns
    mock_pre_env_nanoseconds "$4" start_ns && mock_pre_env_nanoseconds "$5" budget_ns || return 65
    python3 -I -S -B - "${observation}" "${pre_env_proc_fd:--1}" "${pre_env_identity:-}" "$1" "$2" "$3" "${start_ns}" "${budget_ns}" "${@:6}" 4<<<"${pre_env_query}" <<'PY_PRE_ENV_WAIT'
import array
import errno
import hmac
import itertools
import socket
import struct
import json
import os
from pathlib import Path
import re
import select
import signal
import sys
import time

observation, anchor_text, receipt = sys.argv[1:4]
pid, expected_start, parent = map(int, sys.argv[4:7])
started_ns, budget_ns = map(int, sys.argv[7:9])
label, log_name = sys.argv[9:11]
marker_names = sys.argv[11:]
clock_ns = lambda: time.clock_gettime_ns(time.CLOCK_BOOTTIME)
deadline_ns = started_ns + budget_ns
states = (b"R", b"S", b"D", b"T", b"t", b"X", b"Z", b"P", b"I")
# Signed seq_put_decimal_ll fields in Linux do_task_stat().
signed_fields = {4, 5, 6, 7, 8, 16, 17, 18, 19, 20, 38, 39, 44, 52}


class EvidenceError(Exception):
    def __init__(self, operation, issue, error=None):
        self.details = dict(operation=operation, record_issue=issue,
                            error=type(error).__name__ if error else "ValueError",
                            errno=error.errno if error else None)
        super().__init__(operation)


def checked(operation, function, *args):
    try:
        return function(*args)
    except OSError as error:
        raise EvidenceError(operation, "io", error) from None
    except (ValueError, RuntimeError, OverflowError):
        raise EvidenceError(operation, "unexpected-error") from None


def bounded_read(path, kind):
    stream = checked(kind + "_open", path.open, "rb")
    try:
        record = checked(kind + "_read", stream.read, 4097)
    except BaseException as first:
        try:
            checked(kind + "_close", stream.close)
        except EvidenceError as later:
            if isinstance(first, EvidenceError):
                first.details["secondary"] = later.details
        raise
    checked(kind + "_close", stream.close)
    return record


def parse_stat(data, target):
    # Linux emits fields 1..52 and a final LF. Only comm can contain arbitrary
    # non-NUL bytes, including LF or an apparent ") state ppid" separator.
    header = f"{target} (".encode("ascii")
    def reject(issue, rule=None, field=None):
        failure = EvidenceError("stat_parse", issue)
        # A rule and field position explain the refusal without disclosing comm or field bytes.
        if rule is not None:
            failure.details["stat_rule"] = rule
        if field is not None:
            failure.details["stat_field"] = field
        raise failure
    if not data:
        reject("empty")
    if len(data) > 4096:
        reject("malformed", "record-size")
    if b"\0" in data:
        reject("malformed", "embedded-nul")
    if not data.startswith(header):
        reject("malformed", "pid-prefix", 1)
    complete = data.endswith(b"\n")
    payload = data[len(header):-1] if complete else data[len(header):]
    comm, sep, suffix = payload.rpartition(b") ")
    if not sep:
        if not complete and len(payload) <= 64:
            reject("ambiguous")
        reject("malformed", "command-delimiter", 2)
    fields = suffix.split(b" ")
    if len(comm) > 64:
        reject("malformed", "command-length", 2)
    if len(fields) > 50:
        reject("malformed", "field-count")
    if fields[0] not in states:
        reject("malformed", "task-state", 3)
    if complete and len(fields) != 50:
        reject("malformed", "field-count")
    # do_task_stat can lose sighand after sampling the state. It then emits
    # these four defaults together, while start_boottime remains independent.
    no_sighand = complete and fields[1:4] == [b"0", b"-1", b"-1"] and fields[17] == b"0"
    for number, field in enumerate(fields[1:], 4):
        tail = not complete and number == len(fields) + 2
        if number in (4, 5, 6, 20) and field.startswith(b"-") and not (no_sighand and number in (5, 6)):
            reject("malformed", "negative-field", number)
        if number in (21, 36, 37) and field not in ((b"", b"0") if tail else (b"0",)):
            reject("malformed", "obsolete-field", number)
        digits = field[1:] if number in signed_fields and field.startswith(b"-") else field
        if tail and not digits and field in (b"", b"-") and (not field or number in signed_fields):
            continue
        if (not digits.isdigit() or len(digits) > 20
                or (len(digits) > 1 and digits.startswith(b"0")) or field == b"-0"):
            reject("malformed", "number-format", number)
        width = 32 if number in (4, 5, 6, 7, 8, 9, 38, 39, 40, 41, 52) else 64
        limit = 1 << (width - (number in signed_fields))
        if not -limit <= int(field) < limit:
            reject("malformed", "number-range", number)
        if not complete and target == pid and number in (4, 22):
            expected = str(parent if number == 4 else expected_start).encode("ascii")
            if (tail and not expected.startswith(field)) or (not tail and field != expected):
                reject("contradictory-prefix")
    if not complete:
        if len(fields) == 50:
            reject("unterminated")
        # A short record never identifies a task. Delimited fields can veto
        # recovery; eligibility derives exclusively from the prior launch pin.
        reject("partial" if len(fields) >= 3 else "ambiguous")
    start, ppid, pgid, sid = (int(fields[index]) for index in (19, 1, 2, 3))
    if no_sighand and start > 0:
        # This record identifies neither a parent nor a process group.
        return dict(start=start, record_issue="sighand-unavailable", error="UnavailableIdentity")
    if start <= 0 or min(ppid, pgid, sid) < 0:
        reject("malformed", "identity-range")
    return dict(state=fields[0].decode("ascii"), ppid=ppid, pgid=pgid, sid=sid, start=start)


def missing(row):
    return (row.get("operation") in ("stat_open", "stat_read") and
            row.get("errno") in (errno.ENOENT, errno.ESRCH) and "secondary" not in row)


def process_info(target, keep_missing=False, path=None):
    if path is None:
        path = Path(f"/proc/{target}/stat")
    info = dict(pid=target, proc_owner="unavailable", state="unavailable",
                ppid="unavailable", pgid="unavailable", sid="unavailable", start="unavailable")
    try:
        info["proc_owner"] = path.stat().st_uid
    except OSError as error:
        info["owner_error"] = type(error).__name__
    try:
        info.update(parse_stat(bounded_read(path, "stat"), target))
    except EvidenceError as error:
        info.update(error.details)
        if not keep_missing and missing(info):
            return None
    return info


def matches(info):
    return (info is not None and "error" not in info and info["pid"] == pid
            and info["start"] == expected_start and info["ppid"] == parent)


def ready(fd):
    poller = select.poll()
    checked("pidfd_register", poller.register, fd, select.POLLIN)
    events = checked("pidfd_poll", poller.poll, 0)
    if not events:
        return False
    if events not in ([(fd, select.POLLIN)], [(fd, select.POLLIN | select.POLLHUP)]):
        raise EvidenceError("pidfd_poll", "unexpected-events")
    return True


def pidfd_subject(fd):
    info = bounded_read(Path(f"/proc/self/fdinfo/{fd}"), "fdinfo")
    if len(info) > 4096 or not info.endswith(b"\n"):
        raise EvidenceError("fdinfo_identity", "malformed-fdinfo")
    values = [line[4:].strip() for line in info.splitlines() if line.startswith(b"Pid:")]
    if len(values) != 1 or not (values[0].isdigit() or values[0] == b"-1"):
        raise EvidenceError("fdinfo_identity", "malformed-fdinfo")
    return values[0]


class Group:
    def __init__(self):
        self.fd = None
        self.bound = False
        self.anchor = None
        self.owned_anchor = False

    def attach(self):
        if ":" in anchor_text:
            keeper, address = anchor_text.split(":")
            def receive():
                with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
                    peer.settimeout(1)
                    peer.connect(b"\0" + address.encode("ascii"))
                    ident = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                    server, uid, _ = struct.unpack("3i", ident)
                    if server != int(keeper) or uid != os.getuid():
                        raise EvidenceError("custody_identity", "identity-rejected")
                    ticket = bytes.fromhex(os.read(4, 66).decode("ascii").strip())
                    os.close(4)
                    if len(ticket) != 32:
                        raise EvidenceError("custody_ticket", "identity-rejected")
                    nonce = os.urandom(32)
                    peer.sendall(nonce)
                    if not hmac.compare_digest(peer.recv(33), hmac.digest(ticket, b"server" + nonce, "sha256")):
                        raise EvidenceError("custody_identity", "identity-rejected")
                    peer.sendall(hmac.digest(ticket, b"observer" + nonce, "sha256"))
                    fds = array.array("i")
                    tag, rights, flags, _ = peer.recvmsg(1, socket.CMSG_SPACE(fds.itemsize),
                                                          socket.MSG_CMSG_CLOEXEC)
                    for level, kind, data in rights:
                        if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                            fds.frombytes(data)
                    if tag != b"A" or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(fds) != 1:
                        for fd in fds:
                            os.close(fd)
                        raise EvidenceError("custody_transfer", "identity-rejected")
                    self.anchor = fds[0]
                    self.owned_anchor = True
            checked("custody_transfer", receive)
        else:
            # In-process callers can supply their own already-open proc directory.
            self.anchor = int(anchor_text)
        self.entry = checked("launch_fstat", os.fstat, self.anchor)

    def key(self, start):
        return f"{start}:{pid}:{parent}:{self.entry.st_dev}:{self.entry.st_ino}"

    def visible(self):
        try:
            entry = checked("proc_directory", Path(f"/proc/{pid}").stat)
        except EvidenceError as error:
            if error.details["errno"] == errno.ENOENT:
                if current is not None:
                    current["directory_observation"] = error.details
                return False
            raise
        if not os.path.samestat(entry, self.entry):
            raise EvidenceError("proc_directory", "different-launch-inode")
        return True

    def anchor_exists(self):
        try:
            checked("launch_signal_zero", signal.pidfd_send_signal, self.anchor, 0)
        except EvidenceError as error:
            if error.details["errno"] == errno.ESRCH:
                return False
            raise
        return True

    def retired(self):
        # Signal zero addresses the launch handle even after numeric PID reuse.
        # A hidden directory alone says nothing about the original group.
        if self.visible():
            raise EvidenceError("proc_directory", "process-directory-present")
        if self.anchor_exists():
            raise EvidenceError("launch_signal_zero", "still-exists")
        if self.bound and not ready(self.fd):
            raise EvidenceError("pidfd_poll", "inconsistent-exit-proofs")
        return True

    def bind(self):
        if self.fd is not None:
            return self.bound
        if not self.visible():
            return False
        self.bound = False
        try:
            self.fd = checked("pidfd_open", os.pidfd_open, pid, 0)
        except EvidenceError as error:
            if error.details["errno"] == errno.ESRCH and not self.visible():
                return False
            raise
        subject = pidfd_subject(self.fd)
        if subject == b"-1" and not self.visible():
            return False
        if subject != str(pid).encode("ascii"):
            raise EvidenceError("fdinfo_identity", "unbound-pidfd")
        if not self.visible():
            return False
        # A still-existing launch task excludes reuse at the fdinfo sample above.
        if not self.anchor_exists():
            if self.visible():
                raise EvidenceError("launch_identity", "launch-handle-retired")
            return False
        self.bound = True
        return True

    def close(self):
        failure = None
        targets = [(self.fd, "pidfd_close")]
        if self.owned_anchor:
            targets.append((self.anchor, "custody_close"))
        self.fd, self.owned_anchor = None, False
        for fd, operation in targets:
            if fd is None:
                continue
            try:
                checked(operation, os.close, fd)
            except EvidenceError as error:
                if failure is None:
                    failure = error
                else:
                    failure.details["secondary_close"] = error.details
        if failure is not None:
            raise failure


def excerpt(path, limit, tail=False):
    try:
        with Path(path).open("rb") as source:
            if tail:
                source.seek(0, 2)
                source.seek(max(0, source.tell() - limit))
            return source.read(limit).decode("utf-8", "backslashreplace")
    except (OSError, ValueError) as error:
        return f"unavailable ({type(error).__name__})"


def diagnostic(message):
    stream = sys.stderr
    if stream is None:
        return
    try:
        if stream is not sys.__stderr__:
            print(message, file=stream, flush=True)
            return
        # A failed buffered flush at shutdown can replace the observation status with 120.
        data = memoryview((message + "\n").encode("ascii"))
        fd = stream.fileno()
        ready = select.poll()
        ready.register(fd, select.POLLOUT)
        # A diagnostic must not wait for an already full pipe to drain.
        while data and (fd, select.POLLOUT) in ready.poll(0):
            written = os.write(fd, data[:select.PIPE_BUF])
            if written <= 0:
                break
            data = data[written:]
    except (OSError, ValueError):
        pass


def report(reason, infos, limits=(), *, check=None, checked_ns=None):
    details = []
    capture_deadline_ns = clock_ns() + 1_000_000_000
    limits = list(limits)
    for info in infos[:32]:
        if clock_ns() >= capture_deadline_ns:
            limits.append("diagnostic-capture-budget-exhausted")
            break
        item = dict(info)
        for name in ("status", "wchan"):
            text = excerpt(f"/proc/{info['pid']}/{name}", 8192)
            item[name] = (text if text.startswith("unavailable (") else
                          [line for line in text.splitlines()
                           if line.startswith(("Uid:", "SigBlk:", "SigIgn:", "SigCgt:",
                                               "SigPnd:", "ShdPnd:"))]
                          if name == "status" else text[:128])
        details.append(item)
    markers = {}
    registration_root = Path(log_name).parent / "runtime" / f"yt-dlp-aria2-downloader-{os.getuid()}"
    try:
        registration_names = list(itertools.islice(registration_root.glob(".worker-*"), 8))
    except OSError as error:
        registration_names = []
        limits.append(f"registration-list-unavailable:{type(error).__name__}")
    for name in [*marker_names[:8], *registration_names]:
        if clock_ns() >= capture_deadline_ns:
            limits.append("diagnostic-marker-budget-exhausted")
            break
        path = Path(name)
        try:
            with path.open("rb") as source:
                raw = source.read(128)
            markers[path.name] = dict(content=raw.decode("ascii", "backslashreplace"))
            try:
                markers[path.name]["size"] = path.stat().st_size
            except OSError as error:
                markers[path.name]["size"] = f"unavailable ({type(error).__name__})"
        except FileNotFoundError:
            markers[path.name] = "absent"
        except OSError as error:
            markers[path.name] = f"unavailable ({type(error).__name__})"
    # Capture failures remain secondary data; they must not replace the first
    # failure or discard the other available log/trace and identity evidence.
    log = excerpt(log_name, 4096, tail=True)
    trace = excerpt(Path(log_name).with_suffix(".trace"), 16384)
    log = re.sub(r"https?://[^\s]+", "[REDACTED_URL]", log, flags=re.IGNORECASE)
    log = re.sub(r"(?im)^.*(?:authorization|cookie|password|secret|token|header).*$",
                 "[REDACTED_PRIVATE_DIAGNOSTIC]", log)
    diagnostic("PRE_ENV_DIAGNOSTIC " + json.dumps(dict(
        observation=observation, deadline_check=check, checked_ns=checked_ns, deadline_ns=deadline_ns,
        scenario=label, phase=reason, monotonic=clock_ns()/1_000_000_000, elapsed=(clock_ns()-started_ns)/1_000_000_000,
        deadline=deadline_ns/1_000_000_000, expected=dict(pid=pid, start=expected_start, ppid=parent),
        observer_uid=os.getuid(), kernel=os.uname().release,
        python=sys.version.split()[0],
        iteration=os.environ.get("MOCK_STRESS_ITERATION", "unavailable; see workflow iteration banner")[:80],
        processes=details, process_count=len(infos), limits=limits,
        initial_observation=current if current is not None else dict(pid=pid, state="absent"),
        initial_termination=("group-exit-proved" if group_done else "not-established"),
        capture_budget_seconds=1, capture_overrun=max(0, clock_ns()-capture_deadline_ns)/1_000_000_000,
        markers=markers, log=log, engine_trace=trace, parameters={name: os.environ.get(name, "unset")[:32]
        for name in ("MOCK_CANCEL_JITTER_SECONDS", "MOCK_CANCEL_AFTER_EOF_JITTER_SECONDS",
                     "MOCK_PGID_PUBLISH_DELAY_SECONDS", "MOCK_WORKER_START_JITTER_SECONDS",
                     "MOCK_FFMPEG_START_JITTER_SECONDS", "MOCK_SETSID_START_JITTER_SECONDS")})))


def expired_cleanup(group, checked_ns):
    # Discovery has a separate one-second budget and a 32-identity cap.
    # /proc I/O itself cannot promise a hard deadline under kernel stalls.
    handles = []
    limits = []

    def same_identity(info, fd=None):
        if fd is not None:
            try:
                if pidfd_subject(fd) != str(info["pid"]).encode("ascii"):
                    limits.append("pidfd-identity-unconfirmed")
                    return False
                signal.pidfd_send_signal(fd, 0)
            except EvidenceError as error:
                limits.append(error.details)
                return False
            except OSError as error:
                limits.append(f"pidfd-check:{type(error).__name__}")
                return False
        seen = process_info(info["pid"])
        if seen is not None and "error" in seen:
            limits.append(f"process-record:{info['pid']}:{seen['error']}")
        return seen is not None and "error" not in seen and all(seen[key] == info[key]
                                       for key in ("ppid", "start", "pgid", "sid"))

    def release_handle(fd):
        try:
            os.close(fd)
        except OSError as error:
            limits.append(f"cleanup-close:{error.errno}")
            diagnostic("PRE_ENV_SECONDARY " + json.dumps(dict(operation="cleanup_close", errno=error.errno)))

    def pin(info):
        try:
            fd = os.pidfd_open(info["pid"])
        except OSError as error:
            limits.append(f"pidfd-open:{type(error).__name__}")
            return None
        keep = False
        try:
            keep = same_identity(info, fd) and (info["pid"] != pid or (group.visible() and group.anchor_exists()))
            if keep:
                return fd
            limits.append(f"pidfd-identity-not-confirmed:{info['pid']}")
            return None
        finally:
            if not keep:
                release_handle(fd)

    def discover(until):
        index = 0
        known = {info["pid"] for _, info in handles}
        while index < len(handles) and len(handles) < 32 and clock_ns() < until:
            owner_fd, owner = handles[index]
            index += 1
            if not same_identity(owner, owner_fd):
                if not ready(owner_fd):
                    limits.append("owner-discovery-incomplete")
                continue
            try:
                path = Path(f"/proc/{owner['pid']}/task/{owner['pid']}/children")
                with path.open("r") as source:
                    children = source.read(8193)
            except OSError as error:
                limits.append(f"children-read:{type(error).__name__}")
                continue
            if len(children) > 8192:
                limits.append("children-record-truncated")
                continue
            for child in children.split():
                if len(handles) >= 32 or clock_ns() >= until:
                    limits.append("diagnostic-discovery-budget-or-identity-cap")
                    break
                if not child.isascii() or not child.isdecimal():
                    limits.append("malformed-child-inventory")
                    continue
                if int(child) in known:
                    continue
                # The parent must remain the pinned original identity on
                # both sides of this child's read and pidfd acquisition.
                if not same_identity(owner, owner_fd):
                    limits.append("parent-changed-during-discovery")
                    break
                info = process_info(int(child))
                if info is None:
                    limits.append("child-discovery-incomplete")
                    continue
                if "error" in info:
                    limits.append(f"child-record:{info['pid']}:{info['error']}")
                    continue
                if info["ppid"] != owner["pid"]:
                    limits.append("child-parent-unconfirmed")
                    continue
                fd = pin(info)
                if fd is None:
                    continue
                if not same_identity(owner, owner_fd):
                    release_handle(fd)
                    limits.append("parent-changed-during-pin")
                    break
                handles.append((fd, info))
                known.add(info["pid"])
        if index < len(handles):
            limits.append("diagnostic-discovery-budget-or-identity-cap")

    unknown_root = []
    discovery_notes = []
    root = process_info(pid, True)
    root_done = False
    expiry_reported = False

    def report_expiry():
        if not root_done and not handles:
            unknown_root.append(dict(pid=pid, ppid=parent, start=expected_start,
                                     state="unconfirmed"))
            limits.append("known-root-termination-unconfirmed")
        # Failed stat evidence belongs in the event list; the inventory identifies the root.
        inventory = [info for _, info in handles] or (unknown_root if unknown_root and "error" in root else [root])
        reason = ("publication-deadline-expired" if observation == "marker"
                  else "functional-deadline-expired")
        report(reason, inventory, [*discovery_notes, *limits],
               check="waiting", checked_ns=checked_ns)

    try:
        if missing(root):
            try:
                root_done = group.retired()
            except EvidenceError as error:
                discovery_notes.extend([root, error.details])
                # A single lost numeric stat need not strand a known live root.
                # Revalidate once on its launch directory. Pinning still requires
                # a fresh matching numeric record, fdinfo and a live launch handle.
                if (matches(current) and error.details["operation"] == "proc_directory"
                        and error.details["record_issue"] == "process-directory-present"):
                    anchored = process_info(pid, True, Path(f"/proc/self/fd/{group.anchor}/stat"))
                    root_fd = pin(anchored) if matches(anchored) else None
                    if root_fd is not None:
                        handles.append((root_fd, anchored))
                        discovery_notes.append("root-revalidated-on-launch-handle")
                    elif "error" in anchored:
                        limits.append(anchored)
        elif matches(root) and group.visible():
            root_fd = pin(root)
            if root_fd is not None:
                handles.append((root_fd, root))
        else:
            limits.append("root-identity-unavailable-before-cleanup")
            if "error" in root:
                limits.append(root)
        discover(clock_ns() + 1_000_000_000)
        report_expiry()
        expiry_reported = True
        remaining = []
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if sig == signal.SIGKILL:
                # Traps may fork during TERM cleanup. Discover again only
                # through still-authenticated parents, never adopted PIDs.
                discover(clock_ns() + 1_000_000_000)
            for fd, info in reversed(handles):
                seen = process_info(info["pid"])
                if seen is None or (seen.get("state") in ("Z", "X") and ready(fd)):
                    continue
                if not same_identity(info, fd):
                    limits.append(f"signal-identity-uncertain:{info['pid']}")
                    continue
                try:
                    signal.pidfd_send_signal(fd, sig)
                except OSError as error:
                    limits.append(f"signal-{sig.name}:{info['pid']}:{type(error).__name__}")
            cleanup_deadline_ns = clock_ns() + (200_000_000 if sig == signal.SIGTERM else 2_000_000_000)
            remaining = [info for _, info in handles]
            while clock_ns() < cleanup_deadline_ns:
                remaining = []
                for fd, info in handles:
                    seen = process_info(info["pid"])
                    # Every pinned group needs positive terminal readiness, even if
                    # the numeric view has gone away or now belongs to someone else.
                    if not ready(fd):
                        remaining.append(info)
                    if seen is not None and "error" in seen and "cleanup-record-unreadable" not in limits:
                        limits.append("cleanup-record-unreadable")
                if not remaining:
                    break
                time.sleep(0.01)
        if remaining:
            limits.append("cleanup-budget-expired")
    except EvidenceError as error:
        # A root binding failure precedes any close error recorded while pin() unwinds.
        if not expiry_reported and not handles:
            discovery_notes.append(error.details)
        else:
            limits.append(error.details)
        if not expiry_reported:
            report_expiry()
        remaining = [info for _, info in handles]
    finally:
        for fd, _ in handles:
            release_handle(fd)
    report("cleanup-incomplete-or-uncertain" if remaining or limits
           else "known-identities-stopped", remaining + unknown_root,
           [*discovery_notes, *limits, "adoptions-after-parent-exit-not-observable"])
    # The real parent may reap only after /proc confirms termination.
    # Do not turn a timeout followed by status 130 into a passing test.
    raise SystemExit(124)


def markers_ready(names):
    return bool(names) and all(Path(name).is_file() for name in names)


def observe(group):
    global current, group_done
    if observation == "capture":
        path = Path(f"/proc/self/fd/{group.anchor}/stat")
        current = process_info(pid, True, path)
        if ("error" in current or current["ppid"] != parent or current["state"] in ("Z", "X")
                or not group.bind()):
            raise EvidenceError("capture", "live-child-not-authenticated")
        after = process_info(pid, True, path)
        if ("error" in after or after["ppid"] != parent or after["start"] != current["start"]
                or after["state"] in ("Z", "X") or not group.visible()):
            current = after
            raise EvidenceError("capture", "launch-identity-changed")
        return group.key(current["start"])
    if receipt != group.key(expected_start):
        raise EvidenceError("launch_identity", "identity-rejected")
    if observation.startswith("signal-"):
        signals = {"signal-HUP": signal.SIGHUP, "signal-INT": signal.SIGINT, "signal-TERM": signal.SIGTERM}
        current = process_info(pid, True, Path(f"/proc/self/fd/{group.anchor}/stat"))
        if "error" in current:
            report("signal-source-unavailable", [current])
            raise SystemExit(65)
        if observation not in signals or not matches(current) or not group.visible() or not group.bind():
            raise EvidenceError("functional_signal_identity", "identity-rejected")
        if ready(group.fd):
            raise EvidenceError("functional_signal_identity", "group-already-exited")
        if (checked_ns := clock_ns()) >= deadline_ns:
            report("functional-deadline-expired-before-signal", [current],
                   check="before-signal", checked_ns=checked_ns)
            raise SystemExit(124)
        checked("functional_signal", signal.pidfd_send_signal, group.anchor, signals[observation], None, 0)
        return
    gap = None
    saw_live = False
    while True:
        current = process_info(pid, True)
        if (observation == "exit" and gap is None and current.get("record_issue") in ("empty", "partial")
                and clock_ns() < deadline_ns):
            gap = current
            current = process_info(pid, True)
        if gap is not None and "error" in current:
            current["initial_record_issue"] = gap["record_issue"]
            current["initial_gap"] = gap
        if missing(current):
            if gap is not None and not saw_live:
                raise EvidenceError("stat_recheck", "no-prior-matching-child")
            group_done = group.retired()
        elif (current.get("record_issue") == "sighand-unavailable" and
              observation in ("exit", "reap", "harvest")):
            if current["start"] != expected_start:
                report("identity-rejected", [current])
                raise SystemExit(65)
            if group.bind():
                group_done = ready(group.fd)
                if not group_done:
                    raise EvidenceError("pidfd_poll", "group-still-live")
            else:
                group_done = group.retired()
        elif "error" in current:
            report("process-record-unavailable-or-invalid", [current])
            raise SystemExit(65)
        elif not matches(current):
            report("identity-rejected", [current])
            raise SystemExit(65)
        elif not group.visible():
            group_done = group.retired()
        elif current["state"] in ("Z", "X"):
            group_done = ready(group.fd) if group.bind() else group.retired()
        else:
            saw_live = True
        if group_done:
            if observation == "marker":
                report("engine-exited-before-marker", [current])
                raise SystemExit(66)
            if observation != "harvest" and (checked_ns := clock_ns()) >= deadline_ns:
                report("functional-deadline-expired-after-exit", [current],
                       check="before-close", checked_ns=checked_ns)
                raise SystemExit(124)
            return
        if observation in ("reap", "harvest"):
            raise EvidenceError("reap", "group-still-live")
        if (observation == "marker" and current["state"] not in ("Z", "X")
                and markers_ready(marker_names)
                and clock_ns() < deadline_ns):
            if not group.anchor_exists():
                raise EvidenceError("marker_identity", "launch-handle-retired")
            return
        if (checked_ns := clock_ns()) >= deadline_ns:
            expired_cleanup(group, checked_ns)
        time.sleep(min(10_000_000, max(0, deadline_ns - clock_ns())) / 1_000_000_000)


current = None
group_done = False
try:
    group = Group()
    try:
        group.attach()
        result = observe(group)
    except EvidenceError as first:
        try:
            group.close()
        except EvidenceError as later:
            first.details["secondary_close"] = later.details
        raise
    except BaseException:
        try:
            group.close()
        except EvidenceError as later:
            diagnostic("PRE_ENV_SECONDARY " + json.dumps(later.details))
        raise
    group.close()
except EvidenceError as failure:
    if current is None:
        current = dict(pid=pid)
    current["evidence_error"] = failure.details
    reason = ("identity-rejected" if failure.details["record_issue"] == "identity-rejected"
              else "process-record-unavailable-or-invalid")
    report(reason, [current])
    if "secondary_close" in failure.details:
        diagnostic("PRE_ENV_SECONDARY " + json.dumps(failure.details["secondary_close"]))
    raise SystemExit(65)

finished_ns = clock_ns()
if observation != "capture" and observation != "harvest" and finished_ns >= deadline_ns:
    phase = ("functional-deadline-expired-after-exit" if group_done else
             "functional-deadline-expired-after-signal" if observation.startswith("signal-") else
             "publication-deadline-expired")
    report(phase, [current], check="after-close", checked_ns=finished_ns)
    raise SystemExit(124)
if observation == "capture":
    print(result)
elif observation in ("exit", "marker"):
    print((finished_ns - started_ns) // 1_000_000)

PY_PRE_ENV_WAIT
}

# Only the launching Bash owns wait's status. Independently prove that waiting
# cannot block; keep diagnostic harvesting separate from a functional verdict.
reap_mock_pre_env_child() {
    local child_pid=$1 child_start=$2 label=$4 launching_parent=${BASHPID}
    local -n child_result=$3 verdict=$5
    local started=${6:-0} budget=${7:-0} role=harvest proof_status=0 can_reap=false
    local measured_total=''
    pre_env_elapsed_ns=''
    child_result=unavailable
    if ((verdict == 0)); then
        if (($# == 8)); then
            role=reap
        else
            verdict=65
        fi
    fi
    # shellcheck disable=SC2310 # Retain both the first failure and the child's status.
    wait_for_mock_pre_env_exit "--${role}" "${child_pid}" "${child_start}" "${launching_parent}" \
        "${started}" "${budget}" "${label}" /dev/null || proof_status=$?
    if ((proof_status != 0)) && [[ ${role} == reap ]]; then
        verdict=${proof_status}
        role=harvest
        proof_status=0
        # shellcheck disable=SC2310 # A diagnostic harvest cannot clear the functional verdict.
        wait_for_mock_pre_env_exit --harvest "${child_pid}" "${child_start}" "${launching_parent}" \
            0 0 "${label}" /dev/null || proof_status=$?
    fi
    if ((proof_status == 0)); then
        can_reap=true
        child_result=0
        wait "${child_pid}" || child_result=$?
    elif ((verdict == 0)); then
        verdict=${proof_status}
    fi
    if ! close_mock_pre_env_custody; then
        (printf '%s\n' 'PRE_ENV_SECONDARY launch_custody_close') >&2 || :
        ((verdict != 0)) || verdict=65
    fi
    if [[ ${role} == reap ]] && ((verdict == 0)); then
        local start_ns budget_ns
        mock_pre_env_nanoseconds "${started}" start_ns && mock_pre_env_nanoseconds "${budget}" budget_ns || return 65
        if measured_total=$(
            mock_pre_env_receipt python3 -I -S -B - "${start_ns}" "${budget_ns}" <<'PY_PRE_ENV_TOTAL'
import sys
import time

started_ns, budget_ns = map(int, sys.argv[1:])
finished_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
if finished_ns >= started_ns + budget_ns:
    # Preserve the exact decision even if the diagnostic descriptor has failed.
    import os
    import select
    try:
        ready = select.poll()
        ready.register(2, select.POLLOUT)
        if (2, select.POLLOUT) in ready.poll(0):
            os.write(2, (f"PRE_ENV_DEADLINE phase=post-reap-total checked_ns={finished_ns} "
                         f"deadline_ns={started_ns + budget_ns}\n").encode("ascii"))
    except OSError:
        pass
    raise SystemExit(124)
print(finished_ns - started_ns)
PY_PRE_ENV_TOTAL
        ); then
            if [[ ${measured_total} == *$'\n.' && ${measured_total%$'\n.'} =~ ^(0|[123456789][0123456789]{0,17})$ ]]; then
                pre_env_elapsed_ns=${measured_total%$'\n.'}
                printf -v "$8" '%s' "$((pre_env_elapsed_ns / 1000000))"
            else
                verdict=65
            fi
        else
            verdict=$?
        fi
    fi
    if ! (printf 'PRE_ENV_CHILD_STATUS scenario=%s pid=%s observer=%s child=%s wait_attempted=%s wait_role=%s\n' \
        "${label}" "${child_pid}" "${verdict}" "${child_result}" "${can_reap}" "${role}"); then
        ((verdict != 0)) || verdict=65
    fi
    if (($# == 8 && verdict != 0)); then
        pre_env_elapsed_ns=''
        printf -v "$8" '%s' ''
    fi
}

# A kernel-accepted delivery and the child's eventual handler status are separate assertions.
send_mock_pre_env_signal() {
    local name=$1 target=$2 start=$3 started=$4 budget=$5 label=$6 log=$7 refusal=0 child=''
    wait_for_mock_pre_env_exit "--signal-${name}" "${target}" "${start}" "${BASHPID}" \
        "${started}" "${budget}" "${label}" "${log}" || refusal=$?
    if ((refusal != 0)); then
        reap_mock_pre_env_child "${target}" "${start}" child "${label}" refusal
        fail "${label}: functional ${name} delivery failed with status ${refusal}; child=${child}."
    fi
}

wait_for_mock_pre_env_marker() {
    local child_pid=$1 child_start=$2 marker=$3 label=$4 log_name=$5
    local parent_pid=${BASHPID} started='' unused='' observer_status=0 child_status=''

    read -r started unused </proc/uptime
    # The returned duration is unused during preparation; retain diagnostics.
    # shellcheck disable=SC2310 # Preserve the observer's explicit failure status.
    wait_for_mock_pre_env_exit --marker \
        "${child_pid}" "${child_start}" "${parent_pid}" \
        "${started}" 10 "${label}" "${log_name}" "${marker}" \
        >/dev/null || observer_status=$?
    if ((observer_status != 0)); then
        reap_mock_pre_env_child "${child_pid}" "${child_start}" child_status \
            "${label}" observer_status
        fail "${label}: preparation observer failed with status ${observer_status}; child=${child_status}."
    fi
}

# Hold real external commands on private FIFOs so /proc is sampled during exec.
check_mock_pre_env_descriptors() {
    local child=$1 owner=${BASHPID} fifo="${TEST_ROOT}/observer-fd"
    local input second grep_pid cat_pid pid verdict=0
    mkfifo -m 600 -- "${fifo}" "${fifo}-cat" || return 65
    exec {input}<>"${fifo}" || return 65
    if ! exec {second}<>"${fifo}-cat"; then
        exec {input}>&- || :
        return 65
    fi
    # Open stdin while the child still holds a writer, even if the owner
    # has already abandoned the probe. No writer may survive exec.
    grep -Fxq -- probe <"/proc/self/fd/${input}" {input}>&- {second}>&- &
    grep_pid=$!
    cat <"/proc/self/fd/${second}" {input}>&- {second}>&- >/dev/null &
    cat_pid=$!
    (
        local probe_status=0
        # The trailing builtin keeps this Bash subshell observable independently.
        python3 -I -B - "${child}" "${pre_env_keeper}" "${owner}" "${BASHPID}" "${grep_pid}" "${cat_pid}" \
            "${pre_env_writer}" "${pre_env_reader}" "${input}" "${second}" <<'PY_PRE_ENV_FD' || probe_status=$?
import os
import shutil
import stat
import sys
import time
from pathlib import Path

child, keeper, parent, sub, grep, cat, writer, reader, first, second = map(int, sys.argv[1:])
def key(path):
    st = os.stat(path)
    return st.st_dev, st.st_ino

def inventory(pid):
    result = []
    for entry in Path(f"/proc/{pid}/fd").iterdir():
        try:
            identity = key(entry)
            info = Path(f"/proc/{pid}/fdinfo/{entry.name}").read_bytes().splitlines()
        except FileNotFoundError:
            # Scanning our own table can expose the transient directory FD.
            # Missing information for a still-listed entry is not absence.
            try:
                entry.lstat()
            except FileNotFoundError:
                continue
            raise AssertionError(("missing-fdinfo", pid)) from None
        flags = int(next(x.split()[1] for x in info if x.startswith(b"flags:")), 8)
        result.append((identity, bool(flags & os.O_CLOEXEC)))
    assert result, ("empty-inventory", pid)
    return result

until = time.monotonic_ns() + 1_000_000_000
for target, name, descriptor in ((grep, "grep", first), (cat, "cat", second)):
    expected = os.stat(f"/proc/{parent}/fd/{descriptor}")
    assert stat.S_ISFIFO(expected.st_mode), ("not a FIFO", name)
    while key(f"/proc/{target}/exe") != key(shutil.which(name)):
        if time.monotonic_ns() >= until:
            raise AssertionError("fixture exec unavailable")
        time.sleep(.001)
    assert key(f"/proc/{target}/fd/0") == (expected.st_dev, expected.st_ino), ("wrong FIFO", name)
anchor = key(f"/proc/{child}")
control = {key(f"/proc/{parent}/fd/{n}") for n in (writer, reader)}
assert (anchor, True) in inventory(keeper), "custodian must hold the launch anchor CLOEXEC"
for target, name in ((grep, "grep"), (cat, "cat"), (sub, "subshell"), (parent, "owner"),
                     (child, "worker"), (os.getpid(), "external Python")):
    table = inventory(target)
    assert all(identity != anchor for identity, _ in table), ("anchor-inherited", name)
    if target != parent:
        assert all(identity not in control for identity, _ in table), ("control-pipe-inherited", name)
PY_PRE_ENV_FD
        exit "${probe_status}"
    ) || verdict=$?
    printf '%s\n' probe >&"${input}" || ((verdict != 0)) || verdict=65
    exec {input}>&- || ((verdict != 0)) || verdict=65
    exec {second}>&- || ((verdict != 0)) || verdict=65
    # Bash reaps asynchronous jobs and caches their status. A stalled job
    # is left to the existing identity-bound EXIT cleanup, never signaled
    # on the authority of a numeric PID.
    for pid in "${grep_pid}" "${cat_pid}"; do
        for _ in {1..100}; do
            [[ -d /proc/${pid} ]] || break
            sleep 0.01 || break
        done
        if [[ -d /proc/${pid} ]] || kill -0 -- "${pid}" 2>/dev/null; then
            ((verdict != 0)) || verdict=124
        elif ! wait "${pid}"; then
            ((verdict != 0)) || verdict=65
        fi
    done
    ((verdict == 0)) || return "${verdict}"
    (printf '%s\n' 'PASS fd-isolation owner worker subshell grep cat external-python') || return 65
}

test_mock_pre_env_observer_controls() {
    local pre_env_proc_fd pre_env_identity pre_env_keeper pre_env_writer pre_env_reader
    local pre_env_address pre_env_elapsed_ns pre_env_launch_budget
    local +x pre_env_ticket
    local child_pid child_start child_status control expected_status observed_status
    local tested_start tested_parent release_status expected_observer_status first_elapsed
    local captured_identity capture_status descriptor_status=0
    local ready release started unused elapsed observer_log worker_log
    local parent_pid=${BASHPID}
    local -a observer_options=()
    local -a controls=(success signal-status cached-status ordinary-error identity-rejection foreign-parent
        no-publication marker-absent engine-exited-before-marker expired-before-wait identity-rejection-130)

    printf '%s\n' 'Mock scenario: pre-env-observer-negative-controls'
    # Exercise this exact observer with real children while replacing only the
    # procfs boundary. This covers kernel-dependent metadata without changing
    # /proc, dumpability or the production engine.
    python3 -I -B - "${PROJECT_DIR}/tests/lib/mock-signals.sh" <<'PY_PRE_ENV_PROCFS'
"""Exercise the real embedded observer; alter only selected procfs/read boundaries."""
import builtins
import contextlib
import ctypes
import errno
import json
import io
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import types
from unittest.mock import patch

text = Path(sys.argv[1]).read_text()
selected_controls = set(sys.argv[2:])
source = text.split("<<'PY_PRE_ENV_WAIT'\n", 1)[1].split('\nPY_PRE_ENV_WAIT', 1)[0]
program = compile(source, 'actual-PY_PRE_ENV_WAIT', 'exec')
clock = lambda: time.clock_gettime(time.CLOCK_BOOTTIME)
real_path_open, real_path_stat = Path.open, Path.stat
real_open, real_pidfd_signal = builtins.open, signal.pidfd_send_signal
real_pidfd_open = os.pidfd_open
worker_source = '''import os,signal,sys
signal.signal(signal.SIGTERM, lambda *_: sys.exit(130))
if sys.argv[2:3] in (['threads'], ['threads-nondumpable']):
    import ctypes, threading, time
    from pathlib import Path
    print("ready -1", flush=True)
    os.read(int(sys.argv[3]), 1)
    if sys.argv[2] == 'threads-nondumpable':
        # Vary kernel ownership of proc metadata without changing credentials.
        assert ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) == 0  # PR_SET_DUMPABLE
        assert ctypes.CDLL(None).prctl(3, 0, 0, 0, 0) == 0  # PR_GET_DUMPABLE
    def companion():
        until = time.monotonic() + 3
        while Path('/proc/self/stat').read_bytes().rsplit(b') ',1)[1].split()[0] != b'Z':
            if time.monotonic() >= until: os._exit(91)
            time.sleep(.001)
        print(threading.get_native_id(), flush=True)
        os.read(0,1)
        os._exit(int(sys.argv[1]))
    threading.Thread(target=companion).start()
    ctypes.CDLL(None).pthread_exit(None)
if sys.argv[2:3] == ['opaque']:
    import ctypes
    assert ctypes.CDLL(None).prctl(15, bytes([113, 255, 41, 32, 83, 32, 53, 40, 10]), 0, 0, 0) == 0
descendant = os.fork() if len(sys.argv) > 2 and sys.argv[2] != 'opaque' else -1
if descendant == 0:
    os.read(int(sys.argv[2]), 1)
    os._exit(0)
print("ready", descendant, flush=True)
if not sys.stdin.readline() and descendant > 0:
    # On a rejected startup the parent closes the descendant's release pipe
    # and our stdin. Harvest our own child before its untrusted PID is needed.
    os.waitpid(descendant, 0)
sys.exit(int(sys.argv[1]))
'''


def proc_fields(pid):
    return Path('/proc/{}/stat'.format(pid)).read_bytes().rsplit(b') ', 1)[1].decode('ascii').split()


def await_terminal(worker):
    deadline = clock() + 2
    while clock() < deadline:
        if os.waitid(os.P_PID, worker.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
            return
        time.sleep(.005)
    raise AssertionError('controlled child did not terminate within two seconds')


def run_case(control, wanted, status=7, stat_steps=()):
    def note_secondary(error, template, *values):
        try:
            error.add_note(template.format(*values))
        except BaseException:
            pass  # Failure to attach diagnostics cannot replace the original error.

    directory = tempfile.TemporaryDirectory(prefix='observer-control-')
    try:
        root = Path(directory.name)
        log = root / 'worker.log'
        log.write_text('bounded fixture diagnostic\n')
        log.with_suffix('.trace').write_text('separate fixture trace\n')
        worker_errors = (root / 'worker.stderr').open('w+')
        thread_pipe = pipe = ()
        worker = None
        read_end = None
        first_error = None
        cleanup_stage = 'admission'

        def remember(phase, error):
            nonlocal first_error
            if first_error is None:
                first_error = error
            else:
                note_secondary(first_error, 'Worker fixture {} cleanup also failed during {}.', cleanup_stage, phase)

        def recover(phase, operation, *args, **kwargs):
            try:
                operation(*args, **kwargs)
            except BaseException as error:
                remember(phase, error)
                return False
            return True

        def close_stream(phase, stream):
            if not recover(phase, stream.close) and not stream.closed:
                # The owned Python stream can still be open if interrupted
                # before its close. Never retry a raw Linux descriptor number.
                recover(phase, stream.close)

        try:
            if control.startswith('thread-'):
                thread_pipe = os.pipe()
            elif control == 'leader-exit-descendant':
                pipe = os.pipe()
            gate = thread_pipe or pipe
            read_end = gate[0] if gate else None
            command = [sys.executable, '-c', worker_source, str(status)]
            if control == 'real-opaque-comm':
                command.append('opaque')
            if thread_pipe:
                kind = 'threads-nondumpable' if control == 'thread-late-nondumpable' else 'threads'
                command.extend((kind, str(read_end)))
            if pipe:
                command.append(str(read_end))
            worker = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=worker_errors, text=True, pass_fds=gate[:1])
            if read_end is not None:
                # A failed Linux close may already have released this number.
                descriptor, read_end = read_end, None
                os.close(descriptor)
        except BaseException as first:
            first_error = first
            if read_end is not None:
                recover('gate read close', os.close, read_end)
            for gate in (thread_pipe, pipe):
                if gate:
                    recover('gate write close', os.close, gate[1])
            if worker is not None:
                # The child can now drain its own descendant and exit on stdin EOF.
                close_stream('worker stdin close', worker.stdin)
                if not recover('worker wait', worker.wait, timeout=2):
                    recover('worker kill', worker.kill)
                    recover('worker final wait', worker.wait, timeout=2)
                close_stream('worker stdout close', worker.stdout)
            close_stream('diagnostic stream close', worker_errors)
            raise
        cleanup_stage = 'final'
        released = False
        def release():
            nonlocal released
            if not released:
                worker.stdin.write('continue\n')
                worker.stdin.flush()
                released = True
        signals, reads, states = [], [], []
        before, descendant_identity, descendant_reaped = None, None, False
        cleanup_fault = None
        anchor = None
        last_missing = False
        observed_fd = None
        closes = []
        pending_polls = []
        terminal_stat_owner = None
        try:
            assert select.select([worker.stdout], [], [], 2)[0], 'child readiness absent'
            readiness = worker.stdout.readline().split()
            assert len(readiness) == 2 and readiness[0] == 'ready', readiness
            if pipe:
                descendant_pid = int(readiness[1])
                descendant_fields = proc_fields(descendant_pid)
                assert int(descendant_fields[1]) == worker.pid
                descendant_identity = (descendant_pid, int(descendant_fields[19]))
            fields = proc_fields(worker.pid)
            expected_start, parent = int(fields[19]), os.getpid()
            before = expected_start
            anchor = os.open(f'/proc/{worker.pid}', os.O_RDONLY | os.O_DIRECTORY)
            pin_args = ['observer', 'capture', str(anchor), '', str(worker.pid), '0', str(parent),
                        '0', '0', 'launch', str(log)]
            capture_out = io.StringIO()
            with patch.object(sys, 'argv', pin_args), contextlib.redirect_stdout(capture_out):
                exec(program, {'__name__': '__main__'})
            receipt = capture_out.getvalue().strip()
            assert receipt.startswith(f'{before}:{worker.pid}:{parent}:')
            if thread_pipe:
                os.write(thread_pipe[1], b'x')
                assert select.select([worker.stdout], [], [], 3)[0]
                sibling = int(worker.stdout.readline())
                assert proc_fields(worker.pid)[0] == 'Z'
                sibling_stat = Path(f'/proc/{worker.pid}/task/{sibling}/stat')
                assert sibling_stat.read_bytes().rsplit(b') ', 1)[1].split()[0] not in (b'Z', b'X')
            proc_path = '/proc/{}/stat'.format(worker.pid)
            if control.startswith('terminal-owner') or control in ('disappeared-reaped', 'leader-exit-descendant'):
                release()
                await_terminal(worker)
                if control == 'disappeared-reaped':
                    assert worker.wait(timeout=1) == status
            if control == 'wrong-start':
                expected_start += 1
            if control == 'wrong-parent':
                parent += 1
            def owner_stat(path, *args, **kwargs):
                if path == Path(proc_path).parent:
                    if control == 'retiring-hidden' and reads:
                        raise FileNotFoundError(errno.ENOENT, 'controlled hidden process directory')
                    if control == 'cleanup-root-pin-EIO' and observed_fd is not None:
                        raise OSError(errno.EIO, 'controlled cleanup binding failure')
                    if last_missing:
                        fault = {'inaccessible-child-directory': 'EACCES', 'dir-perm': 'EPERM',
                                 'dir-io': 'EIO', 'dir-io-reaped': 'EIO', 'dir-esrch': 'ESRCH', 'dir-notdir': 'ENOTDIR',
                                 'hidden-live': 'ENOENT', 'absence-eperm': 'ENOENT'}.get(control)
                        if fault:
                            raise OSError(getattr(errno, fault), 'controlled directory outcome')
                        if control == 'late-absence':
                            namespace['clock_ns'] = lambda: started_ns + duration_ns + 10_000_000
                    if control == 'late-identity' and len(reads) == 2:
                        namespace['clock_ns'] = lambda: started_ns + duration_ns + 10_000_000
                    if control == 'replaced-directory' and len(reads) == 2:
                        return real_path_stat(Path('/proc/self'))
                if str(path) == proc_path and control == 'owner-metadata-error':
                    raise OSError('controlled metadata error')
                result = real_path_stat(path, *args, **kwargs)
                if str(path) == proc_path and ('owner' in control):
                    values = list(result)
                    values[4] = os.getuid() + 1
                    return os.stat_result(values)
                return result
            def proc_open(path, *args, **kwargs):
                nonlocal last_missing
                if control == 'capture-error' and str(path) == str(log):
                    raise PermissionError('controlled diagnostic read denial')
                if control == 'cleanup-partial-inventory' and str(path).endswith('/children'):
                    raise OSError(errno.EIO, 'controlled incomplete children inventory')
                anchored_stat = control in ('retiring-capture', 'retiring-signal') and path == Path(f'/proc/self/fd/{anchor}/stat')
                if str(path) != proc_path and not anchored_stat:
                    return real_path_open(path, *args, **kwargs)
                reads.append(str(path))
                if control.startswith('cleanup-root-') and len(reads) >= 2:
                    kind = control.removeprefix('cleanup-root-')
                    if (kind in ('missing', 'pin-EIO') and len(reads) == 2) or kind == 'persistent':
                        raise FileNotFoundError(errno.ENOENT, 'controlled diagnostic discovery')
                    if kind in ('EACCES', 'EIO'):
                        raise OSError(getattr(errno, kind), 'controlled root stat')
                if stat_steps:
                    assert len(reads) <= len(stat_steps), (control, 'extra opening of stat')
                step = stat_steps[len(reads) - 1] if len(reads) <= len(stat_steps) else None
                if step in ('terminal', 'late-terminal', 'opaque-comm', 'cut-start', 'unicode-number'):
                    release()
                    await_terminal(worker)
                    if step == 'late-terminal':
                        # Model the read finishing past the original deadline without a real delay.
                        namespace['clock_ns'] = lambda: time.clock_gettime_ns(time.CLOCK_BOOTTIME) + duration_ns + 1_000_000_000
                if step in ('stat-missing', 'open-esrch'):
                    last_missing = True
                    raise OSError(errno.ENOENT if step == 'stat-missing' else errno.ESRCH, 'controlled stat open')
                if step == 'read-and-close':
                    class FaultedStream:
                        def read(self, size):
                            raise OSError(errno.ESRCH, 'controlled read')
                        def close(self):
                            raise OSError(errno.EIO, 'controlled close')
                    return FaultedStream()
                if step == 'read-esrch':
                    last_missing = True
                    class Unreadable(io.BytesIO):
                        def read(self, *args):
                            raise ProcessLookupError(errno.ESRCH, 'controlled stat read')
                    return Unreadable()
                if step == 'io':
                    raise OSError(errno.EIO, 'controlled stat IO')
                if step == 'empty-at-limit':
                    namespace['clock_ns'] = lambda: started_ns + duration_ns
                    return io.BytesIO(b'')
                if step == 'denied' or control == 'unreadable-proc' or cleanup_fault == 'read-error':
                    raise PermissionError('controlled procfs read denial')
                if control == 'real-opaque-comm':
                    with real_path_open(path, *args, **kwargs) as stream:
                        actual = stream.read()
                    assert b'\xff' in actual.rsplit(b') ', 1)[0]
                    return io.BytesIO(actual)
                with real_path_open(path, *args, **kwargs) as handle:
                    raw = handle.read().decode('ascii')
                prefix, body = raw.rsplit(') ', 1)
                fields = body.split()
                states.append(fields[0])
                if step and step.startswith('retiring-'):
                    # Model the complete do_task_stat record when lock_task_sighand fails.
                    # Kernel task-state sampling precedes acquisition of that lock.
                    fields[1:4] = ['0', '-1', '-1']
                    fields[17] = '0'
                    if step == 'retiring-wrong-start':
                        fields[19] = str(expected_start + 1)
                    if step == 'retiring-corrupt':
                        fields[8] = 'FIXTURE_PRIVATE_STAT'
                    if step in ('retiring-terminal', 'retiring-reaped', 'retiring-late', 'retiring-marker',
                                'retiring-reap-late', 'retiring-harvest-late'):
                        release()
                        await_terminal(worker)
                    if step == 'retiring-reaped':
                        assert worker.wait(timeout=1) == status
                    if step in ('retiring-late', 'retiring-reap-late', 'retiring-harvest-late'):
                        namespace['clock_ns'] = lambda: started_ns + duration_ns
                    return io.BytesIO((prefix + ') ' + ' '.join(fields) + '\n').encode())
                if step == 'empty-at-reap':
                    last_missing = True
                    release()
                    await_terminal(worker)
                    worker.wait(timeout=1)  # Remove the proc entry independently of the observer.
                if step in ('empty', 'empty-at-reap'):
                    return io.BytesIO(b'')
                if step == 'malformed':
                    return io.BytesIO(b'not a process record')
                if step == 'embedded-nul':
                    return io.BytesIO(b'FIXTURE_PRIVATE_STAT\x00')
                if step == 'missing-comm-end':
                    return io.BytesIO(f'{worker.pid} (FIXTURE_PRIVATE_STAT\n'.encode())
                if step == 'long-comm':
                    prefix = f'{worker.pid} (' + 'FIXTURE_PRIVATE_STAT' * 4
                if step == 'out-of-range':
                    fields[5] = str(1 << 32)
                if step == 'zero-start':
                    fields[19] = '0'
                if step in ('long-comm', 'out-of-range', 'zero-start'):
                    return io.BytesIO((prefix + ') ' + ' '.join(fields) + '\n').encode())
                if step == 'bad-header':
                    fields[0] = 'Z'
                    return io.BytesIO((str(worker.pid) + ') ' + ' '.join(fields)).encode())
                if step == 'short-wrong-parent':
                    fields[1] = str(parent + 1)
                if step in ('short', 'short-wrong-parent') or control == 'truncated-proc':
                    return io.BytesIO((prefix + ') ' + ' '.join(fields[:3])).encode())
                if step == 'reused' or control == 'reused-start' or cleanup_fault == 'changed-start':
                    fields[19] = str(int(fields[19]) + 1)
                    return io.BytesIO((prefix + ') ' + ' '.join(fields) + '\n').encode())
                if step == 'last-live':
                    # Return this live snapshot; only the next read can see the zombie.
                    assert fields[0] not in ('Z', 'X')
                    release()
                    await_terminal(worker)
                if control in ('live-owner-change', 'termination-during-read', 'owner-metadata-error') and not released:
                    release()
                    if control == 'termination-during-read':
                        await_terminal(worker)
                if step == 'cut-start':
                    fragment = (prefix + ') ' + ' '.join(fields[:19]) + ' ' + str(expected_start)).encode()
                    assert raw.encode().startswith(fragment)
                    if control == 'cut-matches-expected':
                        assert raw.encode()[len(fragment):len(fragment) + 1].isdigit()
                    return io.BytesIO(fragment)
                if step in ('obsolete-state', 'negative-pgid', 'nonzero-obsolete'):
                    index, value = {'obsolete-state': (0, 'x'), 'negative-pgid': (2, '-1'),
                                    'nonzero-obsolete': (18, '1')}[step]
                    fields[index] = value
                    return io.BytesIO((prefix + ') ' + ' '.join(fields) + '\n').encode())
                if step in ('bad-number', 'bad-short'):
                    fields[4] = 'FIXTURE_PRIVATE_STAT'
                    body = ' '.join(fields[:8] if step == 'bad-short' else fields)
                    return io.BytesIO((prefix + ') ' + body + ('' if step == 'bad-short' else '\n')).encode())
                if step in ('wrong-ppid', 'foreign-pid', 'unicode-number', 'signed-unsigned', 'too-few',
                            'newline-absent', 'fake-comm', 'opaque-comm', 'extra-field', 'too-large'):
                    if step == 'foreign-pid':
                        prefix = str(worker.pid + 1) + ' (controlled'
                    if step == 'wrong-ppid':
                        fields[1] = str(parent + 1)
                    if step == 'unicode-number':
                        fields[19] = ''.join(chr(0x660 + int(d)) for d in str(expected_start))
                    if step == 'signed-unsigned':
                        fields[6] = '-1'
                    if step == 'too-few':
                        fields = fields[:20]
                    if step == 'extra-field':
                        fields.append('0')
                    if step == 'too-large':
                        return io.BytesIO(b'x' * 4097)
                    if step == 'fake-comm':
                        return io.BytesIO(f'{worker.pid} (x) S {parent}'.encode())
                    name = (f'{worker.pid} ('.encode() + b') (\xff\n) S 8' if step == 'opaque-comm' else prefix.encode())
                    return io.BytesIO(name + b') ' + ' '.join(fields).encode() +
                                      (b'' if step == 'newline-absent' else b'\n'))
                return io.BytesIO(raw.encode())
            def capture_open(path, *args, **kwargs):
                if control == 'capture-error' and str(path) == str(log):
                    raise PermissionError('controlled diagnostic read denial')
                return real_open(path, *args, **kwargs)
            def pin_open(target, *args, **kwargs):
                nonlocal cleanup_fault, observed_fd
                if control == 'group-open-error':
                    raise PermissionError(errno.EACCES, 'controlled group open')
                if control == 'pidfd-open-error':
                    raise PermissionError('controlled pidfd acquisition error')
                fd = real_pidfd_open(os.getpid() if control in ('unbound-fd', 'cleanup-foreign-fd', 'cleanup-close-error', 'retiring-foreign') else target, *args, **kwargs)
                observed_fd = fd
                if control in ('cleanup-record-error', 'pidfd-pin-race'):
                    cleanup_fault = 'read-error' if control == 'cleanup-record-error' else 'changed-start'
                return fd
            def observe_signal(fd, signum, *args, **kwargs):
                if not signum and fd == anchor and control in ('anchor-eio', 'anchor-lost', 'absence-eperm'):
                    number = {'anchor-eio': errno.EIO, 'anchor-lost': errno.ESRCH, 'absence-eperm': errno.EPERM}[control]
                    raise OSError(number, 'controlled launch-handle outcome')
                if signum:
                    fdinfo = Path('/proc/self/fdinfo/{}'.format(fd)).read_text()
                    pinned = int(next(line.split(':', 1)[1] for line in fdinfo.splitlines()
                                      if line.startswith('Pid:')))
                    if pinned == -1:
                        return real_pidfd_signal(fd, signum, *args, **kwargs)
                    if control in ('cleanup-still-live', 'cleanup-partial-inventory'):
                        assert pinned == worker.pid
                        return None  # Keep the genuine group alive until its private release barrier.
                    signals.append((pinned, int(signum)))
                    assert control in ('expired-cleanup-130', 'capture-error', 'cleanup-root-missing'), signals
                    assert pinned == worker.pid, 'observer signaled a foreign process'
                return real_pidfd_signal(fd, signum, *args, **kwargs)
            real_poll = select.poll
            real_close = os.close
            class CheckedPoll:
                def __init__(self):
                    self.poller = real_poll()
                def register(self, fd, events):
                    assert events == select.POLLIN
                    self.poller.register(fd, events)
                def poll(self, timeout):
                    nonlocal terminal_stat_owner
                    assert timeout == 0
                    assert control != 'unbound-fd', 'unbound handle was polled'
                    if control in ('poll-error', 'poll-and-close'):
                        raise OSError(errno.EIO, 'controlled group poll')
                    if control == 'poll-unexpected':
                        return [(observed_fd, select.POLLHUP)]
                    if control in ('just-before', 'at-limit', 'ten-ms-late', 'late-poll', 'expiry-and-close'):
                        drift = {'just-before': -10_000_000, 'at-limit': 0}.get(control, 10_000_000)
                        namespace['clock_ns'] = lambda: started_ns + duration_ns + drift
                    events = self.poller.poll(timeout)
                    if control.startswith('retiring-'):
                        assert observed_fd is not None
                        assert int(Path(f'/proc/self/fdinfo/{observed_fd}').read_text().split('Pid:\t')[1].splitlines()[0]) == worker.pid
                        pending_polls.append(bool(events))
                    if thread_pipe:
                        if not pending_polls:
                            assert not events and not os.waitid(os.P_PID, worker.pid, os.WEXITED|os.WNOHANG|os.WNOWAIT)
                            assert sibling_stat.read_bytes().rsplit(b') ', 1)[1].split()[0] not in (b'Z', b'X')
                            pending_polls.append(False)
                            release()
                            await_terminal(worker)
                            # WNOWAIT retains this exact child throughout the next observation.
                            terminal_stat_owner = os.stat('stat', dir_fd=anchor).st_uid
                        else:
                            assert events and os.waitid(os.P_PID, worker.pid, os.WEXITED|os.WNOWAIT)
                            pending_polls.append(True)
                            if control in ('thread-late', 'thread-late-nondumpable'):
                                namespace['clock_ns'] = lambda: started_ns + duration_ns + 10_000_000
                    return events
            def check_close(fd):
                real_close(fd)
                if fd == observed_fd:
                    closes.append(fd)
                    if control == 'reap-late-close':
                        namespace['clock_ns'] = lambda: started_ns + duration_ns
                    if control in ('close-error', 'poll-and-close', 'expiry-and-close', 'cleanup-close-error'):
                        raise OSError(errno.EIO, 'controlled group close after consumption')
            duration_ns = 50_000_000 if control in ('expired-cleanup-130', 'capture-error',
                'cleanup-record-error', 'pidfd-open-error', 'pidfd-pin-race', 'cleanup-foreign-fd', 'cleanup-close-error') else 1_000_000_000
            if control.startswith('cleanup-root-') or control in ('cleanup-still-live', 'cleanup-partial-inventory'):
                duration_ns = 0
            started_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
            if control == 'cut-matches-expected':
                expected_start //= 10   # Simulate an older identity with the same PID.
                receipt = receipt.replace(str(before) + ':', str(expected_start) + ':', 1)
            mode = {'marker-gap': 'marker', 'retiring-marker': 'marker', 'retiring-capture': 'capture',
                    'retiring-signal': 'signal-TERM', 'retiring-reap-late': 'reap',
                    'reap-late-close': 'reap', 'retiring-harvest-late': 'harvest'}.get(control, 'exit')
            if control == 'retiring-marker':
                (root/'absent').touch()
            arguments = ['observer', mode, str(anchor), receipt, str(worker.pid), str(expected_start), str(parent),
                         str(started_ns), str(duration_ns), control, str(log), str(root/'absent')]
            out, err = io.StringIO(), io.StringIO()
            observer_status, unexpected = 0, None
            namespace = {'__name__': '__main__'}
            # Limit injected syscalls to the observer. Python's own Popen.wait
            # can also use a pidfd and poll, independently of this fixture.
            observed_os = types.SimpleNamespace(**vars(os))
            observed_os.pidfd_open, observed_os.close = pin_open, check_close
            observed_select = types.SimpleNamespace(**vars(select))
            observed_select.poll = CheckedPoll
            observed_signal = types.SimpleNamespace(**vars(signal))
            observed_signal.pidfd_send_signal = observe_signal
            fds_before = set(os.listdir('/proc/self/fd'))
            with patch.object(Path, 'stat', owner_stat), patch.object(Path, 'open', proc_open), \
                    patch.object(builtins, 'open', capture_open), \
                    patch.dict(sys.modules, dict(os=observed_os, select=observed_select, signal=observed_signal)), \
                    patch.object(sys, 'argv', arguments), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    exec(program, namespace)
                except SystemExit as exc:
                    observer_status = int(exc.code or 0)
                except Exception as exc:
                    unexpected = (type(exc).__name__, [(f.name, f.lineno) for f in traceback.extract_tb(exc.__traceback__)])
            assert set(os.listdir('/proc/self/fd')) == fds_before, (control, 'observer descriptor leak')
            if control == 'marker-gap':
                # The real launch watchdog can expire before Python first runs.
                # Exercise the predicate independently of wall-clock progress.
                ready_set = namespace['markers_ready']
                absent = root / 'never-created'
                assert not ready_set([]) and not ready_set([log, absent])
                assert not ready_set([absent, log]) and not ready_set([log, absent, log])
                assert ready_set([log, log.with_suffix('.trace')])
            if control == 'cleanup-root-pin-EIO':
                fd = real_pidfd_open(worker.pid)
                try:
                    poller = real_poll()
                    poller.register(fd, select.POLLIN)
                    assert not poller.poll(0)
                    assert os.waitid(os.P_PID, worker.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None
                finally:
                    os.close(fd)
                assert closes == [observed_fd] and len(reads) == 3 and not signals
            if control in ('retiring-terminal', 'retiring-reaped'):
                assert Path(proc_path).parent.exists() == (control == 'retiring-terminal')
            if control in ('expired-cleanup-130', 'capture-error', 'cleanup-root-missing'):
                await_terminal(worker)
                child_status = worker.wait(timeout=1)
                assert child_status == 130, (control, child_status)
            else:
                if worker.returncode is None:
                    release()
                    await_terminal(worker)
                child_status = worker.wait(timeout=1)
                assert child_status == status, (control, child_status)
                assert not signals, (control, signals)
            assert unexpected is None, (control, unexpected, err.getvalue())
            assert observer_status == wanted, (control, observer_status, wanted, err.getvalue())
            if thread_pipe:
                assert pending_polls == [False, True], (control, pending_polls)
                assert len(closes) == 1, (control, closes)
            if control.startswith('retiring-'):
                expected_polls = {'retiring-terminal': [True], 'retiring-late': [True],
                                  'retiring-live': [False], 'retiring-reap-late': [True],
                                  'retiring-harvest-late': [True]}.get(control, [])
                assert pending_polls == expected_polls, (control, pending_polls)
                assert not signals and 'FIXTURE_PRIVATE_STAT' not in err.getvalue(), control
            if stat_steps:
                assert len(reads) == len(stat_steps), (control, len(reads))
                if not wanted:
                    if control in ('retiring-terminal', 'retiring-reaped', 'retiring-harvest-late'):
                        assert namespace['group_done'] and namespace['current']['record_issue'] == 'sighand-unavailable'
                    elif stat_steps[-1] == 'absent':
                        assert namespace['group_done'] and not Path(proc_path).parent.exists()
                    else:
                        seen = namespace['current']
                        assert (seen['pid'], seen['ppid'], seen['start'], seen['state']) == (
                            worker.pid, parent, expected_start, 'Z')
            if wanted:
                assert not out.getvalue(), (control, 'failure emitted success duration')
                reports = [json.loads(line.split(' ', 1)[1]) for line in err.getvalue().splitlines()
                           if line.startswith('PRE_ENV_DIAGNOSTIC ')]
                assert reports, (control, 'missing diagnostic')
                for report in reports:
                    assert {'expected', 'initial_observation', 'initial_termination', 'monotonic', 'deadline', 'kernel'} <= report.keys()
                    assert report['expected'] == dict(pid=worker.pid, start=expected_start, ppid=parent)
                    if control in ('wrong-start', 'wrong-parent'):
                        assert report['phase'] == 'identity-rejected' and not reads, control
                    elif control in ('empty-without-prior-identity', 'late-absence', 'dir-io-reaped'):
                        row = report['initial_observation']
                        assert row['proc_owner'] == 'unavailable' and row['initial_gap']['proc_owner'] == os.getuid()
                    elif thread_pipe:
                        observed = report['initial_observation']
                        assert (observed['pid'], observed['ppid'], observed['start'], observed['state']) == (
                            worker.pid, parent, expected_start, 'Z'), control
                        assert terminal_stat_owner is not None
                        assert observed['proc_owner'] == terminal_stat_owner, (
                            control, observed['proc_owner'], terminal_stat_owner)
                    else:
                        assert report['initial_observation']['proc_owner'] == os.getuid(), control
                if control in ('unreadable-proc', 'truncated-proc'):
                    assert 'error' in reports[0]['initial_observation']
                initial = reports[0]['initial_observation']
                expected_rules = {
                    'malformed-record': ('pid-prefix', 1), 'empty-then-bad-header': ('pid-prefix', 1),
                    'foreign-pid': ('pid-prefix', 1), 'too-large': ('record-size', None),
                    'embedded-nul': ('embedded-nul', None), 'missing-comm-end': ('command-delimiter', 2),
                    'long-comm': ('command-length', 2), 'too-few': ('field-count', None),
                    'extra-field': ('field-count', None), 'obsolete-state': ('task-state', 3),
                    'negative-pgid': ('negative-field', 5), 'nonzero-obsolete': ('obsolete-field', 21),
                    'bad-number': ('number-format', 7), 'unicode-number': ('number-format', 22),
                    'signed-unsigned': ('number-format', 9), 'out-of-range': ('number-range', 8),
                    'zero-start': ('identity-range', None), 'corrupt-short-no-reopen': ('number-format', 7),
                }
                if control.startswith('retiring-'):
                    assert initial.get('record_issue') == {
                        'retiring-live': 'sighand-unavailable', 'retiring-marker': 'sighand-unavailable',
                        'retiring-late': 'sighand-unavailable', 'retiring-wrong-start': 'sighand-unavailable',
                        'retiring-corrupt': 'malformed', 'retiring-foreign': 'sighand-unavailable',
                        'retiring-hidden': 'sighand-unavailable', 'retiring-signal': 'sighand-unavailable',
                        'retiring-capture': 'sighand-unavailable', 'retiring-reap-late': 'sighand-unavailable'}[control], control
                    if control == 'retiring-live':
                        assert initial['evidence_error']['record_issue'] == 'group-still-live'
                    if control in ('retiring-hidden', 'retiring-foreign'):
                        expected_operation, expected_issue = {
                            'retiring-hidden': ('launch_signal_zero', 'still-exists'),
                            'retiring-foreign': ('fdinfo_identity', 'unbound-pidfd')}[control]
                        evidence = initial['evidence_error']
                        assert (evidence['operation'], evidence['record_issue']) == (expected_operation, expected_issue)
                    if control == 'retiring-wrong-start':
                        assert reports[0]['phase'] == 'identity-rejected'
                    if control == 'retiring-corrupt':
                        assert (initial['stat_rule'], initial['stat_field']) == ('number-format', 11)
                    if control == 'retiring-capture':
                        assert reads == [f'/proc/self/fd/{anchor}/stat']
                        assert initial['evidence_error']['record_issue'] == 'live-child-not-authenticated'
                    if control == 'retiring-signal':
                        assert reads == [f'/proc/self/fd/{anchor}/stat']
                        assert reports[0]['phase'] == 'signal-source-unavailable'
                    if control in ('retiring-late', 'retiring-reap-late'):
                        assert reports[0]['phase'] == 'functional-deadline-expired-after-exit'
                    if control == 'retiring-marker':
                        assert reports[0]['phase'] == 'process-record-unavailable-or-invalid'
                if control in expected_rules:
                    assert initial['operation'] == 'stat_parse' and initial['record_issue'] == 'malformed', control
                    assert (initial.get('stat_rule'), initial.get('stat_field')) == expected_rules[control], control
                    assert 'FIXTURE_PRIVATE_STAT' not in err.getvalue(), 'stat record contents disclosed'
                if control == 'unreadable-proc':
                    assert initial['error'] == 'PermissionError' and len(reads) == 1
                if control == 'truncated-proc':
                    assert initial['record_issue'] == initial['initial_record_issue'] == 'partial'
                    assert len(reads) == 2
                if control in ('missing-stat-live-directory', 'inaccessible-child-directory',
                               'empty-without-prior-identity'):
                    evidence = initial['evidence_error']
                    if control == 'inaccessible-child-directory':
                        assert (evidence['operation'], evidence['errno']) == ('proc_directory', errno.EACCES), control
                    else:
                        assert evidence['record_issue'] == {
                            'missing-stat-live-directory': 'process-directory-present',
                            'empty-without-prior-identity': 'no-prior-matching-child'}[control]
                if control == 'empty-then-denied':
                    assert initial['error'] == 'PermissionError' and initial['initial_record_issue'] == 'empty'
                if control == 'empty-then-reused':
                    assert reports[0]['phase'] == 'identity-rejected' and initial['start'] != expected_start
                if control == 'empty-then-bad-header':
                    assert initial['record_issue'] == 'malformed' and initial['initial_record_issue'] == 'empty'
                if control in ('at-limit', 'retiring-reap-late', 'reap-late-close'):
                    when = 'after-close' if control == 'reap-late-close' else 'before-close'
                    assert reports[0]['observation'] == mode and reports[0]['deadline_check'] == when, control
                    assert reports[0]['checked_ns'] == reports[0]['deadline_ns'] == started_ns + duration_ns, control
                if control == 'exit-after-deadline':
                    assert reports[0]['phase'] == 'functional-deadline-expired-after-exit'
                if control in ('dir-perm', 'dir-io', 'dir-io-reaped', 'dir-esrch', 'dir-notdir'):
                    number = {'dir-perm': errno.EPERM, 'dir-io': errno.EIO, 'dir-io-reaped': errno.EIO, 'dir-esrch': errno.ESRCH,
                              'dir-notdir': errno.ENOTDIR}[control]
                    assert (initial['evidence_error']['operation'], initial['evidence_error']['errno']) == ('proc_directory', number)
                if control in ('direct-missing', 'direct-open-esrch', 'direct-read-esrch', 'hidden-live'):
                    assert initial['operation'] == ('stat_read' if control == 'direct-read-esrch' else 'stat_open')
                    assert initial['errno'] == (errno.ESRCH if 'esrch' in control else errno.ENOENT)
                    assert initial['evidence_error']['record_issue'] == ('still-exists' if control == 'hidden-live'
                                                                        else 'process-directory-present')
                if control in ('group-open-error', 'poll-error', 'poll-and-close', 'close-error', 'poll-unexpected', 'unbound-fd'):
                    wanted_op = {'group-open-error':'pidfd_open', 'poll-error':'pidfd_poll', 'poll-and-close':'pidfd_poll',
                                 'close-error':'pidfd_close', 'poll-unexpected':'pidfd_poll', 'unbound-fd':'fdinfo_identity'}[control]
                    assert initial['evidence_error']['operation'] == wanted_op
                if control in ('close-error', 'poll-and-close', 'expiry-and-close', 'cleanup-close-error'):
                    assert len(closes) == 1
                if control in ('poll-and-close', 'expiry-and-close', 'cleanup-close-error'):
                    # The primary report may describe the same close. Check
                    # the separate record produced by the one injected EIO.
                    prefix = 'PRE_ENV_SECONDARY '
                    secondary = [line.removeprefix(prefix) for line in err.getvalue().splitlines()
                                 if line.startswith(prefix)]
                    assert len(secondary) == 1, (control, 'expected one secondary close diagnostic')
                    def unique_fields(pairs):
                        fields = dict(pairs)
                        assert len(fields) == len(pairs), (control, 'duplicate secondary close diagnostic field')
                        return fields

                    detail = json.loads(secondary[0], object_pairs_hook=unique_fields)
                    operation = 'cleanup_close' if control == 'cleanup-close-error' else 'pidfd_close'
                    assert (isinstance(detail, dict) and detail.get('operation') == operation
                            and type(detail.get('errno')) is int and detail['errno'] == errno.EIO), (
                                control, 'unexpected secondary close diagnostic')
                if control in ('anchor-eio', 'anchor-lost', 'absence-eperm'):
                    detail = initial['evidence_error']
                    if control == 'anchor-lost':
                        assert detail['record_issue'] == 'launch-handle-retired', control
                    else:
                        assert detail['operation'] == 'launch_signal_zero', control
                        assert detail['errno'] == (errno.EIO if control == 'anchor-eio' else errno.EPERM), control
                if control.startswith('cleanup-root-') and control != 'cleanup-root-missing':
                    assert reports[-1]['phase'] == 'cleanup-incomplete-or-uncertain', (control, reports[-1]['phase'])
                    assert 'known-root-termination-unconfirmed' in reports[-1]['limits'] and reports[-1]['process_count'] >= 1, (control, 'lost-root')
                if control == 'cleanup-root-pin-EIO':
                    assert [r['phase'] for r in reports] == ['functional-deadline-expired', 'cleanup-incomplete-or-uncertain']
                    for r in reports:
                        events = [(e['operation'], e['record_issue'], e['error'], e['errno'])
                                  for e in r['limits'] if isinstance(e, dict)]
                        assert events == [('stat_open', 'io', 'FileNotFoundError', errno.ENOENT),
                                          ('proc_directory', 'process-directory-present', 'ValueError', None),
                                          ('proc_directory', 'io', 'OSError', errno.EIO)], (control, 'revalidation-chain', events)
                        assert [(p['pid'], p['start'], p['state']) for p in r['processes']] == [(worker.pid, before, 'unconfirmed')]
                if control in ('cleanup-still-live', 'cleanup-partial-inventory'):
                    assert reports[-1]['phase'] == 'cleanup-incomplete-or-uncertain', (control, 'unproved-stop')
                    assert 'cleanup-budget-expired' in reports[-1]['limits'] and reports[-1]['process_count'] >= 1, (control, 'live handle forgotten')
                    if control == 'cleanup-partial-inventory':
                        assert any('children-read' in str(limit) for limit in reports[-1]['limits'])
                if control == 'cleanup-root-missing':
                    assert 'root-revalidated-on-launch-handle' in reports[-1]['limits']
                    assert signals == [(worker.pid, int(signal.SIGTERM))], (control, signals)
                    assert any(isinstance(x, dict) and x.get('operation') == 'stat_open'
                               and x.get('errno') == errno.ENOENT for x in reports[-1]['limits'])
                if control in ('expired-cleanup-130', 'capture-error', 'cleanup-root-missing'):
                    assert reports[0]['deadline_check'] == 'waiting' and reports[0]['checked_ns'] >= started_ns + duration_ns
                    assert reports[-1]['phase'] == 'known-identities-stopped', (control, reports[-1]['phase'])
                if control == 'read-close-failure':
                    assert (initial['operation'], initial['errno']) == ('stat_read', errno.ESRCH)
                    assert (initial['secondary']['operation'], initial['secondary']['errno']) == ('stat_close', errno.EIO)
                if control == 'capture-error':
                    assert 'PermissionError' in reports[0]['log']
                    assert reports[0]['engine_trace'] == 'separate fixture trace\n'
                if control in ('cleanup-record-error', 'pidfd-open-error', 'pidfd-pin-race', 'cleanup-foreign-fd', 'cleanup-close-error'):
                    assert reports[-1]['phase'] == 'cleanup-incomplete-or-uncertain'
                    assert reports[-1]['limits']
            elif control == 'retiring-harvest-late':
                assert not out.getvalue(), (control, 'diagnostic harvest emitted a functional duration')
            else:
                assert re.fullmatch(r"[0-9]+\n", out.getvalue()), (control, "invalid elapsed duration output")
            if 'owner' in control and control != 'owner-metadata-error':
                assert namespace['current']['proc_owner'] == os.getuid() + 1
            if control == 'owner-metadata-error':
                assert namespace['current']['proc_owner'] == 'unavailable'
                assert namespace['current']['owner_error'] == 'OSError'
            if descendant_identity:
                descendant_fields = proc_fields(descendant_pid)
                assert int(descendant_fields[19]) == descendant_identity[1]
                assert descendant_fields[0] not in ('Z', 'X'), 'leader success hid tree state'
                assert int(descendant_fields[1]) == os.getpid(), 'private subreaper did not adopt'
                os.write(pipe[1], b'x')
                until = clock() + 2
                while clock() < until:
                    found, child_wait = os.waitpid(descendant_pid, os.WNOHANG)
                    if found:
                        descendant_reaped = True
                        assert os.waitstatus_to_exitcode(child_wait) == 0
                        break
                    time.sleep(.005)
                assert descendant_reaped, 'descendant harvest deadline'
            worker_errors.seek(0)
            assert worker_errors.read() == '', 'unexpected child stderr'
            if control in ('live-owner-change', 'termination-during-read'):
                assert states and states[0] not in ('Z', 'X') and released, (control, states)
        except BaseException as first:
            first_error = first
            raise
        finally:
            scenario_error = first_error

            def stop_known(pid, start, open_handle):
                try:
                    fd = open_handle(pid)
                except ProcessLookupError:
                    return
                try:
                    if int(proc_fields(pid)[19]) == start:
                        real_pidfd_signal(fd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except BaseException as error:
                    remember('authenticated signal', error)
                finally:
                    recover('pidfd close', os.close, fd)

            def reap_descendant():
                nonlocal descendant_reaped
                until = clock() + 2
                while clock() < until:
                    try:
                        if os.waitpid(descendant_identity[0], os.WNOHANG)[0]:
                            descendant_reaped = True
                            break
                    except ChildProcessError:
                        break
                    time.sleep(.005)
                assert descendant_reaped, 'external descendant recovery not harvested'

            if before is None:
                # The startup record is untrusted. Release only this fixture's
                # gates and direct child's stdin. Never signal a reported PID.
                for gate in (thread_pipe, pipe):
                    if gate:
                        recover('gate write close', os.close, gate[1])
                close_stream('worker stdin close', worker.stdin)
            elif descendant_identity and not descendant_reaped:
                recover('descendant stop', stop_known, *descendant_identity, real_pidfd_open)

            if worker.returncode is None:
                if before is not None:
                    recover('worker stop', stop_known, worker.pid, before, os.pidfd_open)
                if not recover('worker wait', worker.wait, timeout=2):
                    recover('worker final wait', worker.wait, timeout=2)

            if before is not None:
                if descendant_identity and not descendant_reaped:
                    recover('descendant wait', reap_descendant)
                if thread_pipe:
                    recover('thread gate close', os.close, thread_pipe[1])
                if anchor is not None:
                    recover('anchor close', os.close, anchor)
                if pipe:
                    recover('descendant gate close', os.close, pipe[1])
            close_stream('diagnostic stream close', worker_errors)
            if before is not None:
                close_stream('worker stdin close', worker.stdin)
            close_stream('worker stdout close', worker.stdout)
            if scenario_error is None and first_error is not None:
                raise first_error
    except BaseException as first:
        try:
            directory.cleanup()
        except BaseException:
            note_secondary(first, 'Worker fixture temporary directory cleanup also failed.')
        raise
    else:
        directory.cleanup()
    print('PASS {} observer={} wait={} signals={} reads={}'.format(
        control, observer_status, child_status, len(signals), len(reads)))


def check_delivery(case):
    # Patch only the syscall boundary. A numeric or foreign signal is intercepted
    # before it can reach a process, including in intentionally faulty variants.
    script = """import os,signal,sys
for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, lambda actual, _: os._exit(128 + actual))
os.write(1,b'R')
os.read(0,1)
os._exit(7)
"""
    def invoke(mode, handle, token, ticks):
        out, err = io.StringIO(), io.StringIO()
        args = [mode, handle, token, child.pid, ticks, os.getpid(),
                time.clock_gettime_ns(time.CLOCK_BOOTTIME), 2_000_000_000, case, '/dev/null']
        with patch.object(sys, 'argv', ['-', *map(str, args)]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                exec(program, {'__name__': '__main__'})
                code = 0
            except SystemExit as error:
                code = error.code
        return code, out.getvalue(), err.getvalue()

    before = set(os.listdir('/proc/self/fd'))
    with contextlib.ExitStack() as stack:
        def finish(worker):
            if worker.poll() is None:
                worker.stdin.close()
                worker.wait(timeout=2)
            worker.stdin.close()
            worker.stdout.close()
        def start():
            worker = subprocess.Popen([sys.executable, '-IB', '-c', script],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            # Own each worker before another launch or readiness check can fail.
            stack.callback(finish, worker)
            return worker
        child, other = start(), start()
        for worker in (child, other):
            assert worker.stdout.read(1) == b'R'
        def anchor_for(worker):
            fd = os.open(f'/proc/{worker.pid}', os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close, fd)
            return fd
        anchor, outsider = anchor_for(child), anchor_for(other)
        code, record, _ = invoke('capture', anchor, '', 0)
        ticket, separator, extra = record.partition('\n')
        assert (code, separator, extra) == (0, '\n', ''), (case, 'invalid-capture-record')
        ticks = int(ticket.split(':', 1)[0])
        name = case.removeprefix('delivery-')
        number = getattr(errno, name, None)
        sig = getattr(signal, 'SIG' + name) if name in ('INT','TERM','HUP') else signal.SIGINT
        attempted, numeric = [], []
        def dispatch(fd, signum, *args):
            if signum:
                attempted.append((fd, signum))
                assert fd == anchor and signum == sig, (case, 'foreign-or-substituted-signal', attempted)
                if number:
                    raise OSError(number, 'controlled signal outcome')
                if name == 'vanish-at-send':
                    child.stdin.close()
                    assert child.wait(timeout=2) == 7
            return real_pidfd_signal(fd, signum, *args)
        def numeric_signal(*args):
            numeric.append(True)
            raise AssertionError((case, 'numeric-signal-fallback'))
        if name == 'gone-after-marker':
            child.stdin.close()
            assert child.wait(timeout=2) == 7
        handle = outsider if name == 'foreign' else -1 if name == 'closed' else anchor
        if name == 'replaced':
            ticks += 1
        with patch.object(signal, 'pidfd_send_signal', dispatch), patch.object(os, 'kill', numeric_signal):
            code, output, log = invoke('signal-' + sig.name[3:], handle, ticket, ticks)
        assert not numeric, (case, 'numeric-signal-fallback', numeric)
        assert not output, (case, 'unexpected-signal-output', len(output))
        if name in ('HUP', 'INT', 'TERM'):
            assert code == 0 and attempted == [(anchor, sig)] and child.wait(timeout=2) == 128 + sig, (case, code)
        else:
            assert code == 65 and 'PRE_ENV_DIAGNOSTIC ' in log, (case, code, log)
            if number or name == 'vanish-at-send':
                details = json.loads(log.split('PRE_ENV_DIAGNOSTIC ',1)[1].splitlines()[0])
                failure = details['initial_observation']['evidence_error']
                assert attempted == [(anchor, sig)] and failure['errno'] == (number or errno.ESRCH), (case, failure)
            else:
                assert not attempted, (case, 'unauthenticated-delivery', attempted)
        assert other.poll() is None, (case, 'foreign fixture changed')
    assert set(os.listdir('/proc/self/fd')) == before, (case, 'descriptor leak')
    print(f'PASS {case} observer={code} anchored_attempts={len(attempted)} numeric=0')




def check_deadline():
    end_program = text.split("<<'PY_PRE_ENV_TOTAL'\n", 1)[1].split('\nPY_PRE_ENV_TOTAL', 1)[0]
    end_program = compile(end_program, 'actual-post-wait', 'exec')
    for origin, budget in ((59_020_000_000, 5_000_000_000), (16_379_010_000_000, 5_000_000_000),
                           (33_554_427_010_000_000, 5_000_000_000), (123_456_789, 987_654_321)):
        for offset in (-1, 0, 1, 1_000_000):
            now = origin + budget + offset
            args = ['-', str(origin), str(budget)]
            out = io.StringIO()
            with patch.object(sys, 'argv', args), contextlib.redirect_stdout(out), \
                    patch.object(select, 'poll') as sink, patch.object(os, 'write') as write, \
                    patch.object(time, 'clock_gettime_ns', return_value=now), \
                    patch.object(time, 'clock_gettime', return_value=now / 1_000_000_000):
                sink.return_value.poll.return_value = [(2, select.POLLOUT)]
                try:
                    exec(end_program, {})
                    rc = 0
                except SystemExit as error:
                    rc = error.code
            if offset < 0:
                write.assert_not_called()
            else:
                write.assert_called_once_with(2, (
                    f'PRE_ENV_DEADLINE phase=post-reap-total checked_ns={now} deadline_ns={origin + budget}\n'
                ).encode('ascii'))
            assert rc == (0 if offset < 0 else 124), ('deadline-ns', origin, budget, offset, rc)
            assert out.getvalue().strip() == (str(budget + offset) if offset < 0 else ''), ('deadline-ns', offset)
    print('PASS deadline-ns 4 origins and 4 boundaries')


libc = ctypes.CDLL(None, use_errno=True)
previous_subreaper = ctypes.c_int()
assert libc.prctl(37, ctypes.byref(previous_subreaper), 0, 0, 0) == 0
assert libc.prctl(36, 1, 0, 0, 0) == 0
try:
    cases = (
        ('terminal-owner-130', 0, 130), ('terminal-owner-7', 0, 7),
        ('live-owner-change', 0, 7), ('wrong-start', 65, 7),
        ('wrong-parent', 65, 7), ('reused-start', 65, 7),
        ('termination-during-read', 0, 7), ('disappeared-reaped', 0, 7),
        ('unreadable-proc', 65, 7), ('truncated-proc', 65, 7),
        ('expired-cleanup-130', 124, 7), ('capture-error', 124, 7),
        ('owner-metadata-error', 0, 7), ('cleanup-record-error', 124, 7),
        ('pidfd-open-error', 124, 7), ('pidfd-pin-race', 124, 7),
        ('cleanup-foreign-fd', 124, 7), ('cleanup-close-error', 124, 7),
        ('read-close-failure', 65, 130, ('read-and-close',)),
        ('anchor-eio', 65, 130, ('terminal',)), ('anchor-lost', 65, 130, ('terminal',)),
        ('absence-eperm', 65, 130, ('stat-missing',)),
        ('leader-exit-descendant', 0, 7),
        ('empty-then-terminal', 0, 130, ('empty', 'terminal')),
        ('short-then-live', 0, 130, ('short', 'last-live', 'valid')),
        ('empty-then-reaped', 0, 130, ('valid', 'empty-at-reap', 'absent')),
        ('empty-without-prior-identity', 65, 130, ('empty-at-reap', 'absent')),
        ('missing-stat-live-directory', 65, 130, ('valid', 'empty', 'stat-missing')),
        ('inaccessible-child-directory', 65, 130, ('valid', 'empty', 'stat-missing')),
        ('empty-then-reused', 65, 130, ('empty', 'reused')),
        ('empty-then-denied', 65, 130, ('empty', 'denied')),
        ('empty-then-bad-header', 65, 130, ('empty', 'bad-header')),
        ('repeated-empty', 65, 130, ('empty', 'empty')),
        ('second-gap-after-live', 65, 130, ('empty', 'valid', 'empty')),
        ('malformed-record', 65, 130, ('malformed',)),
        ('short-foreign-parent', 65, 130, ('short-wrong-parent',)),
        ('exit-after-deadline', 124, 130, ('empty', 'late-terminal')),
        ('direct-missing', 65, 130, ('stat-missing',)), ('direct-open-esrch', 65, 130, ('open-esrch',)),
        ('direct-read-esrch', 65, 130, ('read-esrch',)), ('hidden-live', 65, 130, ('stat-missing',)),
        ('real-opaque-comm', 0, 130, ('terminal',)), ('marker-gap', 65, 130, ('empty',)), ('strong-io', 65, 130, ('io',)),
        ('cut-starttime', 65, 130, ('empty', 'cut-start')), ('cut-matches-expected', 65, 130, ('empty', 'cut-start')),
        ('comm-delimiter-in-name', 65, 130, ('fake-comm',)), ('native-byte-format', 0, 130, ('empty', 'opaque-comm')),
        ('just-before', 0, 130, ('empty', 'terminal')), ('at-limit', 124, 130, ('empty', 'terminal')),
        ('ten-ms-late', 124, 130, ('empty', 'terminal')), ('late-identity', 124, 130, ('empty', 'terminal')),
        ('late-poll', 124, 130, ('empty', 'terminal')), ('expiry-and-close', 124, 130, ('empty', 'terminal')),
        ('late-absence', 124, 130, ('valid', 'empty-at-reap', 'absent')),
        ('dir-io-reaped', 65, 130, ('valid', 'empty-at-reap', 'absent')), ('expired-before-read', 65, 130, ('empty-at-limit',)),
        ('group-open-error', 65, 130, ('terminal',)), ('poll-error', 65, 130, ('terminal',)),
        ('poll-unexpected', 65, 130, ('terminal',)), ('unbound-fd', 65, 130, ('terminal',)),
        ('close-error', 65, 130, ('terminal',)), ('poll-and-close', 65, 130, ('terminal',)),
        ('replaced-directory', 65, 130, ('empty', 'terminal')),
        ('retiring-terminal', 0, 143, ('retiring-terminal',)), ('retiring-reaped', 0, 143, ('retiring-reaped',)),
        ('retiring-live', 65, 143, ('retiring-live',)), ('retiring-marker', 65, 143, ('retiring-marker',)),
        ('retiring-wrong-start', 65, 143, ('retiring-wrong-start',)), ('retiring-corrupt', 65, 143, ('retiring-corrupt',)),
        ('retiring-late', 124, 143, ('retiring-late',)),
        ('retiring-hidden', 65, 143, ('retiring-hidden',)), ('retiring-foreign', 65, 143, ('retiring-foreign',)),
        ('retiring-capture', 65, 143, ('retiring-capture',)), ('retiring-signal', 65, 143, ('retiring-signal',)),
        ('reap-late-close', 124, 130, ('terminal',)),
        ('retiring-reap-late', 124, 143, ('retiring-reap-late',)), ('retiring-harvest-late', 0, 143, ('retiring-harvest-late',)),
        ('thread-direct', 0, 130, ('valid', 'valid')), ('thread-gap', 0, 130, ('empty', 'valid', 'valid')),
        ('thread-late', 124, 130, ('valid', 'valid')),
        ('thread-late-nondumpable', 124, 130, ('valid', 'valid')))
    cases += tuple((name, 65, 130, ('valid', 'empty', 'stat-missing')) for name in
                   ('dir-perm', 'dir-io', 'dir-esrch', 'dir-notdir'))
    cases += tuple((name, 65, 130, ('empty', name)) for name in
                   ('bad-number', 'foreign-pid', 'wrong-ppid', 'unicode-number', 'signed-unsigned', 'too-few',
                    'newline-absent', 'extra-field', 'too-large', 'obsolete-state', 'negative-pgid', 'nonzero-obsolete'))
    cases += tuple((name, 65, 130, (name,)) for name in
                   ('embedded-nul', 'missing-comm-end', 'long-comm', 'out-of-range', 'zero-start'))
    cases += tuple(('cleanup-root-' + fault, 124, 7) for fault in ('missing', 'persistent', 'EACCES', 'EIO', 'pin-EIO'))
    cases += (('cleanup-partial-inventory', 124, 7), ('cleanup-still-live', 124, 7))
    cases += (('corrupt-short-no-reopen', 65, 130, ('bad-short',)),)
    deliveries = ('INT', 'HUP', 'TERM', 'foreign', 'closed', 'replaced', 'gone-after-marker',
                  'vanish-at-send', 'ESRCH', 'EPERM', 'EACCES', 'EBADF', 'EINVAL', 'ENOSYS', 'EIO')
    for name in deliveries:
        name = 'delivery-' + name
        if not selected_controls or name in selected_controls:
            check_delivery(name)
    if not selected_controls or 'deadline-ns' in selected_controls:
        check_deadline()
    for case in cases:
        if not selected_controls or case[0] in selected_controls:
            run_case(*case)
finally:
    assert libc.prctl(36, previous_subreaper.value, 0, 0, 0) == 0
PY_PRE_ENV_PROCFS

    for control in "${controls[@]}"; do
        ready="${TEST_ROOT}/observer-${control}-ready"
        release="${TEST_ROOT}/observer-${control}-release"
        observer_log="${TEST_ROOT}/observer-${control}.log"
        worker_log="${TEST_ROOT}/observer-${control}-worker.log"
        expected_status=7
        [[ ${control} != success ]] || expected_status=0
        [[ ${control} != signal-status && ${control} != cached-status && ${control} != expired-before-wait && ${control} != identity-rejection-130 ]] || expected_status=130
        read -r started unused </proc/uptime
        prepare_mock_pre_env_launch "${started}" 3 || fail 'Pre-env control custodian unavailable.'
        run_mock_pre_env_program python3 -I -B - "${ready}" "${release}" "${expected_status}" \
            >"${worker_log}" 2>&1 <<'PY_PRE_ENV_CONTROL' &
from pathlib import Path
import signal
import sys
import time

ready, release = map(Path, sys.argv[1:3])
signal.signal(signal.SIGTERM, lambda *_: sys.exit(130))
ready.touch()
while not release.exists():
    time.sleep(0.01)
raise SystemExit(int(sys.argv[3]))
PY_PRE_ENV_CONTROL
        child_pid=$!
        # shellcheck disable=SC2310 # Failure is explicitly preserved by this predicate.
        capture_mock_pre_env_child child_start "${child_pid}" \
            || fail "Pre-env observer ${control}: child identity unavailable."
        wait_for_file "${ready}" 3 "pre-env observer ${control} startup"
        if [[ ${control} == success ]]; then
            # Release and collect the gated worker even if the descriptor probe failed.
            check_mock_pre_env_descriptors "${child_pid}" || descriptor_status=$?
        fi
        read -r started unused </proc/uptime
        elapsed=''
        observed_status=0
        if [[ ${control} == identity-rejection* || ${control} == foreign-parent ]]; then
            tested_start=${child_start}
            tested_parent=${parent_pid}
            if [[ ${control} == identity-rejection* ]]; then
                tested_start=$((child_start + 1))
            else
                tested_parent=$((parent_pid + 1))
            fi
            # shellcheck disable=SC2310 # Failure is explicitly preserved by this predicate.
            read_mock_pre_env_result elapsed \
                "${child_pid}" "${tested_start}" "${tested_parent}" \
                "${started}" 1 "${control}" "${worker_log}" "${ready}" \
                2>"${observer_log}" || observed_status=$?
            # Capture while the worker is still behind its gate. Report assertion
            # failures only after the parent has released and collected this child.
            capture_status=0
            read_mock_pre_env_result unused --capture "${child_pid}" 0 "${parent_pid}" 0 0 verify /dev/null \
                || capture_status=$?
            captured_identity=${unused}
            : >"${release}"
        elif [[ ${control} == no-publication || ${control} == marker-absent ]]; then
            observer_options=()
            [[ ${control} != marker-absent ]] || observer_options=(--marker)
            # shellcheck disable=SC2310 # Failure is explicitly preserved by this predicate.
            read_mock_pre_env_result elapsed "${observer_options[@]}" \
                "${child_pid}" "${child_start}" "${parent_pid}" \
                "${started}" 0.05 "${control}" "${worker_log}" \
                "${ready}" "${TEST_ROOT}/never-published" 2>"${observer_log}" || observed_status=$?
            assert_equals 124 "${observed_status}" 'pre-env observer preserves expiration'
            assert_file_contains "${observer_log}" deadline-expired \
                'pre-env observer captures failure before cleanup'
            assert_file_contains "${observer_log}" '"never-published": "absent"' \
                'pre-env observer distinguishes absent readiness'
            expected_status=130
        elif [[ ${control} == engine-exited-before-marker ]]; then
            : >"${release}"
            # shellcheck disable=SC2310 # Premature termination must stay a failure.
            read_mock_pre_env_result elapsed --marker \
                "${child_pid}" "${child_start}" "${parent_pid}" \
                "${started}" 1 "${control}" "${worker_log}" \
                "${TEST_ROOT}/never-published" 2>"${observer_log}" || observed_status=$?
            assert_equals 66 "${observed_status}" 'pre-env observer detects premature engine exit'
            assert_file_contains "${observer_log}" engine-exited-before-marker \
                'pre-env observer diagnoses absent publication after exit'
        else
            : >"${release}"
            # shellcheck disable=SC2310 # Failure is explicitly preserved by this predicate.
            read_mock_pre_env_result elapsed \
                "${child_pid}" "${child_start}" "${parent_pid}" \
                "${started}" 1 "${control}" "${worker_log}" "${ready}" \
                2>"${observer_log}" || observed_status=$?
            if ((descriptor_status == 0)); then
                assert_equals 0 "${observed_status}" 'pre-env observer only observes termination'
            fi
        fi
        expected_observer_status=${observed_status}
        first_elapsed=${elapsed}
        release_status=unobserved
        if [[ ${control} == identity-rejection* || ${control} == foreign-parent ]]; then
            read -r started unused </proc/uptime
            # The first observer failed while leaving this child untouched.
            # Bound its independently requested release before the parent reaps.
            # shellcheck disable=SC2310 # Capture secondary failure before reaping.
            if wait_for_mock_pre_env_exit "${child_pid}" "${child_start}" "${parent_pid}" \
                "${started}" 1 "${control}-released" "${worker_log}" \
                >/dev/null; then
                release_status=0
            else
                release_status=$?
            fi
        fi
        if [[ ${control} == cached-status ]]; then
            # Termination was observed above. Force a missing proc entry while
            # this launching Bash still retains the child's real wait status.
            child_status=0
            wait "${child_pid}" || child_status=$?
            assert_equals 130 "${child_status}" 'initial Bash reap preserves SIGINT status'
            [[ ! -e /proc/${child_pid}/stat ]] || fail 'Reaped control still has a proc entry.'
            read -r started unused </proc/uptime
            # shellcheck disable=SC2310 # A failed observation cannot discard the saved status.
            if wait_for_mock_pre_env_exit "${child_pid}" "${child_start}" "${parent_pid}" \
                "${started}" 1 "${control}" "${worker_log}" \
                >/dev/null; then
                release_status=0
            else
                release_status=$?
            fi
        fi
        if [[ ${control} == expired-before-wait ]]; then
            # A buffered diagnostic failure must not turn expiration into interpreter status 120.
            local lost_status=0
            # shellcheck disable=SC2310 # Confirm the refusal independently of the subsequent harvest.
            wait_for_mock_pre_env_exit --reap "${child_pid}" "${child_start}" "${parent_pid}" \
                0 1 "${control}" /dev/null 2>/dev/full || lost_status=$?
            # The child is already waitable, but the functional permission has expired.
            reap_mock_pre_env_child "${child_pid}" "${child_start}" child_status \
                "${control}" observed_status 0 1 elapsed >"${observer_log}"
            assert_equals 124 "${lost_status}" 'a lost deadline diagnostic must preserve the timeout'
            assert_equals 124 "${observed_status}" 'a late parent wait remains diagnostic'
            assert_equals '' "${elapsed}" 'expired parent publishes no functional duration'
            assert_file_contains "${observer_log}" 'wait_attempted=true wait_role=harvest' \
                'late child status collected only during diagnostic harvesting'
            cat -- "${observer_log}"
        else
            reap_mock_pre_env_child "${child_pid}" "${child_start}" child_status \
                "${control}" observed_status "${started}" 1 elapsed
            ((descriptor_status == 0)) || fail "Pre-env descriptor isolation failed (status ${descriptor_status}, observer ${observed_status}, child ${child_status})."
            if [[ ${control} == identity-rejection* || ${control} == foreign-parent ]]; then
                assert_equals 65 "${expected_observer_status}" 'pre-env observer rejects unauthenticated identity'
                # An invalid time budget also returns 65 before checking the child.
                python3 -I -B - "${observer_log}" "${control}" "${child_pid}" "${child_start}" "${parent_pid}" <<'PY_PRE_ENV_IDENTITY_REFUSAL' || return
import json
import sys

path, scenario, pid, start, parent = sys.argv[1:]
prefix = b"PRE_ENV_DIAGNOSTIC "
try:
    with open(path, "rb") as source:
        reports = [json.loads(line[len(prefix):].decode("utf-8")) for line in source if line.startswith(prefix)]
    if len(reports) != 1:
        raise SystemExit("FAIL: expected one pre-env launch identity refusal.")
    report = reports[0]
    pid, start, parent = map(int, (pid, start, parent))
    if scenario == "foreign-parent":
        parent += 1
    elif scenario in ("identity-rejection", "identity-rejection-130"):
        start += 1
    else:
        print("TEST ERROR: unexpected pre-env identity control.", file=sys.stderr)
        raise SystemExit(2)
    expected = report["expected"]
    observed = report["initial_observation"]
    error = observed["evidence_error"]
    matches = (report["scenario"] == scenario and report["phase"] == "identity-rejected"
               and expected == {"pid": pid, "start": start, "ppid": parent}
               and all(type(value) is int for value in expected.values())
               and type(observed["pid"]) is int and observed["pid"] == pid
               and error["operation"] == "launch_identity" and error["record_issue"] == "identity-rejected")
except (OSError, ValueError, TypeError, KeyError, RecursionError):
    print("TEST ERROR: pre-env launch identity diagnostic unreadable or malformed.", file=sys.stderr)
    raise SystemExit(2)
if not matches:
    raise SystemExit("FAIL: pre-env diagnostic did not confirm this launch identity refusal.")
PY_PRE_ENV_IDENTITY_REFUSAL
                ((capture_status == 0)) || fail 'Pre-env observer could not confirm the child after identity refusal.'
                assert_equals "${pre_env_identity}" "${captured_identity}" 'rejected identity remains alive'
            fi
            assert_equals "${expected_observer_status}" "${observed_status}" \
                "pre-env ${control} final observer verdict"
        fi
        if ((expected_observer_status == 0)); then
            [[ ${first_elapsed} =~ ^[0123456789]+$ ]] || fail 'Observer elapsed time is invalid.'
        else
            assert_equals '' "${first_elapsed}" 'failed observer never publishes a success duration'
        fi
        assert_equals "${expected_status}" "${child_status}" \
            "pre-env observer ${control} retains the real child status"
        if [[ ${control} == identity-rejection-130 ]]; then
            assert_equals 65 "${observed_status}" 'a later 130 preserves the initial refusal'
            assert_equals '' "${elapsed}" 'a refused observation has no success duration'
        fi
        case ${control} in
            identity-rejection | identity-rejection-130 | foreign-parent | cached-status)
                assert_equals 0 "${release_status}" \
                    "pre-env observer ${control} bounded release observation"
                ;;
            *) : ;; # The initial observation and reap are sufficient for other controls.
        esac
    done
}

test_mock_signal_cli_pre_env_registration() {
    local pre_env_proc_fd pre_env_identity pre_env_keeper pre_env_writer pre_env_reader
    local pre_env_address pre_env_elapsed_ns pre_env_launch_budget
    local +x pre_env_ticket
    local cli_engine_pid cli_engine_start_time cli_engine_status continue_marker delay_marker
    local elapsed_milliseconds first_handler_returned_marker mode runtime_signal_log signal_finished_at
    local observed_ms observer_status _ signal_started_at kernel_version signal_send_returned_at
    local parent_pid=${BASHPID}
    local registration_path
    local -a registration_leftovers=()
    local -a session_modes=(false true)

    # Interpose immediately before GNU env restores dispositions. SIGINT sent
    # in this exact post-fork window must remain deferred until the child has
    # published post-env readiness, rather than being lost as an inherited
    # ignored signal and requiring the ten-second KILL escalation.
    printf '%s\n' 'Mock scenario: cli-signal-pre-env-registration'
    kernel_version=$(uname -r)
    printf 'Pre-env environment: kernel=%s bash=%s\n' "${kernel_version}" "${BASH_VERSION}"
    for mode in "${session_modes[@]}"; do
        delay_marker="${TEST_ROOT}/pre-env-${mode}-delayed"
        continue_marker="${TEST_ROOT}/pre-env-${mode}-continue"
        runtime_signal_log="${TEST_ROOT}/pre-env-${mode}.log"

        read -r signal_finished_at _ </proc/uptime
        prepare_mock_pre_env_launch "${signal_finished_at}" 10 || fail 'Pre-env custodian unavailable.'
        run_mock_pre_env_program "${REAL_SETSID}" --wait /usr/bin/env \
            --default-signal=HUP \
            --default-signal=INT \
            --default-signal=TERM \
            -u YTDLP_ARIA2_SKIP_RUNTIME_UPDATE \
            MOCK_ENV_DELAY_MARKER="${delay_marker}" \
            MOCK_ENV_CONTINUE_MARKER="${continue_marker}" \
            MOCK_PRE_ENV_TRACE="${runtime_signal_log%.log}.trace" \
            MOCK_RUNTIME_MANAGER_BLOCK=1 \
            MOCK_RUNTIME_STARTED_MARKER="${TEST_ROOT}/pre-env-${mode}-runtime-started" \
            MOCK_RUNTIME_TERMINATION_MARKER="${TEST_ROOT}/pre-env-${mode}-runtime-terminated" \
            YTDLP_ARIA2_SUPERVISED_SESSION="${mode}" \
            "${MANAGED_ENGINE_UNDER_TEST}" \
            --output-dir "${OUTPUT_DIR}" \
            -- "https://example.com/watch?v=pre-env-${mode}" \
            >"${runtime_signal_log}" 2>&1 &
        cli_engine_pid=$!
        cli_engine_start_time=''
        # shellcheck disable=SC2310 # Failure is explicitly preserved by this predicate.
        capture_mock_pre_env_child cli_engine_start_time "${cli_engine_pid}" \
            || fail "Pre-env ${mode}: unable to authenticate the launched engine."
        wait_for_mock_pre_env_marker "${cli_engine_pid}" "${cli_engine_start_time}" \
            "${delay_marker}" "pre-env ${mode} launch delay" "${runtime_signal_log}"
        read -r signal_finished_at _ </proc/uptime
        printf 'Pre-env mode=%s phase=delay-observed monotonic=%s pid=%s start=%s\n' \
            "${mode}" "${signal_finished_at}" "${cli_engine_pid}" "${cli_engine_start_time}"
        read -r signal_started_at signal_finished_at </proc/uptime
        send_mock_pre_env_signal INT "${cli_engine_pid}" "${cli_engine_start_time}" \
            "${signal_started_at}" 5 "pre-env-${mode}" "${runtime_signal_log}"
        : >"${continue_marker}"
        printf 'Pre-env mode=%s phase=first-int-sent-continue-published monotonic=%s\n' \
            "${mode}" "${signal_started_at}"
        observer_status=0
        # shellcheck disable=SC2310 # Failure is explicitly preserved by this predicate.
        read_mock_pre_env_result elapsed_milliseconds \
            "${cli_engine_pid}" "${cli_engine_start_time}" "${parent_pid}" \
            "${signal_started_at}" 5 "pre-env-${mode}" "${runtime_signal_log}" \
            "${delay_marker}" "${continue_marker}" \
            "${TEST_ROOT}/pre-env-${mode}-runtime-started" \
            "${TEST_ROOT}/pre-env-${mode}-runtime-terminated" || observer_status=$?
        reap_mock_pre_env_child "${cli_engine_pid}" "${cli_engine_start_time}" \
            cli_engine_status "pre-env-${mode}" observer_status "${signal_started_at}" 5 elapsed_milliseconds
        if ((observer_status != 0)); then
            fail "pre-env ${mode} observation failed with status ${observer_status}; child=${cli_engine_status}."
        fi
        assert_equals 130 "${cli_engine_status}" \
            "pre-env ${mode} SIGINT exit status"
        ((pre_env_elapsed_ns < 5000000000)) \
            || fail "Pre-env ${mode} SIGINT handling took ${elapsed_milliseconds}ms."
        assert_no_test_processes \
            "pre-env ${mode} SIGINT left descendants"
        shopt -s nullglob
        registration_leftovers=(
            "${RUNTIME_DIR}/yt-dlp-aria2-downloader-${EUID}"/.worker-pgid.*
            "${RUNTIME_DIR}/yt-dlp-aria2-downloader-${EUID}"/.worker-ready.*
        )
        shopt -u nullglob
        if ((${#registration_leftovers[@]} != 0)); then
            for registration_path in "${registration_leftovers[@]}"; do
                (printf 'Registration file left after pre-env %s SIGINT: %s\n' \
                    "${mode}" "${registration_path}") >&2 || :
            done
            fail "Pre-env ${mode} SIGINT left registration files."
        fi
    done

    # A repeated signal retains the first conventional status but escalates
    # immediately even when the child never reaches env or publishes readiness.
    for mode in "${session_modes[@]}"; do
        delay_marker="${TEST_ROOT}/pre-env-escalate-${mode}-delayed"
        continue_marker="${TEST_ROOT}/pre-env-escalate-${mode}-continue"
        first_handler_returned_marker="${TEST_ROOT}/pre-env-escalate-${mode}-first-handler-returned"
        runtime_signal_log="${TEST_ROOT}/pre-env-escalate-${mode}.log"

        read -r signal_finished_at _ </proc/uptime
        prepare_mock_pre_env_launch "${signal_finished_at}" 10 || fail 'Pre-env custodian unavailable.'
        run_mock_pre_env_program "${REAL_SETSID}" --wait /usr/bin/env \
            --default-signal=HUP \
            --default-signal=INT \
            --default-signal=TERM \
            -u YTDLP_ARIA2_SKIP_RUNTIME_UPDATE \
            MOCK_ENV_DELAY_MARKER="${delay_marker}" \
            MOCK_ENV_CONTINUE_MARKER="${continue_marker}" \
            MOCK_PRE_ENV_TRACE="${runtime_signal_log%.log}.trace" \
            MOCK_DEFERRED_SIGNAL_RETURNED_MARKER="${first_handler_returned_marker}" \
            MOCK_RUNTIME_MANAGER_BLOCK=1 \
            MOCK_RUNTIME_STARTED_MARKER="${TEST_ROOT}/pre-env-escalate-${mode}-runtime-started" \
            MOCK_RUNTIME_TERMINATION_MARKER="${TEST_ROOT}/pre-env-escalate-${mode}-runtime-terminated" \
            YTDLP_ARIA2_SUPERVISED_SESSION="${mode}" \
            "${MANAGED_ENGINE_UNDER_TEST}" \
            --output-dir "${OUTPUT_DIR}" \
            -- "https://example.com/watch?v=pre-env-escalate-${mode}" \
            >"${runtime_signal_log}" 2>&1 &
        cli_engine_pid=$!
        cli_engine_start_time=''
        # shellcheck disable=SC2310 # Failure is explicitly preserved by this predicate.
        capture_mock_pre_env_child cli_engine_start_time "${cli_engine_pid}" \
            || fail "Pre-env ${mode}: unable to authenticate the launched engine."
        wait_for_mock_pre_env_marker "${cli_engine_pid}" "${cli_engine_start_time}" \
            "${delay_marker}" "pre-env escalation ${mode} launch delay" "${runtime_signal_log}"
        read -r signal_finished_at _ </proc/uptime
        printf 'Pre-env mode=%s phase=escalation-delay-observed monotonic=%s pid=%s start=%s\n' \
            "${mode}" "${signal_finished_at}" "${cli_engine_pid}" "${cli_engine_start_time}"
        send_mock_pre_env_signal INT "${cli_engine_pid}" "${cli_engine_start_time}" \
            "${signal_finished_at}" 10 "pre-env-escalate-${mode}" "${runtime_signal_log}"
        # Standard signals can coalesce while pending. Confirm return from the
        # first handler before sending the second INT that requests escalation.
        wait_for_mock_pre_env_marker "${cli_engine_pid}" "${cli_engine_start_time}" \
            "${first_handler_returned_marker}" "pre-env escalation ${mode} first SIGINT handler return" \
            "${runtime_signal_log}"
        assert_file_has_line "${first_handler_returned_marker}" 130 \
            "pre-env escalation ${mode} first SIGINT is deferred"
        printf 'Pre-env mode=%s phase=first-handler-return-observed\n' "${mode}"
        # Measure escalation from its trigger, after the first-handler barrier.
        read -r signal_started_at signal_finished_at </proc/uptime
        send_mock_pre_env_signal INT "${cli_engine_pid}" "${cli_engine_start_time}" \
            "${signal_started_at}" 2 "pre-env-escalate-${mode}" "${runtime_signal_log}"
        # Sample the clock after the sender returns. Only the trap can confirm delivery.
        read -r signal_send_returned_at _ </proc/uptime || signal_send_returned_at=unavailable
        observed_ms=''
        observer_status=0
        # shellcheck disable=SC2310 # Failure is explicitly preserved by this predicate.
        read_mock_pre_env_result observed_ms \
            "${cli_engine_pid}" "${cli_engine_start_time}" "${parent_pid}" \
            "${signal_started_at}" 2 "pre-env-escalate-${mode}" "${runtime_signal_log}" \
            "${delay_marker}" "${continue_marker}" \
            "${TEST_ROOT}/pre-env-escalate-${mode}-runtime-started" \
            "${TEST_ROOT}/pre-env-escalate-${mode}-runtime-terminated" \
            "${first_handler_returned_marker}" || observer_status=$?
        reap_mock_pre_env_child "${cli_engine_pid}" "${cli_engine_start_time}" \
            cli_engine_status "pre-env-escalate-${mode}" observer_status "${signal_started_at}" 2 elapsed_milliseconds
        # Report only after the final timing check, without affecting its verdict.
        (printf 'Pre-env escalation %s start_s=%s observed_ms=%s total_ms=%s sender_return_s=%s\n' \
            "${mode}" "${signal_started_at}" "${observed_ms:-unavailable}" \
            "${elapsed_milliseconds:-unavailable}" "${signal_send_returned_at}") 2>/dev/null || :
        if ((observer_status != 0)); then
            fail "pre-env-escalate ${mode} observation failed with status ${observer_status}; child=${cli_engine_status}."
        fi
        assert_equals 130 "${cli_engine_status}" \
            "pre-env escalation ${mode} preserves first SIGINT status"
        ((pre_env_elapsed_ns < 2000000000)) \
            || fail "Pre-env escalation ${mode} took ${elapsed_milliseconds}ms."
        assert_file_contains "${runtime_signal_log%.log}.trace" \
            "phase=escalated-INT parent=${cli_engine_pid} active=true deferred=INT deferred_status=130 escalation=true " \
            "pre-env escalation ${mode} handled the repeated INT"
        shopt -s nullglob
        registration_leftovers=(
            "${RUNTIME_DIR}/yt-dlp-aria2-downloader-${EUID}"/.worker-pgid.*
            "${RUNTIME_DIR}/yt-dlp-aria2-downloader-${EUID}"/.worker-ready.*
        )
        shopt -u nullglob
        if ((${#registration_leftovers[@]} != 0)); then
            for registration_path in "${registration_leftovers[@]}"; do
                (printf 'Registration file left after pre-env escalation %s: %s\n' \
                    "${mode}" "${registration_path}") >&2 || :
            done
            fail "Pre-env escalation ${mode} left registration files."
        fi
        assert_no_test_processes \
            "pre-env escalation ${mode} left descendants"
    done
}

test_mock_signal_registration_handoff() {
    local source_copy="${TEST_ROOT}/download-video-registration-handoff.sh"
    local handoff_status=0 handoff_evidence=''
    local late_first_status=0

    write_mock_signal_functions download-video.sh >"${source_copy}"
    chmod 0600 -- "${source_copy}"
    printf '%s\n' 'Mock scenario: cli-signal-registration-handoff'
    # The DEBUG trap injects TERM after the critical-section flag is cleared.
    # HUP must already own the requested status at that exact handoff boundary.
    # shellcheck disable=SC2016 # Variables belong to the intentionally nested shell.
    handoff_evidence=$(
        bash -c '
        set -euo pipefail
        set -T
        source "$1"
        begin_signal_registration
        request_shutdown HUP 129

        inject_second_signal() {
            if [[ ${SIGNAL_REGISTRATION_ACTIVE} == false &&
                ${BASH_COMMAND} == "REGISTRATION_ESCALATION_REQUESTED=false" ]]; then
                trap - DEBUG
                set -- TERM 143
                printf "%s %s %s %s\n" "${DEFERRED_SIGNAL_NAME}" "${DEFERRED_SIGNAL_STATUS}" "$@"
                request_shutdown "$@"
                # With no worker, the handler exits with the first request.
                exit 70
            fi
        }

        trap inject_second_signal DEBUG
        finish_signal_registration
    ' bash "${source_copy}"
    ) || handoff_status=$?
    assert_equals 129 "${handoff_status}" \
        'registration handoff preserves the first HUP status'
    assert_equals 'HUP 129 TERM 143' "${handoff_evidence}" \
        'registration handoff observes the deferred HUP and the second TERM request'

    # Inject the first signal after finish_signal_registration has initialized
    # its local state but immediately before it closes the registration flag.
    # A stale early copy must not erase this late arrival.
    # shellcheck disable=SC2016 # Variables belong to the intentionally nested shell.
    bash -c '
        set -euo pipefail
        set -T
        source "$1"
        begin_signal_registration

        inject_late_first_signal() {
            if [[ ${BASH_COMMAND} == "SIGNAL_REGISTRATION_ACTIVE=false" ]]; then
                trap - DEBUG
                request_shutdown HUP 129
            fi
        }

        trap inject_late_first_signal DEBUG
        finish_signal_registration
    ' bash "${source_copy}" || late_first_status=$?
    assert_equals 129 "${late_first_status}" \
        'registration handoff preserves a late first HUP status'

    # Opening the barrier must not clear an escalation already requested after
    # the active flag became visible.
    # shellcheck disable=SC2016 # Variables belong to the intentionally nested shell.
    assert_status 0 'registration opening preserves immediate escalation' \
        bash -c '
            set -euo pipefail
            set -T
            source "$1"
            injected=false

            inject_opening_signals() {
                if [[ ${SIGNAL_REGISTRATION_ACTIVE} == true &&
                    ${injected} == false ]]; then
                    injected=true
                    trap - DEBUG
                    request_shutdown HUP 129
                    request_shutdown TERM 143
                fi
            }

            trap inject_opening_signals DEBUG
            begin_signal_registration
            trap - DEBUG
            [[ ${DEFERRED_SIGNAL_STATUS} == 129 &&
                ${REGISTRATION_ESCALATION_REQUESTED} == true ]]
        ' bash "${source_copy}"

    # Whether TERM arrives at the last poll or during the handoff, the
    # worker still needs HUP if the attempt to force a stop fails.
    # shellcheck disable=SC2016 # Variables belong to the intentionally nested shell.
    assert_status 0 'a repeated request sees the newly registered worker' \
        bash -c '
            set -euo pipefail
            set -T
            source "$1"
            signal_download_worker() { sent+=("$1"); }
            for boundary in poll handoff; do
                sent=()
                begin_signal_registration
                request_shutdown HUP 129
                DOWNLOAD_WORKER_PID=$BASHPID
                if [[ $boundary == poll ]]; then
                    request_shutdown TERM 143
                    [[ ${sent[*]} == KILL ]] || exit 1
                else
                    trap "$2" DEBUG
                fi
                finish_signal_registration
                trap - DEBUG
                [[ ${sent[*]} == "KILL HUP" && $REQUESTED_EXIT_STATUS == 129 &&
                    -z $DEFERRED_SIGNAL_STATUS && -z $DEFERRED_SIGNAL_NAME ]] || exit 1
                DOWNLOAD_WORKER_PID=""
                SHUTDOWN_REQUESTED=false
                REQUESTED_EXIT_STATUS=""
            done
        ' bash "${source_copy}" '
            if [[ ${BASH_COMMAND} == deferred_status=* ]]; then
                trap - DEBUG
                request_shutdown TERM 143
            fi
        '

    # Inject in the handler's own frame. A DEBUG helper function would add
    # a caller between the first request and the simulated second trap.
    # shellcheck disable=SC2016 # Variables belong to the intentionally nested shell.
    assert_status 0 'a nested signal escalates without replacing the first request' \
        bash -c '
            set -euo pipefail
            set -T
            source "$1"
            signal_download_worker() { sent+=("$1"); }
            DOWNLOAD_WORKER_PID=$BASHPID
            for field in DEFERRED_SIGNAL_STATUS DEFERRED_SIGNAL_NAME SHUTDOWN_REQUESTED; do
                sent=()
                begin_signal_registration
                if [[ $field == SHUTDOWN_REQUESTED ]]; then
                    finish_signal_registration
                fi
                trap "$2" DEBUG
                request_shutdown HUP 129
                trap - DEBUG
                if [[ $field != SHUTDOWN_REQUESTED ]]; then
                    [[ $REGISTRATION_ESCALATION_REQUESTED == true ]] || exit 1
                    finish_signal_registration
                fi
                [[ $REQUESTED_EXIT_STATUS == 129 && ${sent[*]} == "KILL HUP" ]] || exit 1
                SHUTDOWN_REQUESTED=false
                REQUESTED_EXIT_STATUS=""
            done
        ' bash "${source_copy}" '
            if [[ ${BASH_COMMAND} == "${field}="* ]]; then
                trap - DEBUG
                [[ $field != DEFERRED_SIGNAL_NAME || $DEFERRED_SIGNAL_STATUS == 129 ]] || exit 1
                request_shutdown TERM 143
            fi
        '
}

test_mock_signal_cli_foreground_group_registration() {
    local continue_marker engine_pid engine_status index signal_log signal_name
    local elapsed_milliseconds engine_start_time first_handler_returned_marker
    local signal_started_at signal_finished_at
    local marker_pgid marker_pid marker_sid started_marker termination_marker
    local process_fields worker_identity worker_pid
    local worker_parent worker_pgid worker_sid
    local -a signal_names=(HUP INT TERM)
    local -a signal_statuses=(129 130 143)

    # The autonomous engine and the command session deliberately occupy
    # different process groups. Block the command after setsid but before PGID
    # publication, then signal the complete outer foreground group.
    printf '%s\n' 'Mock scenario: cli-signal-foreground-group-registration'
    for index in "${!signal_names[@]}"; do
        signal_name=${signal_names[index]}
        started_marker="${TEST_ROOT}/group-registration-${signal_name}-started"
        continue_marker="${TEST_ROOT}/group-registration-${signal_name}-continue"
        termination_marker="${TEST_ROOT}/group-registration-${signal_name}-terminated"
        worker_identity="${TEST_ROOT}/group-registration-${signal_name}-worker"
        signal_log="${TEST_ROOT}/group-registration-${signal_name}.log"
        prepare_argument_log "group-registration-${signal_name}"

        "${REAL_SETSID}" --wait env \
            --default-signal=HUP \
            --default-signal=INT \
            --default-signal=TERM \
            MOCK_DELAY_PGID_PUBLISH=1 \
            MOCK_PGID_DELAY_STARTED_MARKER="${started_marker}" \
            MOCK_PGID_DELAY_CONTINUE_MARKER="${continue_marker}" \
            MOCK_PGID_DELAY_TERMINATION_MARKER="${termination_marker}" \
            MOCK_WORKER_IDENTITY="${worker_identity}" \
            "${MANAGED_ENGINE_UNDER_TEST}" \
            --output-dir "${OUTPUT_DIR}" \
            -- "https://example.com/watch?v=group-registration-${signal_name}" \
            >"${signal_log}" 2>&1 &
        engine_pid=$!
        wait_for_file "${started_marker}" 10 \
            "foreground-group ${signal_name} registration barrier"
        IFS= read -r marker_pid <"${started_marker}" \
            || fail "Cannot read the foreground-group ${signal_name} marker PID."
        [[ ${marker_pid} =~ ^[1-9][0-9]*$ ]] \
            || fail "Invalid foreground-group marker PID: ${marker_pid}"
        process_fields=$(ps -o pgid=,sid= -p "${marker_pid}") \
            || fail "Unable to inspect foreground-group marker ${marker_pid}."
        read -r marker_pgid marker_sid <<<"${process_fields}"
        assert_equals "${marker_pgid}" "${marker_sid}" \
            "foreground-group ${signal_name} marker stays in the worker session"
        worker_pid=${marker_sid}
        process_fields=$(ps -o ppid=,pgid=,sid= -p "${worker_pid}") \
            || fail "Unable to inspect foreground-group worker ${worker_pid}."
        read -r worker_parent worker_pgid worker_sid <<<"${process_fields}"
        assert_equals "${engine_pid}" "${worker_parent}" \
            "foreground-group ${signal_name} worker remains a direct child"
        assert_equals "${worker_pid}" "${worker_pgid}" \
            "foreground-group ${signal_name} worker PID equals PGID"
        assert_equals "${worker_pid}" "${worker_sid}" \
            "foreground-group ${signal_name} worker PID equals SID"

        kill "-${signal_name}" -- "-${engine_pid}"
        : >"${continue_marker}"
        engine_status=0
        wait "${engine_pid}" || engine_status=$?
        assert_equals "${signal_statuses[index]}" "${engine_status}" \
            "foreground-group ${signal_name} preserves requested status"
        assert_no_test_processes \
            "foreground-group ${signal_name} left descendants"
    done

    # A repeated request escalates immediately while retaining the first
    # conventional status, even before the PGID marker is published.
    started_marker="${TEST_ROOT}/group-registration-repeat-started"
    termination_marker="${TEST_ROOT}/group-registration-repeat-terminated"
    worker_identity="${TEST_ROOT}/group-registration-repeat-worker"
    signal_log="${TEST_ROOT}/group-registration-repeat.log"
    first_handler_returned_marker="${TEST_ROOT}/group-registration-repeat-deferred"
    prepare_argument_log 'group-registration-repeat'
    "${REAL_SETSID}" --wait env \
        --default-signal=HUP \
        --default-signal=INT \
        --default-signal=TERM \
        MOCK_DELAY_PGID_PUBLISH=1 \
        MOCK_PGID_DELAY_CONTINUE_MARKER="${TEST_ROOT}/group-registration-repeat-withheld" \
        MOCK_DEFERRED_SIGNAL_RETURNED_MARKER="${first_handler_returned_marker}" \
        MOCK_PRE_ENV_TRACE="${signal_log}.trace" \
        MOCK_PGID_DELAY_STARTED_MARKER="${started_marker}" \
        MOCK_PGID_DELAY_TERMINATION_MARKER="${termination_marker}" \
        MOCK_WORKER_IDENTITY="${worker_identity}" \
        "${MANAGED_ENGINE_UNDER_TEST}" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://example.com/watch?v=group-registration-repeat' \
        >"${signal_log}" 2>&1 &
    engine_pid=$!
    wait_for_file "${started_marker}" 10 \
        'foreground-group repeated-signal registration barrier'
    # shellcheck disable=SC2310 # Convert an unavailable identity to a fixture failure.
    read_mock_process_start_time engine_start_time "${engine_pid}" \
        || fail 'Cannot authenticate the foreground-group engine.'
    kill -HUP -- "-${engine_pid}"
    wait_for_file "${first_handler_returned_marker}" 5 \
        'foreground-group first handler return'
    assert_file_has_line "${first_handler_returned_marker}" 129 \
        'foreground-group HUP is deferred'
    signal_started_at=$(test_runner_now_ms)
    kill -TERM -- "-${engine_pid}"
    wait_for_mock_process_to_stop "${engine_pid}" "${engine_start_time}" 7 \
        'foreground-group escalation did not stop the engine'
    engine_status=0
    wait "${engine_pid}" || engine_status=$?
    signal_finished_at=$(test_runner_now_ms)
    assert_equals 129 "${engine_status}" \
        'foreground-group escalation preserves first HUP status'
    assert_file_contains "${signal_log}.trace" \
        "parent=${engine_pid} active=true deferred=HUP deferred_status=129 escalation=true " \
        'foreground-group second request reached the active registration'
    [[ ${signal_started_at} =~ ^[0123456789]{1,18}$ &&
        ${signal_finished_at} =~ ^[0123456789]{1,18}$ ]] \
        || fail 'Invalid foreground-group escalation clock.'
    elapsed_milliseconds=$((10#${signal_finished_at} - 10#${signal_started_at}))
    ((elapsed_milliseconds >= 0 && elapsed_milliseconds < 5000)) \
        || fail "Foreground-group escalation took ${elapsed_milliseconds}ms."
    # Do not release the blocked publication helper: the repeated signal must
    # discover PID=PGID and kill the complete no-fork session by itself.
    assert_no_test_processes \
        'foreground-group repeated signals left descendants'
}

test_mock_signal_cli_pgid_discovery_race() {
    local cli_source_copy="${TEST_ROOT}/download-video-pgid-race-source-only.sh"
    local race_identity="${TEST_ROOT}/cli-pgid-discovery-race-child"
    local race_log="${TEST_ROOT}/cli-pgid-discovery-race.log"
    local race_status=0

    # Force TERM after the child has published its PGID but before the caller
    # accepts it. util-linux setsid then reports raw status 15; the engine must
    # retain the conventional requested status 143.
    write_mock_signal_functions download-video.sh >"${cli_source_copy}"
    chmod 0600 -- "${cli_source_copy}"
    printf '%s\n' 'Mock scenario: cli-signal-pgid-discovery-race'
    # shellcheck disable=SC2016 # Variables belong to the intentionally nested shell.
    timeout --signal=TERM --kill-after=2s 8s \
        env MOCK_CLI_SOURCE_COPY="${cli_source_copy}" \
        MOCK_WORKER_IDENTITY="${race_identity}" \
        MOCK_PRIVATE_ARIA2_HELPER="${PROJECT_DIR}/src/private-aria2-plan.py" \
        bash -c '
            set -euo pipefail
            source "${MOCK_CLI_SOURCE_COPY}"
            readonly PRIVATE_ARIA2_HELPER=${MOCK_PRIVATE_ARIA2_HELPER}
            trap cleanup EXIT
            resolve_lock_root
            wait_for_download_registration() {
                [[ $# == 1 && $1 == pgid ]] || exit 92
                local attempt
                for ((attempt = 0; attempt < 100; attempt++)); do
                    if recover_download_pgid; then
                        request_shutdown TERM 143
                        return 0
                    fi
                    sleep 0.01
                done
                return 1
            }
            # shellcheck disable=SC2016
            run_supervised_command \
                bash -c '\''exec -a "$1" sleep 30'\'' bash \
                "${MOCK_WORKER_IDENTITY}"
            exit "${DOWNLOAD_STATUS}"
        ' >"${race_log}" 2>&1 || race_status=$?
    assert_equals 143 "${race_status}" \
        'CLI PGID-discovery TERM preserves requested status'
    assert_no_test_processes \
        'CLI PGID-discovery TERM left descendants'
}

test_mock_signal_cli_ffmpeg() {
    local ffmpeg_engine_pid ffmpeg_engine_status ffmpeg_signal_log
    local ffmpeg_started_marker ffmpeg_termination_marker

    # A signal sent only to the CLI wrapper during the custom HLS FFmpeg remux must
    # reach FFmpeg and preserve the requested shell exit status.
    ffmpeg_started_marker="${TEST_ROOT}/ffmpeg-worker-started"
    ffmpeg_termination_marker="${TEST_ROOT}/ffmpeg-worker-terminated"
    ffmpeg_signal_log="${TEST_ROOT}/ffmpeg-signal.log"
    prepare_argument_log 'cli-ffmpeg-signal-forwarding'
    mkdir -- "${TEST_ROOT}/cli-ffmpeg-output"
    env MOCK_LONG_FFMPEG=1 \
        MOCK_FFMPEG_STARTED_MARKER="${ffmpeg_started_marker}" \
        MOCK_FFMPEG_TERMINATION_MARKER="${ffmpeg_termination_marker}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${TEST_ROOT}/cli-ffmpeg-output" --mode video \
        --youtube-hls-firefox \
        -- 'https://www.youtube.com/watch?v=cli-ffmpeg-signal' \
        >"${ffmpeg_signal_log}" 2>&1 &
    ffmpeg_engine_pid=$!
    wait_for_file "${ffmpeg_started_marker}" 15 'CLI FFmpeg worker startup'
    kill -TERM -- "${ffmpeg_engine_pid}"
    ffmpeg_engine_status=0
    wait "${ffmpeg_engine_pid}" || ffmpeg_engine_status=$?
    assert_equals '143' "${ffmpeg_engine_status}" 'CLI FFmpeg TERM exit status'
    wait_for_file "${ffmpeg_termination_marker}" 10 'CLI FFmpeg receives TERM'
    assert_no_test_processes 'CLI FFmpeg signal forwarding left worker processes'
    assert_mock_term_receipt "${ffmpeg_termination_marker}" 'CLI FFmpeg worker'
}

test_mock_signal_gui_session() {
    local single_session_calls single_session_log

    # The GUI owns exactly one setsid session; the engine must reuse it.
    single_session_log="${TEST_ROOT}/single-session-setsid.log"
    : >"${single_session_log}"
    prepare_argument_log 'single-session-gui'
    assert_status 0 'GUI and engine use one shared process session' \
        env MOCK_SETSID_LOG="${single_session_log}" \
        "${GUI_UNDER_TEST}"
    single_session_calls=$(wc -l <"${single_session_log}")
    assert_equals '1' "${single_session_calls}" \
        'one setsid invocation per GUI download'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
}

# Blocking doubles emit one signal name without a line terminator.
assert_mock_term_receipt() {
    (($# == 2)) || test_error "assert_mock_term_receipt requires 2 arguments; got $#."
    local receipt=$1 label=$2
    local -a stage_status=()
    local -
    set -o pipefail

    # A bare dash is a filename here, while cmp reserves it for its stream.
    [[ ${receipt} != - ]] || receipt=./-
    [[ -f ${receipt} ]] || test_error "${label}: no regular mock termination receipt."
    if printf '%s' TERM | cmp -s -- - "${receipt}"; then
        return 0
    else
        stage_status=("${PIPESTATUS[@]}")
    fi
    if ((stage_status[0] != 0 || stage_status[1] != 1)); then
        test_error "${label}: unable to compare mock termination receipt (printf ${stage_status[0]}, cmp ${stage_status[1]})."
    fi
    fail "${label}: incorrect mock termination receipt."
}

test_mock_signal_gui_blocked_entry() {
    local controller_pid elapsed_milliseconds gui_pid gui_status signal_finished_at
    local signal_log signal_pid_file signal_started_at signal_tmpdir
    local zenity_started_marker zenity_termination_marker

    # Regression guard: a signal sent only to the GUI while the entry dialog is
    # blocked must interrupt Bash's explicit wait and reap Zenity immediately.
    signal_tmpdir="${TEST_ROOT}/entry-signal-tmp"
    signal_pid_file="${TEST_ROOT}/entry-signal-gui.pid"
    signal_log="${TEST_ROOT}/entry-signal.log"
    zenity_started_marker="${TEST_ROOT}/entry-zenity-started"
    zenity_termination_marker="${TEST_ROOT}/entry-zenity-terminated"
    mkdir -p -- "${signal_tmpdir}"
    rm -f -- "${signal_pid_file}" "${signal_log}" \
        "${zenity_started_marker}" "${zenity_termination_marker}"
    prepare_argument_log 'gui-signal-blocked-entry'

    timeout --signal=TERM --kill-after=2s 8s \
        env TMPDIR="${signal_tmpdir}" \
        MOCK_GUI_SIGNAL_PID_FILE="${signal_pid_file}" \
        MOCK_ZENITY_BLOCK_MODE=entry \
        MOCK_ZENITY_STARTED_MARKER="${zenity_started_marker}" \
        MOCK_ZENITY_TERMINATION_MARKER="${zenity_termination_marker}" \
        "${GUI_SIGNAL_UNDER_TEST}" >"${signal_log}" 2>&1 &
    controller_pid=$!
    wait_for_file "${signal_pid_file}" 5 'blocked-entry GUI PID publication'
    wait_for_file "${zenity_started_marker}" 5 'blocked-entry Zenity startup'
    IFS= read -r gui_pid <"${signal_pid_file}"
    [[ ${gui_pid} =~ ^[1-9][0-9]*$ ]] \
        || fail "Invalid blocked-entry GUI PID: ${gui_pid}"

    signal_started_at=$(test_runner_now_ms)
    kill -TERM -- "${gui_pid}"
    gui_status=0
    wait "${controller_pid}" || gui_status=$?
    signal_finished_at=$(test_runner_now_ms)
    elapsed_milliseconds=$((signal_finished_at - signal_started_at))
    assert_equals '143' "${gui_status}" 'blocked-entry GUI TERM status'
    ((elapsed_milliseconds < 5000)) \
        || fail "Blocked-entry TERM handling took ${elapsed_milliseconds}ms."
    wait_for_file "${zenity_termination_marker}" 5 \
        'blocked-entry Zenity receives TERM'
    assert_mock_term_receipt "${zenity_termination_marker}" \
        'blocked-entry Zenity termination signal'
    assert_directory_empty "${signal_tmpdir}" \
        'blocked-entry cleanup left private temporary state'
    assert_no_test_processes 'blocked-entry TERM left GUI descendants'
}

test_mock_signal_gui_zenity_diagnostic_cleanup() {
    local controller_pid diagnostic_mode gui_pid gui_status signal_log
    local signal_pid_file signal_tmpdir zenity_started_marker
    local zenity_termination_marker
    local -a diagnostic_modes=(question text-info)

    # A Zenity failure owns a private diagnostic until the error question and,
    # when selected, its viewer have both finished. TERM at either boundary
    # must remove that diagnostic through the normal GUI cleanup trap.
    for diagnostic_mode in "${diagnostic_modes[@]}"; do
        signal_tmpdir="${TEST_ROOT}/zenity-diagnostic-signal-${diagnostic_mode}"
        signal_pid_file="${TEST_ROOT}/zenity-diagnostic-signal-${diagnostic_mode}.pid"
        signal_log="${TEST_ROOT}/zenity-diagnostic-signal-${diagnostic_mode}.log"
        zenity_started_marker="${TEST_ROOT}/zenity-diagnostic-${diagnostic_mode}-started"
        zenity_termination_marker="${TEST_ROOT}/zenity-diagnostic-${diagnostic_mode}-terminated"
        mkdir -p -- "${signal_tmpdir}"
        rm -f -- "${signal_pid_file}" "${signal_log}" \
            "${zenity_started_marker}" "${zenity_termination_marker}"
        prepare_argument_log \
            "gui-signal-zenity-diagnostic-${diagnostic_mode}"

        timeout --signal=TERM --kill-after=2s 8s \
            env TMPDIR="${signal_tmpdir}" \
            MOCK_GUI_SIGNAL_PID_FILE="${signal_pid_file}" \
            MOCK_ZENITY_ENTRY_STATUS=42 \
            MOCK_ZENITY_ENTRY_ERROR='entry failed for https://secret.example/token' \
            MOCK_QUESTION_STATUS=0 \
            MOCK_ZENITY_BLOCK_MODE="${diagnostic_mode}" \
            MOCK_ZENITY_STARTED_MARKER="${zenity_started_marker}" \
            MOCK_ZENITY_TERMINATION_MARKER="${zenity_termination_marker}" \
            "${GUI_SIGNAL_UNDER_TEST}" >"${signal_log}" 2>&1 &
        controller_pid=$!
        wait_for_file "${signal_pid_file}" 5 \
            "Zenity diagnostic ${diagnostic_mode} GUI PID publication"
        wait_for_file "${zenity_started_marker}" 5 \
            "Zenity diagnostic ${diagnostic_mode} dialog startup"
        IFS= read -r gui_pid <"${signal_pid_file}"
        [[ ${gui_pid} =~ ^[1-9][0-9]*$ ]] \
            || fail "Invalid Zenity diagnostic GUI PID: ${gui_pid}"

        kill -TERM -- "${gui_pid}"
        gui_status=0
        wait "${controller_pid}" || gui_status=$?
        assert_equals 143 "${gui_status}" \
            "Zenity diagnostic ${diagnostic_mode} TERM status"
        wait_for_file "${zenity_termination_marker}" 5 \
            "Zenity diagnostic ${diagnostic_mode} receives TERM"
        assert_mock_term_receipt "${zenity_termination_marker}" \
            "Zenity diagnostic ${diagnostic_mode} termination signal"
        assert_directory_empty "${signal_tmpdir}" \
            "Zenity diagnostic ${diagnostic_mode} cleanup left temporary state"
        assert_no_test_processes \
            "Zenity diagnostic ${diagnostic_mode} TERM left descendants"
    done
}

test_mock_signal_gui_worker_registration() {
    local elapsed_milliseconds gui_status
    local gui_source_copy launched_worker_pid signal_finished_at signal_log
    local signal_started_at
    local worker_deferred_status_marker worker_identity
    local worker_launch_state_marker worker_registration_marker

    # Use the production functions in the exact vulnerable order: create an
    # asynchronous child, handle TERM, then record $! and finish registration.
    # The source-order assertion separately binds this contract to the real
    # start_download_worker implementation.
    signal_log="${TEST_ROOT}/worker-registration-signal.log"
    gui_source_copy="${TEST_ROOT}/download-video-gui-source-only.sh"
    worker_launch_state_marker="${TEST_ROOT}/worker-launch-state"
    worker_deferred_status_marker="${TEST_ROOT}/worker-deferred-status"
    worker_identity="${TEST_ROOT}/worker-pre-registration-child"
    worker_registration_marker="${TEST_ROOT}/worker-pre-registration.pid"
    rm -f -- "${signal_log}" "${worker_deferred_status_marker}" \
        "${worker_launch_state_marker}" "${worker_registration_marker}"
    write_mock_signal_functions download-video-gui.sh >"${gui_source_copy}"
    chmod 0600 -- "${gui_source_copy}"
    printf '%s\n' 'Mock scenario: gui-signal-worker-registration'

    signal_started_at=$(test_runner_now_ms)
    gui_status=0
    timeout --signal=TERM --kill-after=2s 8s \
        env MOCK_GUI_SOURCE_COPY="${gui_source_copy}" \
        MOCK_WORKER_DEFERRED_STATUS_MARKER="${worker_deferred_status_marker}" \
        MOCK_WORKER_IDENTITY="${worker_identity}" \
        MOCK_WORKER_LAUNCH_STATE_MARKER="${worker_launch_state_marker}" \
        MOCK_WORKER_PRE_REGISTRATION_MARKER="${worker_registration_marker}" \
        "${GUI_SIGNAL_REGISTRATION_UNDER_TEST}" >"${signal_log}" 2>&1 \
        || gui_status=$?
    signal_finished_at=$(test_runner_now_ms)
    elapsed_milliseconds=$((signal_finished_at - signal_started_at))
    assert_equals 143 "${gui_status}" \
        'worker pre-registration TERM is deferred and reaped'
    ((elapsed_milliseconds < 5000)) \
        || fail "Worker pre-registration TERM handling took ${elapsed_milliseconds}ms."
    assert_file_has_line "${worker_launch_state_marker}" true \
        'worker launch occurs inside signal-registration critical section'
    assert_file_has_line "${worker_deferred_status_marker}" 143 \
        'worker pre-registration handler defers TERM'
    IFS= read -r launched_worker_pid <"${worker_registration_marker}"
    [[ ${launched_worker_pid} =~ ^[1-9][0-9]*$ ]] \
        || fail "Invalid pre-registration worker PID: ${launched_worker_pid}"
    assert_no_test_processes \
        'worker pre-registration TERM left GUI descendants'
}

test_mock_signal_gui_group_identity_after_leader_exit() {
    local child_ready_marker="${TEST_ROOT}/gui-group-child-ready"
    local gui_source_copy="${TEST_ROOT}/download-video-gui-group-source-only.sh"
    local leader_release_marker="${TEST_ROOT}/gui-group-leader-release"
    local signal_log="${TEST_ROOT}/gui-group-descendant-signal.log"
    local termination_marker="${TEST_ROOT}/gui-group-descendant-terminated"
    local worker_identity="${TEST_ROOT}/gui-group-descendant"

    # Regression guard: after Bash reaps the original session leader, one
    # inherited-token descendant must keep the group authenticated for TERM and
    # bounded reaping without granting authority to a recycled numeric PGID.
    rm -f -- \
        "${child_ready_marker}" \
        "${leader_release_marker}" \
        "${signal_log}" \
        "${termination_marker}"
    write_mock_signal_functions download-video-gui.sh >"${gui_source_copy}"
    chmod 0600 -- "${gui_source_copy}"
    printf '%s\n' 'Mock scenario: gui-group-identity-after-leader-exit'

    assert_status 0 \
        'token-authenticated descendants retain worker-group authority' \
        timeout --signal=TERM --kill-after=2s 8s \
        env MOCK_GUI_SOURCE_COPY="${gui_source_copy}" \
        MOCK_GROUP_CHILD_UNDER_TEST="${GUI_GROUP_CHILD_UNDER_TEST}" \
        MOCK_GROUP_CHILD_READY_MARKER="${child_ready_marker}" \
        MOCK_GROUP_LEADER_RELEASE_MARKER="${leader_release_marker}" \
        MOCK_GROUP_TERMINATION_MARKER="${termination_marker}" \
        MOCK_WORKER_IDENTITY="${worker_identity}" \
        "${GUI_GROUP_DESCENDANT_UNDER_TEST}"
    wait_for_file "${termination_marker}" 5 \
        'authenticated descendant receives TERM after leader exit'
    assert_file_has_line "${termination_marker}" TERM \
        'descendant termination signal after leader exit'
    assert_no_test_processes \
        'leader-exit group authentication left GUI descendants'
}

test_mock_signal_gui_untrusted_group_presence() {
    printf '%s\n' 'Mock scenario: gui-untrusted-group-presence'
    python3 -I -B - "${PROJECT_DIR}/src/download-video-gui.sh" "${TEST_ROOT}" <<'PY_GUI_UNTRUSTED_GROUP'
import ctypes
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(36, 1, 0, 0, 0) != 0:
    raise OSError(ctypes.get_errno(), "unable to adopt orphaned fixture processes")
signal.signal(signal.SIGCHLD, signal.SIG_DFL)
gui = Path(sys.argv[1])
source = gui.read_text(encoding="utf-8").rsplit('\nmain "$@"', 1)[0] + "\n" + gui.with_name(
    "private-process-signals.sh").read_text(encoding="utf-8")
marker = Path(sys.argv[2]) / "gui-untrusted-group-child.pid"
# This interpreter is exec'd by env -u. Read its initial environment before
# publishing; both sides of the subsequent exec are therefore unmarked.
descendant_program = r"""
import os
from pathlib import Path
import sys

def environment_bounds():
    # The last closing parenthesis ends comm; the remaining fields start at 3.
    _, separator, tail = Path("/proc/self/stat").read_bytes().rpartition(b") ")
    bounds = tail.split()[47:49]
    if not separator or len(bounds) != 2 or not all(field.isdigit() for field in bounds):
        raise ValueError
    start, end = map(int, bounds)
    if not 0 < start < end or end - start > 8 * 1024 * 1024:
        raise ValueError
    return start, end

try:
    start, end = environment_bounds()
    expected_size = end - start
    with Path("/proc/self/environ").open("rb") as stream:
        data = stream.read(expected_size + 1)
    if environment_bounds() != (start, end) or len(data) != expected_size:
        raise ValueError
except (OSError, ValueError):
    sys.exit("could not verify the complete initial environment")

environment = data.split(b"\0")
if not any(environment) or any(e.startswith(b"YTDLP_ARIA2_GUI_WORKER_TOKEN=") for e in environment):
    sys.exit("could not confirm an unmarked descendant")
marker = Path(sys.argv[1])
pending = marker.with_suffix(".pending")
pending.write_text(f"{os.getpid()}\n", encoding="ascii")
pending.replace(marker)
os.execlp("sleep", "sleep", "30")
"""
program = source + r'''
marker=$1
WORKER_IDENTITY_TOKEN='fixture-private-token'
/usr/bin/setsid env YTDLP_ARIA2_GUI_WORKER_TOKEN="${WORKER_IDENTITY_TOKEN}" \
    bash -c 'env -u YTDLP_ARIA2_GUI_WORKER_TOKEN python3 -I -B -c "$2" "$1" >/dev/null 2>&1 & wait' \
    bash "${marker}" "$2" &
WORKER_PID=$!
for _attempt in {1..100}; do
    [[ -s ${marker} ]] && break
    sleep 0.01
done
[[ -s ${marker} ]] || exit 70
process_is_direct_child_of "${WORKER_PID}" "${BASHPID}" WORKER_PID_START_TIME false
WORKER_PGID=${WORKER_PID}
process_is_session_group_leader "${WORKER_PID}" "${BASHPID}" WORKER_PGID_START_TIME false
original_pgid=${WORKER_PGID}
IFS= read -r descendant <"${marker}"
[[ ${descendant} =~ ^[1-9][0-9]*$ ]] || exit 70
# Pin the signal target and validate the published child before removing the leader.
python3 -I -B - "${WORKER_PID}" "${WORKER_PGID_START_TIME}" "${descendant}" <<'PY_GROUP_READY'
import os
from pathlib import Path
import signal
import sys

leader, start, child = map(int, sys.argv[1:])
fd = os.pidfd_open(leader)
try:
    def fields(pid):
        return Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()

    parent = fields(leader)
    if (parent[0] in (b"Z", b"X") or int(parent[19]) != start or
            list(map(int, parent[1:4])) != [os.getppid(), leader, leader]):
        sys.exit("registered leader identity changed")
    row = fields(child)
    if row[0] in (b"Z", b"X") or list(map(int, row[1:4])) != [leader] * 3:
        sys.exit("published child is not a live member of the fixture group")
    signal.pidfd_send_signal(fd, signal.SIGTERM)
finally:
    os.close(fd)
PY_GROUP_READY
wait "${WORKER_PID}" 2>/dev/null || true
if worker_group_is_current; then exit 71; fi
if ! worker_tree_alive; then exit 72; fi
signal_worker_tree TERM
signal_worker_tree KILL
if wait_for_worker_exit 1; then exit 73; fi
[[ ${WORKER_PGID} == "${original_pgid}" ]] || exit 74
kill -0 -- "${descendant}" || exit 75
# A wrong recorded start time cannot turn an unrelated numeric group into
# signaling authority, but observed presence still forbids cleanup.
WORKER_PID=''
WORKER_PID_START_TIME=''
WORKER_PGID_START_TIME='1'
signal_worker_tree KILL
kill -0 -- "${descendant}" || exit 76
if wait_for_worker_exit 1; then exit 77; fi
# Even with ESRCH an incomplete session inventory vetoes cleanup. Allow
# one fresh observation only while both registration fields are intact.
WORKER_PGID=2147483647
if ! wait_for_worker_exit 1; then
    [[ ${WORKER_PGID} == 2147483647 && ${WORKER_PGID_START_TIME} == 1 ]] || exit 80
    printf '%s\n' 'GUI absent-group check retained registration on the first observation.'
    if ! wait_for_worker_exit 1; then exit 78; fi
fi
[[ -z ${WORKER_PGID} && -z ${WORKER_PGID_START_TIME} ]] || exit 79
'''
try:
    result = subprocess.run(["bash", "-s", "--", str(marker), descendant_program], input=program,
                            encoding="utf-8", capture_output=True, timeout=10)
    if result.stdout:
        print(result.stdout, end="")
    if result.returncode:
        raise AssertionError(f"GUI lost-group observation failed: {result.returncode}: {result.stderr}")
finally:
    # This single-threaded subreaper launched only the fixture. Reap successive
    # generations even when publication failed or the controlling shell timed out.
    primary = sys.exception()
    try:
        children = Path("/proc/thread-self/children")
        deadline = time.monotonic() + 5
        while True:
            try:
                reaped, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("fixture child cleanup reached its deadline")
            if reaped:
                continue
            for child in map(int, children.read_text(encoding="ascii").split()):
                # With default SIGCHLD and no other waiter, this child's PID stays
                # reserved until our next wait, even if it exits before the signal.
                if os.waitpid(child, os.WNOHANG)[0] == 0:
                    os.kill(child, signal.SIGKILL)
            time.sleep(.01)
    except BaseException as cleanup_error:
        if primary is None:
            raise
        primary.add_note(f"GUI fixture cleanup also failed ({type(cleanup_error).__name__})")
PY_GUI_UNTRUSTED_GROUP
}

test_mock_signal_gui_foreground_group_registration() {
    local continue_marker gui_pid gui_status index signal_log signal_name
    local process_fields
    local signal_pid_file signal_tmpdir started_marker termination_marker
    local marker_pgid marker_pid marker_sid worker_parent worker_pgid worker_pid
    local worker_sid
    local -a signal_names=(HUP INT TERM)
    local -a signal_statuses=(129 130 143)

    # Block the engine after it creates its session but before the GUI accepts
    # the PGID. A foreground-group signal must not strand that isolated engine.
    printf '%s\n' 'Mock scenario: gui-signal-foreground-group-registration'
    for index in "${!signal_names[@]}"; do
        signal_name=${signal_names[index]}
        signal_tmpdir="${TEST_ROOT}/gui-group-registration-${signal_name}"
        signal_pid_file="${TEST_ROOT}/gui-group-registration-${signal_name}.pid"
        started_marker="${TEST_ROOT}/gui-group-registration-${signal_name}-started"
        continue_marker="${TEST_ROOT}/gui-group-registration-${signal_name}-continue"
        termination_marker="${TEST_ROOT}/gui-group-registration-${signal_name}-terminated"
        signal_log="${TEST_ROOT}/gui-group-registration-${signal_name}.log"
        mkdir -p -- "${signal_tmpdir}"
        prepare_argument_log "gui-group-registration-${signal_name}"

        "${REAL_SETSID}" --wait env \
            --default-signal=HUP \
            --default-signal=INT \
            --default-signal=TERM \
            TMPDIR="${signal_tmpdir}" \
            MOCK_GUI_SIGNAL_PID_FILE="${signal_pid_file}" \
            MOCK_DELAY_PGID_PUBLISH=1 \
            MOCK_PGID_DELAY_STARTED_MARKER="${started_marker}" \
            MOCK_PGID_DELAY_CONTINUE_MARKER="${continue_marker}" \
            MOCK_PGID_DELAY_TERMINATION_MARKER="${termination_marker}" \
            "${GUI_SIGNAL_UNDER_TEST}" >"${signal_log}" 2>&1 &
        gui_pid=$!
        wait_for_file "${signal_pid_file}" 5 \
            "GUI foreground-group ${signal_name} PID publication"
        wait_for_file "${started_marker}" 10 \
            "GUI foreground-group ${signal_name} worker barrier"
        IFS= read -r marker_pid <"${started_marker}" \
            || fail "Cannot read the GUI foreground-group ${signal_name} marker PID."
        [[ ${marker_pid} =~ ^[1-9][0-9]*$ ]] \
            || fail "Invalid GUI foreground-group marker PID: ${marker_pid}"
        process_fields=$(ps -o pgid=,sid= -p "${marker_pid}") \
            || fail "Unable to inspect GUI foreground-group marker ${marker_pid}."
        read -r marker_pgid marker_sid <<<"${process_fields}"
        assert_equals "${marker_pgid}" "${marker_sid}" \
            "GUI foreground-group ${signal_name} marker stays in the worker session"
        worker_pid=${marker_sid}
        process_fields=$(ps -o ppid=,pgid=,sid= -p "${worker_pid}") \
            || fail "Unable to inspect GUI foreground-group worker ${worker_pid}."
        read -r worker_parent worker_pgid worker_sid <<<"${process_fields}"
        assert_equals "${gui_pid}" "${worker_parent}" \
            "GUI foreground-group ${signal_name} worker remains a direct child"
        assert_equals "${worker_pid}" "${worker_pgid}" \
            "GUI foreground-group ${signal_name} worker PID equals PGID"
        assert_equals "${worker_pid}" "${worker_sid}" \
            "GUI foreground-group ${signal_name} worker PID equals SID"

        kill "-${signal_name}" -- "-${gui_pid}"
        : >"${continue_marker}"
        gui_status=0
        wait "${gui_pid}" || gui_status=$?
        assert_equals "${signal_statuses[index]}" "${gui_status}" \
            "GUI foreground-group ${signal_name} preserves requested status"
        assert_directory_empty "${signal_tmpdir}" \
            "GUI foreground-group ${signal_name} left private state"
        assert_no_test_processes \
            "GUI foreground-group ${signal_name} left descendants"
    done
}

test_mock_signal_gui_blocked_progress() {
    local pre_env_proc_fd pre_env_identity pre_env_keeper pre_env_writer pre_env_reader
    local pre_env_address pre_env_elapsed_ns pre_env_launch_budget
    local +x pre_env_ticket
    local observed_ms sent_at
    local controller_pid controller_start elapsed_milliseconds expected_status gui_pid gui_status
    local index observer_status preparation_started signal_log signal_name signal_pid_file
    local shutdown_budget_milliseconds=6000
    local signal_started_at signal_tmpdir unused worker_started_marker
    local parent_pid=${BASHPID}
    local worker_termination_marker
    local zenity_started_marker zenity_termination_marker
    local -a expected_statuses=(129 130 143)
    local -a signal_names=(HUP INT TERM)

    # Regression guard: HUP, INT, and TERM sent only to the GUI during progress
    # must stop Zenity, the monitor, and the complete worker process group.
    for index in "${!signal_names[@]}"; do
        signal_name=${signal_names[index]}
        expected_status=${expected_statuses[index]}
        signal_tmpdir="${TEST_ROOT}/progress-signal-${signal_name}"
        signal_pid_file="${TEST_ROOT}/progress-signal-${signal_name}.pid"
        signal_log="${TEST_ROOT}/progress-signal-${signal_name}.log"
        worker_started_marker="${TEST_ROOT}/progress-worker-${signal_name}-started"
        worker_termination_marker="${TEST_ROOT}/progress-worker-${signal_name}-terminated"
        zenity_started_marker="${TEST_ROOT}/progress-zenity-${signal_name}-started"
        zenity_termination_marker="${TEST_ROOT}/progress-zenity-${signal_name}-terminated"
        mkdir -p -- "${signal_tmpdir}"
        rm -f -- "${signal_pid_file}" "${signal_log}" \
            "${worker_started_marker}" "${worker_termination_marker}" \
            "${zenity_started_marker}" "${zenity_termination_marker}" \
            "${OUTPUT_DIR}/Mock media [abc123].webm"
        prepare_argument_log "gui-signal-blocked-progress-${signal_name}"

        read -r preparation_started unused </proc/uptime
        prepare_mock_pre_env_launch "${preparation_started}" 8 || fail 'Blocked-progress custodian unavailable.'
        # A capture handshake waits for Zenity to read progress. This fixture
        # deliberately blocks Zenity before that read until the worker starts.
        run_mock_pre_env_program env TMPDIR="${signal_tmpdir}" \
            MOCK_PROGRESS_CAPTURE='' \
            MOCK_GUI_SIGNAL_PID_FILE="${signal_pid_file}" \
            MOCK_PLAN_PROTOCOL='m3u8_native' \
            MOCK_LONG_DOWNLOAD=1 \
            MOCK_STARTED_MARKER="${worker_started_marker}" \
            MOCK_TERMINATION_MARKER="${worker_termination_marker}" \
            MOCK_ZENITY_BLOCK_MODE=progress \
            MOCK_ZENITY_WAIT_FOR_WORKER_START=1 \
            MOCK_ZENITY_STARTED_MARKER="${zenity_started_marker}" \
            MOCK_ZENITY_TERMINATION_MARKER="${zenity_termination_marker}" \
            "${REAL_SETSID}" --wait "${GUI_SIGNAL_UNDER_TEST}" >"${signal_log}" 2>&1 &
        controller_pid=$!
        # Pin the direct child before any foreground external command. The
        # launch fixture restores signal dispositions before it execs the GUI.
        # shellcheck disable=SC2310 # Missing identity is an explicit fixture failure.
        capture_mock_pre_env_child controller_start "${controller_pid}" \
            || fail "Blocked-progress ${signal_name}: GUI identity unavailable."
        observer_status=0
        # Require all three publications together under the same deadline.
        # The two pre-created call counters locate the phase on failure.
        # shellcheck disable=SC2310 # Preserve the observer's explicit failure status.
        wait_for_mock_pre_env_exit --marker \
            "${controller_pid}" "${controller_start}" "${parent_pid}" \
            "${preparation_started}" 8 "blocked-progress-${signal_name}-preparation" \
            "${signal_log}" "${signal_pid_file}" "${worker_started_marker}" "${zenity_started_marker}" \
            "${MOCK_PLAN_CALL_LOG}" "${MOCK_POST_CALL_LOG}" >/dev/null || observer_status=$?
        if ((observer_status != 0)); then
            reap_mock_pre_env_child "${controller_pid}" "${controller_start}" gui_status \
                "blocked-progress-${signal_name}-preparation" observer_status
            fail "Blocked-progress ${signal_name} preparation observer failed with status ${observer_status}; child=${gui_status}."
        fi
        IFS= read -r gui_pid <"${signal_pid_file}"
        [[ ${gui_pid} =~ ^[1-9][0-9]*$ ]] \
            || fail "Invalid blocked-progress GUI PID: ${gui_pid}"

        assert_equals "${controller_pid}" "${gui_pid}" \
            "blocked-progress ${signal_name} direct GUI identity"
        read -r signal_started_at unused </proc/uptime
        send_mock_pre_env_signal "${signal_name}" "${gui_pid}" "${controller_start}" \
            "${signal_started_at}" 8 "blocked-progress-${signal_name}" "${signal_log}"
        observed_ms=''
        read -r sent_at unused </proc/uptime || sent_at=unavailable
        observer_status=0
        # shellcheck disable=SC2310 # Expiration remains failure after diagnostic rescue.
        read_mock_pre_env_result observed_ms \
            "${controller_pid}" "${controller_start}" "${parent_pid}" \
            "${signal_started_at}" 8 "blocked-progress-${signal_name}-shutdown" \
            "${signal_log}" "${worker_termination_marker}" "${zenity_termination_marker}" \
            || observer_status=$?
        reap_mock_pre_env_child "${controller_pid}" "${controller_start}" gui_status \
            "blocked-progress-${signal_name}-shutdown" observer_status "${signal_started_at}" 8 elapsed_milliseconds
        # The total includes reaping and closing custody. Keep the earlier
        # observation separate so late collection is distinguishable from a late exit.
        if ! (printf 'Blocked-progress %s start_s=%s sent_s=%s observed_ms=%s total_ms=%s\n' \
            "${signal_name}" "${signal_started_at}" "${sent_at}" \
            "${observed_ms:-unavailable}" "${elapsed_milliseconds:-unavailable}"); then
            ((observer_status != 0)) || observer_status=65
        fi
        if ((observer_status != 0)); then
            fail "Blocked-progress ${signal_name} shutdown observer failed with status ${observer_status}; child=${gui_status}."
        fi
        [[ ${elapsed_milliseconds} =~ ^[0123456789]+$ ]] \
            || fail "Blocked-progress ${signal_name}: invalid elapsed duration."
        assert_equals "${expected_status}" "${gui_status}" \
            "blocked-progress GUI ${signal_name} status"
        # Worker TERM/KILL polling can consume five seconds. Leave bounded CI
        # scheduling headroom while the independent eight-second shutdown
        # watchdog continues to distinguish a stalled cleanup path.
        ((pre_env_elapsed_ns < shutdown_budget_milliseconds * 1000000)) \
            || fail "Blocked-progress ${signal_name} handling took ${elapsed_milliseconds}ms."
        wait_for_file "${worker_termination_marker}" 5 \
            "blocked-progress ${signal_name} worker receives TERM"
        assert_mock_term_receipt "${worker_termination_marker}" \
            "blocked-progress ${signal_name} worker"
        wait_for_file "${zenity_termination_marker}" 5 \
            "blocked-progress ${signal_name} Zenity receives TERM"
        assert_mock_term_receipt "${zenity_termination_marker}" \
            "blocked-progress ${signal_name} Zenity termination signal"
        assert_directory_empty "${signal_tmpdir}" \
            "blocked-progress ${signal_name} cleanup left temporary state"
        assert_no_test_processes \
            "blocked-progress ${signal_name} left GUI descendants"
    done
}

# A cancel after publication must preserve the completion text and any video warning.
assert_cancel_after_publication() {
    local warning=$1
    shift
    local media="${OUTPUT_DIR}/Mock media [abc123].webm" physical_dir
    local dialog="${TEST_ROOT}/cancel-progress.status"
    local marker="${TEST_ROOT}/published-result-before-cancel"
    local info="${TEST_ROOT}/published-result-cancel-info.bin"
    local question="${TEST_ROOT}/published-result-cancel-question.bin"

    physical_dir=$(cd -P -- "${OUTPUT_DIR}" && pwd -P) \
        || test_error 'Cannot resolve the mock output directory.'
    rm -f -- "${media}" "${marker}" "${info}" "${question}"
    : >"${dialog}"
    assert_status 0 'confirmed result publication wins the cancel race' \
        env "$@" MOCK_BLOCK_AFTER_RESULT_PUBLICATION=1 \
        MOCK_CANCEL_DIALOG_RECEIPT="${dialog}" \
        MOCK_RESULT_PUBLICATION_MARKER="${marker}" \
        MOCK_CANCEL=1 MOCK_ZENITY_WAIT_FOR_WORKER_START=1 \
        MOCK_STARTED_MARKER="${marker}" \
        MOCK_INFO_ARGS_LOG="${info}" MOCK_QUESTION_ARGS_LOG="${question}" \
        "${GUI_UNDER_TEST}"
    assert_mock_receipt "${dialog}" 1 'Published-result cancellation dialog'
    wait_for_file "${marker}" 10 'result record is published before cancellation'
    assert_mock_receipt "${marker}" published 'Result publication'
    assert_mock_result_absent "${info}" 'A confirmed published result was reported as canceled.'
    assert_gui_profile_completion "${question}" "${warning}" "${physical_dir}/${media##*/}"
    assert_no_test_processes 'published-result cancel race left worker processes'
    rm -f -- "${media}"
}

test_mock_signal_gui_cancellation() {
    local cancel_info_log cancel_monitor_bundle cancel_monitor_question_log
    local cancel_monitor_termination_marker cancel_monitor_worker_marker
    local monitor_receipt="${TEST_ROOT}/cancel-monitor.status"
    local dialog_receipt="${TEST_ROOT}/cancel-progress.status"
    local late_receipt="${TEST_ROOT}/cancel-after-eof.status"
    local completed_media="${OUTPUT_DIR}/Mock media [abc123].webm"
    local pgid_delay_marker termination_marker worker_start_marker
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    local -a cancel_info_arguments=()

    # Scenario: user cancellation terminates the complete process group.
    termination_marker="${TEST_ROOT}/terminated"
    worker_start_marker="${TEST_ROOT}/cancel-worker-started"
    rm -f -- "${termination_marker}" "${worker_start_marker}"
    prepare_argument_log 'cancel-process-group'
    : >"${dialog_receipt}"
    assert_status_split 130 'cancellation terminates the process group' \
        timeout --signal=TERM --kill-after=2s 15s \
        env MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_LONG_DOWNLOAD=1 MOCK_CANCEL=1 \
        MOCK_ZENITY_WAIT_FOR_WORKER_START=1 \
        MOCK_CANCEL_DIALOG_RECEIPT="${dialog_receipt}" \
        MOCK_STARTED_MARKER="${worker_start_marker}" \
        MOCK_TERMINATION_MARKER="${termination_marker}" \
        "${GUI_UNDER_TEST}"
    assert_mock_receipt "${dialog_receipt}" 1 'Ordinary cancellation dialog'
    wait_for_file "${termination_marker}" 10 'worker group receives TERM'
    assert_mock_term_receipt "${termination_marker}" "ordinary cancellation worker"
    assert_no_test_processes 'ordinary cancellation left worker processes'

    # Closing Zenity also closes the progress FIFO. A monitor terminated by the
    # resulting SIGPIPE must not turn an explicit user cancellation into a
    # technical progress-monitor failure.
    cancel_monitor_bundle="${TEST_ROOT}/cancel-sigpipe-monitor-bundle"
    mkdir -p -- "${cancel_monitor_bundle}"
    install -m 0755 -- \
        "${PROJECT_DIR}/src/download-video-gui.sh" \
        "${PROJECT_DIR}/src/download-video.sh" \
        "${cancel_monitor_bundle}/"
    install -m 0644 -- "${PROJECT_DIR}/src/private-aria2-plan.py" \
        "${cancel_monitor_bundle}/private-aria2-plan.py"
    install -m 0644 -- "${PROJECT_DIR}/src/private-process-signals.sh" \
        "${PROJECT_DIR}/src/private-process-supervisor.py" "${cancel_monitor_bundle}/"
    cat >"${cancel_monitor_bundle}/progress-monitor.sh" <<'EOF_CANCEL_SIGPIPE_MONITOR'
#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : progress-monitor.sh
# Purpose     : Simulate the expected monitor status after Zenity cancellation.
# ==============================================================================

set -euo pipefail

printf '%s\n' '0'
trap 'printf "%d\n" "$?" >>"${MOCK_CANCEL_MONITOR_RECEIPT:?}" || :' EXIT
exit 141
EOF_CANCEL_SIGPIPE_MONITOR
    chmod 0755 -- "${cancel_monitor_bundle}/progress-monitor.sh"
    cancel_info_log="${TEST_ROOT}/cancel-sigpipe-info.bin"
    cancel_monitor_question_log="${TEST_ROOT}/cancel-sigpipe-question.bin"
    cancel_monitor_termination_marker="${TEST_ROOT}/cancel-sigpipe-terminated"
    cancel_monitor_worker_marker="${TEST_ROOT}/cancel-sigpipe-worker-started"
    rm -f -- \
        "${cancel_info_log}" \
        "${cancel_monitor_question_log}" \
        "${cancel_monitor_termination_marker}" \
        "${cancel_monitor_worker_marker}"
    prepare_argument_log 'cancel-with-monitor-sigpipe'
    : >"${dialog_receipt}"
    : >"${monitor_receipt}"
    assert_status_split 130 \
        'monitor SIGPIPE does not mask an explicit cancellation' \
        env MOCK_GUI_REAL="${cancel_monitor_bundle}/download-video-gui.sh" \
        MOCK_CANCEL_MONITOR_RECEIPT="${monitor_receipt}" \
        MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_LONG_DOWNLOAD=1 MOCK_CANCEL=1 \
        MOCK_ZENITY_WAIT_FOR_WORKER_START=1 \
        MOCK_STARTED_MARKER="${cancel_monitor_worker_marker}" \
        MOCK_CANCEL_DIALOG_RECEIPT="${dialog_receipt}" \
        MOCK_TERMINATION_MARKER="${cancel_monitor_termination_marker}" \
        MOCK_INFO_ARGS_LOG="${cancel_info_log}" \
        MOCK_QUESTION_ARGS_LOG="${cancel_monitor_question_log}" \
        "${GUI_UNDER_TEST}"
    assert_mock_receipt "${dialog_receipt}" 1 'Monitor cancellation dialog'
    wait_for_file "${cancel_monitor_termination_marker}" 10 \
        'monitor-SIGPIPE cancellation reaches the worker group'
    assert_mock_term_receipt "${cancel_monitor_termination_marker}" \
        "monitor-SIGPIPE cancellation worker"
    read_arguments "${cancel_info_log}" cancel_info_arguments
    assert_array_contains cancel_info_arguments '--info' \
        'monitor-SIGPIPE cancellation uses an information dialog'
    assert_array_contains cancel_info_arguments \
        '--text=The download was canceled.' \
        'monitor-SIGPIPE cancellation message'
    assert_array_contains cancel_info_arguments '--ok-label=Close' \
        'monitor-SIGPIPE cancellation Close action'
    assert_mock_result_absent "${cancel_monitor_question_log}" \
        'Monitor SIGPIPE cancellation opened a failure diagnostic.'
    assert_text_not_contains "${ASSERT_STDERR}" \
        'The progress monitor failed' \
        'monitor-SIGPIPE cancellation diagnostic'
    assert_no_test_processes \
        'monitor-SIGPIPE cancellation left worker processes'
    assert_mock_receipt "${monitor_receipt}" 141 'cancellation monitor receipt'

    prepare_argument_log 'cancel-after-result-publication'
    assert_cancel_after_publication ''

    prepare_argument_log 'cancel-after-video-result-publication'
    assert_cancel_after_publication \
        'Warning: Audio reached the expected end, but the last video frames could not be verified. Check the end of the file.' \
        MOCK_PROFILE='Complete video (MKV)' \
        MOCK_FFPROBE_VIDEO_TAIL_PTS='90.000000' \
        MOCK_FFPROBE_VIDEO_TAIL_DURATION='0.000000' \
        MOCK_FFPROBE_AUDIO_TAIL_PTS='119.500000' \
        MOCK_FFPROBE_AUDIO_TAIL_DURATION='0.500000'

    # Delayed PGID-file publication must still leave the GUI in control of the
    # setsid child group through the Linux /proc fallback. Some nested container
    # PID namespaces do not expose the shell's child PIDs through this procfs view;
    # skip only this environment-specific fallback test in that case.
    # This predicate determines whether the current procfs can exercise the fallback.
    # shellcheck disable=SC2310
    if proc_children_fallback_is_observable; then
        pgid_delay_marker="${TEST_ROOT}/pgid-delay-terminated"
        prepare_argument_log 'delayed-pgid-publication'
        : >"${dialog_receipt}"
        assert_status_split 130 'cancellation works before PGID-file publication' \
            timeout --signal=TERM --kill-after=2s 15s \
            env MOCK_DELAY_PGID_PUBLISH=1 MOCK_CANCEL=1 \
            MOCK_CANCEL_DIALOG_RECEIPT="${dialog_receipt}" \
            MOCK_PGID_DELAY_TERMINATION_MARKER="${pgid_delay_marker}" \
            "${GUI_UNDER_TEST}"
        assert_mock_receipt "${dialog_receipt}" 1 'Delayed PGID cancellation dialog'
        wait_for_file "${pgid_delay_marker}" 10 'delayed PGID worker receives TERM'
        assert_no_test_processes 'delayed-PGID cancellation left worker processes'
        assert_mock_term_receipt "${pgid_delay_marker}" 'delayed PGID worker'
    else
        printf '%s\n' 'Mock scenario: delayed-pgid-publication (skipped: procfs child visibility unavailable)'
    fi

    # A Cancel response received after a successful worker exit must be reported as
    # success, not as a misleading cancellation.
    prepare_argument_log 'cancel-after-worker-success'
    rm -f -- "${completed_media}"
    : >"${late_receipt}"
    assert_status 0 'late cancellation does not hide completed download' \
        env MOCK_CANCEL_AFTER_EOF=1 MOCK_LATE_CANCEL_RECEIPT="${late_receipt}" \
        "${GUI_UNDER_TEST}"
    assert_no_test_processes 'late-cancel success left worker processes'
    assert_mock_receipt "${late_receipt}" 1 'late-cancel receipt'
    [[ -f ${completed_media} && ! -L ${completed_media} && -s ${completed_media} ]] \
        || fail 'Late cancellation lost the completed media.'
}

test_mock_signal_gui_startup_error() {
    local logs_after logs_before pgid_question_log pgid_text_info_log
    local silent_error_capture silent_question_log silent_text_info_log

    # A worker that fails before PGID publication still exposes its safe diagnostic.
    pgid_question_log="${TEST_ROOT}/pgid-start-question.bin"
    pgid_text_info_log="${TEST_ROOT}/pgid-start-text-info.bin"
    rm -f -- "${pgid_question_log}" "${pgid_text_info_log}"
    prepare_argument_log 'failed-pgid-publication'
    assert_status 75 'failed worker startup status is preserved' \
        env MOCK_SETSID_START_STATUS=75 \
        MOCK_QUESTION_ARGS_LOG="${pgid_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${pgid_text_info_log}" \
        "${GUI_UNDER_TEST}"
    assert_diagnostic_question "${pgid_question_log}" \
        'The download process exited during startup with status 75.' \
        'worker-startup diagnostic'
    assert_mock_result_absent "${pgid_text_info_log}" \
        'Close unexpectedly opened the worker-startup diagnostic log.'

    silent_error_capture="${TEST_ROOT}/silent-start-error.txt"
    silent_question_log="${TEST_ROOT}/silent-start-question.bin"
    silent_text_info_log="${TEST_ROOT}/silent-start-text-info.bin"
    rm -f -- "${silent_error_capture}" "${silent_question_log}" \
        "${silent_text_info_log}"
    logs_before=$(count_logs)
    prepare_argument_log 'silent-worker-start-failure'
    assert_status 75 'silent worker-start failure preserves its status' \
        env MOCK_SETSID_START_STATUS=75 \
        MOCK_SETSID_SILENT_FAILURE=1 \
        MOCK_ERROR_CAPTURE="${silent_error_capture}" \
        MOCK_QUESTION_ARGS_LOG="${silent_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${silent_text_info_log}" \
        "${GUI_UNDER_TEST}"
    assert_file_contains "${silent_error_capture}" \
        'A safe diagnostic log could not be prepared.' \
        'silent-worker safe fallback'
    logs_after=$(count_logs)
    assert_equals "${logs_before}" "${logs_after}" \
        'silent worker-start failure retains no empty log'
    assert_mock_result_absent "${silent_question_log}" \
        'Silent worker-start failure incorrectly offered View log.'
    assert_mock_result_absent "${silent_text_info_log}" \
        'Silent worker-start failure incorrectly opened a log viewer.'
}

# A temporary diagnostic is observed by the viewer before GUI cleanup.
# Require one filename and check the exact sanitized line without echoing it.
assert_mock_zenity_view() {
    (($# == 4)) || test_error 'assert_mock_zenity_view expects a log, capture, line and label.'
    local viewer_log=$1 captured=$2 expected=$3 label=$4
    local argument diagnostic_file='' filenames=0
    local -a text_info_arguments=()

    read_arguments "${viewer_log}" text_info_arguments
    assert_array_contains text_info_arguments '--text-info' "${label} opens the diagnostic viewer"
    for argument in "${text_info_arguments[@]}"; do
        case ${argument} in
            --filename=*)
                ((filenames += 1))
                diagnostic_file=${argument#--filename=}
                ;;
            *) ;;
        esac
    done
    assert_equals 1 "${filenames}" "${label} viewer filename count"
    [[ ${diagnostic_file} == /* && ! -e ${diagnostic_file} && ! -L ${diagnostic_file} ]] \
        || fail "${label} private diagnostic was not removed after viewing."
    assert_mock_receipt "${captured}" "${expected}" "${label} diagnostic content"
}

test_mock_signal_zenity_status() {
    local diagnostic_capture error_capture
    local entry_receipt="${TEST_ROOT}/zenity-limit-entry.status"
    local oversized_question_log oversized_text_info_log
    local unexpected_question_log unexpected_text_info_log

    # Scenario group: Zenity dialog status mapping.
    error_capture="${TEST_ROOT}/zenity-errors.txt"
    assert_status 1 'URL entry timeout is reported' \
        env MOCK_ZENITY_ENTRY_STATUS=5 MOCK_ERROR_CAPTURE="${error_capture}" \
        "${GUI_UNDER_TEST}"
    assert_file_contains "${error_capture}" 'URL entry dialog timed out' \
        'URL timeout dialog'

    unexpected_question_log="${TEST_ROOT}/zenity-error-question.bin"
    unexpected_text_info_log="${TEST_ROOT}/zenity-error-text-info.bin"
    diagnostic_capture="${TEST_ROOT}/zenity-error-diagnostic.txt"
    rm -f -- "${unexpected_question_log}" \
        "${unexpected_text_info_log}" "${diagnostic_capture}"
    assert_status 1 'unexpected Zenity entry error is reported' \
        env MOCK_ZENITY_ENTRY_STATUS=42 \
        MOCK_ZENITY_ENTRY_ERROR='Zenity failed for https://secret.example/private-token' \
        MOCK_QUESTION_STATUS=0 \
        MOCK_QUESTION_ARGS_LOG="${unexpected_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${unexpected_text_info_log}" \
        MOCK_TEXT_INFO_CONTENT_CAPTURE="${diagnostic_capture}" \
        "${GUI_UNDER_TEST}"
    assert_diagnostic_question "${unexpected_question_log}" \
        'Zenity could not display the URL entry dialog.' \
        'Zenity entry error diagnostic'
    assert_mock_zenity_view "${unexpected_text_info_log}" "${diagnostic_capture}" \
        'Zenity failed for [REDACTED_URL]' 'Unexpected entry error'

    oversized_question_log="${TEST_ROOT}/zenity-oversized-question.bin"
    oversized_text_info_log="${TEST_ROOT}/zenity-oversized-text-info.bin"
    rm -f -- "${oversized_question_log}" "${oversized_text_info_log}"
    : >"${entry_receipt}"
    assert_status 1 'oversized Zenity entry output is rejected' \
        env MOCK_ZENITY_ENTRY_OUTPUT_BYTES=65537 MOCK_ENTRY_RECEIPT="${entry_receipt}" \
        MOCK_QUESTION_STATUS=1 \
        MOCK_QUESTION_ARGS_LOG="${oversized_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${oversized_text_info_log}" \
        "${GUI_UNDER_TEST}"
    assert_mock_receipt "${entry_receipt}" '65537' 'Oversized entry output size'
    assert_diagnostic_question "${oversized_question_log}" \
        'Zenity could not display the URL entry dialog.' \
        'oversized Zenity output diagnostic'
    assert_mock_result_absent "${oversized_text_info_log}" \
        'Close unexpectedly opened the oversized-output diagnostic.'

    # Close cannot reveal which error occurred. Exercise View log separately.
    oversized_question_log="${TEST_ROOT}/zenity-limit-view-question.bin"
    oversized_text_info_log="${TEST_ROOT}/zenity-limit-view-text-info.bin"
    diagnostic_capture="${TEST_ROOT}/zenity-limit-view.txt"
    rm -f -- "${oversized_question_log}" "${oversized_text_info_log}" "${diagnostic_capture}"
    : >"${entry_receipt}"
    assert_status 1 'oversized entry reports the capture limit' \
        env MOCK_ZENITY_ENTRY_OUTPUT_BYTES=65537 MOCK_ENTRY_RECEIPT="${entry_receipt}" \
        MOCK_QUESTION_STATUS=0 \
        MOCK_QUESTION_ARGS_LOG="${oversized_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${oversized_text_info_log}" \
        MOCK_TEXT_INFO_CONTENT_CAPTURE="${diagnostic_capture}" \
        "${GUI_UNDER_TEST}"
    assert_mock_receipt "${entry_receipt}" '65537' 'Oversized entry output size'
    assert_diagnostic_question "${oversized_question_log}" \
        'Zenity could not display the URL entry dialog.' \
        'oversized entry View log diagnostic'
    assert_mock_zenity_view "${oversized_text_info_log}" "${diagnostic_capture}" \
        'Zenity output exceeded the 64 KiB capture limit.' 'Oversized entry'
}

run_mock_signal_group() {
    python3 -B "${PROJECT_DIR}/tests/process-supervision-integration.py"
    test_mock_signal_unbound_directory_registration
    test_mock_signal_private_media_registration
    test_mock_signal_cli_lost_group_leader
    test_mock_signal_transport_preserves_active_input
    test_mock_signal_cli_download
    test_mock_signal_cli_aria2_diagnostic
    test_mock_signal_cleanup_requires_quiescence
    test_mock_signal_private_record_registration
    test_mock_signal_cli_leader_exit_descendant
    test_mock_signal_cli_worker_registration
    test_mock_signal_cli_runtime_preparation
    test_mock_pre_env_observer_controls
    test_mock_signal_cli_pre_env_registration
    test_mock_signal_registration_handoff
    test_mock_signal_cli_foreground_group_registration
    test_mock_signal_cli_pgid_discovery_race
    test_mock_signal_cli_ffmpeg
    test_mock_signal_gui_session
    test_mock_signal_gui_blocked_entry
    test_mock_signal_gui_zenity_diagnostic_cleanup
    test_mock_signal_gui_worker_registration
    test_mock_signal_gui_group_identity_after_leader_exit
    test_mock_signal_gui_untrusted_group_presence
    test_mock_signal_gui_foreground_group_registration
    test_mock_signal_gui_blocked_progress
    test_mock_signal_gui_cancellation
    test_mock_signal_gui_startup_error
    test_mock_signal_zenity_status
}
