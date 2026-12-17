#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/lib/mock-common.sh
# Purpose     : Share mock assertions, process cleanup, and isolated environment setup.
# ==============================================================================

# Caller-owned globals: declare names without assigning values or changing
# their existing readonly/export/array attributes, including function sourcing.
declare -g \
    PROJECT_DIR OUTPUT_DIR GUI_UNDER_TEST LIST_ARGS_LOG \
    RUNTIME_DIR TEST_OWNER_BASHPID HOME_DIR \
    MOCK_BIN TEST_ROOT TEST_ROOT_FD TEST_ROOT_IDENTITY

# Sourced by mock-integration.sh in the same Bash process. Helpers and tests
# share its PROJECT_DIR, private TEST_ROOT paths, command doubles and assertions;
# invocation remains under the entry point's options, traps and group dispatch.

prepare_argument_log() {
    local scenario=$1

    # Keep CI logs useful: if a scenario blocks, the final emitted name shows
    # exactly which test was running.
    printf 'Mock scenario: %s\n' "${scenario}"

    MOCK_ARG_LOG="${TEST_ROOT}/yt-dlp-post-args-${scenario}.bin"
    MOCK_PLAN_ARG_LOG="${TEST_ROOT}/yt-dlp-plan-args-${scenario}.bin"
    MOCK_ARIA2_ARG_LOG="${TEST_ROOT}/aria2-args-${scenario}.bin"
    MOCK_POST_CALL_LOG="${TEST_ROOT}/yt-dlp-post-calls-${scenario}.log"
    MOCK_PLAN_CALL_LOG="${TEST_ROOT}/yt-dlp-plan-calls-${scenario}.log"
    export MOCK_ARG_LOG MOCK_PLAN_ARG_LOG MOCK_ARIA2_ARG_LOG
    export MOCK_POST_CALL_LOG MOCK_PLAN_CALL_LOG
    : >"${MOCK_ARG_LOG}"
    : >"${MOCK_PLAN_ARG_LOG}"
    : >"${MOCK_ARIA2_ARG_LOG}"
    : >"${MOCK_POST_CALL_LOG}"
    : >"${MOCK_PLAN_CALL_LOG}"
}

# Pin the prepared empty mock logs until their scenario's final observation.
# All paths and these private hard links share TEST_ROOT. Its existing EXIT
# cleanup owns the references, including when a later assertion exits early.
capture_empty_mock_logs() {
    (($# >= 1)) || test_error 'capture_empty_mock_logs requires at least one path.'
    local reference path held index=0
    reference=$(mktemp -d --tmpdir="${TEST_ROOT}" 'mock-log-references.XXXXXXXX' 2>/dev/null) \
        || test_error 'Cannot create private mock log references.'
    for path in "$@"; do
        held="${reference}/${index}"
        [[ -f ${path} && ! -L ${path} ]] \
            || test_error 'A prepared mock activity log is missing or not a regular file.'
        ln -PT -- "${path}" "${held}" >/dev/null 2>&1 \
            || test_error 'Cannot retain a prepared mock activity log.'
        [[ ! -L ${held} && -f ${held} && ! -L ${path} && ${held} -ef ${path} ]] \
            || test_error 'A prepared mock activity log changed during admission.'
        cmp -s -- "${held}" /dev/null >/dev/null 2>&1 \
            || test_error 'A prepared mock activity log must be empty and readable.'
        ((index += 1))
    done
    printf '%s/%d\n' "${reference}" "${index}"
}

# Only data read from a retained object prove activity. Keep a broken name or
# failed read visible even when another observation already proves the failure.
assert_mock_logs_stayed_empty() {
    (($# >= 3)) || test_error 'assert_mock_logs_stayed_empty requires a reference, a label and paths.'
    local reference=${1%/*} count=${1##*/} label=$2 path held status index=0
    local observed=false incomplete=false
    shift 2
    builtin test "$#" = "${count}" || test_error 'Prepared mock activity log count changed.'
    for path in "$@"; do
        held="${reference}/${index}"
        if [[ ! -f ${held} || -L ${held} ]]; then
            incomplete=true
        else
            if [[ ! -f ${path} || -L ${path} || ! ${path} -ef ${held} ]]; then
                incomplete=true
            fi
            status=0
            cmp -s -- "${held}" /dev/null 2>/dev/null || status=$?
            case ${status} in
                0) ;;
                1) observed=true ;;
                *) incomplete=true ;;
            esac
        fi
        ((index += 1))
    done
    if [[ ${observed} == true ]]; then
        if [[ ${incomplete} == true ]]; then
            fail "${label}"$'\nTEST ERROR: A prepared mock activity log could not be verified.'
        fi
        fail "${label}"
    fi
    [[ ${incomplete} == false ]] || test_error 'A prepared mock activity log could not be verified.'
}

# Compare the entire private receipt, including the final LF. A repeated
# injection or an empty receipt must not satisfy a single expected event.
assert_mock_receipt() {
    (($# == 3)) || test_error 'assert_mock_receipt requires a path, expected text and label.'
    local receipt=$1 expected=$2 label=$3 status=0

    [[ ${receipt} == /* && -f ${receipt} && ! -L ${receipt} ]] \
        || test_error "${label}: expected a regular private receipt."
    { cmp -s -- "${receipt}" - || status=$?; } <<<"${expected}" \
        || test_error "${label}: cannot supply the expected receipt."
    case ${status} in
        0) ;;
        1) fail "${label}: incorrect event or exit status." ;;
        *) test_error "${label}: cannot compare receipt (cmp status ${status})." ;;
    esac
}

read_arguments() {
    local file=$1
    local output_array=$2
    local -n output_ref=${output_array}
    # Bash character lengths must count bytes for this binary fixture protocol.
    local LC_ALL=C
    local argument='' recorded_size decoded_size=0
    output_ref=()
    [[ -f ${file} ]] || fail "Argument log is missing: ${file}"
    [[ -s ${file} ]] || fail "Argument log is empty: ${file}"
    {
        # The producer has finished. Measure and decode the same opened log.
        recorded_size=$(stat -Lc '%s' -- /proc/self/fd/0) || fail "Cannot measure argument log: ${file}"
        while IFS= read -r -d '' argument; do
            # shellcheck disable=SC2034 # Return each complete argument through the nameref.
            output_ref+=("${argument}")
            decoded_size=$((decoded_size + ${#argument} + 1))
        done
    } <"${file}" || fail "Cannot open argument log: ${file}"
    # EOF also ends a partial read. Every byte of this finished mock capture
    # must belong to a complete NUL-terminated argument.
    ((recorded_size > 0 && decoded_size == recorded_size)) \
        || fail "Incomplete argument log: ${file}"
}

# Inspect each captured word as bytes. Never echo a rejected transfer argument.
assert_no_http_url_in_argv() {
    (($# > 0)) || test_error 'Cannot inspect an empty transfer argument vector.'
    local LC_ALL=C
    local argument

    for argument in "$@"; do
        case ${argument} in
            *[Hh][Tt][Tt][Pp]://* | *[Hh][Tt][Tt][Pp][Ss]://*)
                fail 'HTTP(S) URL in private transfer arguments.'
                ;;
            *) continue ;;
        esac
    done
}

assert_array_contains() {
    local array_name=$1
    local expected=$2
    local label=$3
    local -n array_ref=${array_name}
    local value

    for value in "${array_ref[@]}"; do
        builtin test "${value}" = "${expected}" && return 0
    done
    fail "${label}: missing array element: ${expected}"
}

assert_array_contains_prefix() {
    local array_name=$1
    local expected_prefix=$2
    local label=$3
    local -n array_ref=${array_name}
    local value

    for value in "${array_ref[@]}"; do
        # Prefix removal treats the quoted operand literally, including in a multibyte locale.
        if [[ -z ${expected_prefix} ]] || builtin test "${value#"${expected_prefix}"}" != "${value}"; then
            return 0
        fi
    done

    fail "${label}: missing array element with prefix: ${expected_prefix}"
}

assert_array_not_contains() {
    local array_name=$1
    local unexpected=$2
    local label=$3
    local -n array_ref=${array_name}
    local value

    for value in "${array_ref[@]}"; do
        builtin test "${value}" != "${unexpected}" \
            || fail "${label}: unexpected array element: ${unexpected}"
    done
}

assert_diagnostic_question() {
    (($# == 3)) || return 2
    local argument
    local -a question_texts=()
    local question_log=$1
    local expected_message=$2
    local label=$3
    local -a question_arguments=()

    read_arguments "${question_log}" question_arguments
    assert_array_contains question_arguments '--question' \
        "${label} uses a question dialog"
    assert_array_contains question_arguments '--ok-label=View log' \
        "${label} View log action"
    assert_array_contains question_arguments '--cancel-label=Close' \
        "${label} Close action"
    # The GUI emits each value-bearing question option as one --name=value
    # argument. Only the --text value describes the body shown to the user.
    for argument in "${question_arguments[@]}"; do
        if builtin test "${argument#--text=}" != "${argument}"; then
            question_texts+=("${argument#--text=}")
        fi
    done
    assert_equals 1 "${#question_texts[@]}" "${label} exactly one question text"
    assert_text_contains "${question_texts[0]}" "${expected_message}" \
        "${label} user-facing message"
    assert_text_contains "${question_texts[0]}" 'Select View log to inspect' \
        "${label} identifies the available diagnostic action"
}

assert_retained_log_identity_footer() {
    (($# == 2)) || return 2
    local retained_log=$1
    local label=$2
    local expected_footer=''
    local resolved_log=''
    local retained_name=''
    local status=0

    resolved_log=$(realpath -e -- "${retained_log}") \
        || test_error "${label}: unable to resolve retained log."
    retained_name=${resolved_log##*/}
    printf -v expected_footer '\n%s\n%s\n%s\n%s\n%s\n%s\n' \
        '============================================================' \
        'Diagnostic log information' \
        '============================================================' \
        "Log file name: ${retained_name}" \
        "Log full path: ${resolved_log}" \
        '============================================================'
    # Keep every byte of the observed suffix, including NUL and the final LF.
    # Only an explicit mismatch may become a failed content assertion.
    { python3 -IB - "${resolved_log}" "${expected_footer}" || status=$?; } <<'PY_FOOTER' || test_error "${label}: cannot start retained-log footer reader."
import os
import sys

expected = os.fsencode(sys.argv[2])
try:
    with open(sys.argv[1], 'rb') as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - len(expected)))
        actual = stream.read(len(expected) + 1)
except OSError:
    raise SystemExit(2) from None
raise SystemExit(0 if actual == expected else 3)
PY_FOOTER
    case ${status} in
        0) ;;
        3) fail "${label}: retained-log terminal identity footer differs." ;;
        *) test_error "${label}: unable to read retained-log footer (status ${status})." ;;
    esac
    assert_file_not_contains "${retained_log}" 'live-download-log.' \
        "${label} excludes the live temporary log"
    assert_file_not_contains "${retained_log}" 'log-snapshot.' \
        "${label} excludes the temporary snapshot"
    assert_file_not_contains "${retained_log}" 'log-truncated.' \
        "${label} excludes the temporary truncation file"
    assert_file_not_contains "${retained_log}" '/yt-dlp-gui.' \
        "${label} excludes the temporary GUI session"
}

count_retained_log_entries() {
    (($# == 2)) || return 2
    python3 -I -B - "$1" "$2" <<'PY_COUNT_LOG_ENTRIES'
import os
import sys

directory, kind = sys.argv[1:]
if kind not in ("published", "staging"):
    sys.exit(2)
try:
    try:
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        # A fresh fixture may have no state directory yet.
        print(0)
        sys.exit(0)
    try:
        count = 0
        with os.scandir(descriptor) as entries:
            for entry in entries:
                if kind == "published" and entry.name.startswith("download-") and entry.name.endswith(".log"):
                    if not entry.is_file(follow_symlinks=False):
                        raise ValueError("unexpected published entry type")
                    count += 1
                elif kind == "staging" and entry.name.startswith(".download-") and entry.name.endswith(".log.part"):
                    count += 1
    finally:
        os.close(descriptor)
except (OSError, ValueError):
    print("TEST ERROR: unable to inspect retained-log entries.", file=sys.stderr)
    sys.exit(2)
print(count)
PY_COUNT_LOG_ENTRIES
}

assert_no_retained_log_staging() {
    (($# == 2)) || return 2
    local count
    count=$(count_retained_log_entries "$1" staging) || return "$?"
    [[ ${count} == 0 ]] || fail "$2: retained-log staging file remains."
}

assert_gui_profile_menu() {
    (($# == 5 || $# == 7)) || return 2
    local scenario=$1
    local requested_url=$2
    local youtube_expected=$3
    local label=$4
    local profile_bundle=$5
    local remembered_profile=${6:-audio}
    local expected_profile=${7:-audio}
    local expected_mode=${expected_profile}
    local expected_hls=false
    local expected_argument_count=9
    local video_label='Complete video (MKV)'
    local selected_label=''
    local row_start=-1 row_index selected_count=0
    local config_file="${XDG_CONFIG_HOME}/yt-dlp-aria2-downloader/gui.conf"
    local url_file='' prepared_logs=''
    local -a pipeline_logs=()
    local engine_arguments_log="${TEST_ROOT}/profile-engine-arguments.bin"
    local engine_acknowledgement_log="${TEST_ROOT}/profile-engine-acknowledgement.bin"
    local file_selection_log="${TEST_ROOT}/profile-destination.bin"
    # shellcheck disable=SC2034 # Read indirectly through nameref helpers.
    local -a engine_arguments=() profile_arguments=()
    local -a engine_acknowledgement=() profile_rows=()

    if [[ ${youtube_expected} == true ]]; then
        video_label='YouTube video - Firefox cookies (HLS/MKV)'
    fi
    if [[ ${expected_profile} == youtube-hls ]]; then
        expected_mode=video
        expected_hls=true
        expected_argument_count=10
    fi
    mkdir -p -- "${config_file%/*}"
    if [[ ${remembered_profile} == missing ]]; then
        rm -f -- "${config_file}"
    else
        printf 'output_dir=%s\nprofile=%s\n' "${OUTPUT_DIR}" "${remembered_profile}" \
            >"${config_file}"
        chmod 600 -- "${config_file}"
    fi

    prepare_argument_log "${scenario}"
    pipeline_logs=("${MOCK_PLAN_ARG_LOG}" "${MOCK_ARG_LOG}" "${MOCK_ARIA2_ARG_LOG}"
        "${MOCK_PLAN_CALL_LOG}" "${MOCK_POST_CALL_LOG}")
    prepared_logs=$(capture_empty_mock_logs "${pipeline_logs[@]}") || exit "$?"
    : >"${LIST_ARGS_LOG}"
    : >"${file_selection_log}"
    : >"${engine_arguments_log}"
    : >"${engine_acknowledgement_log}"
    assert_status 73 "${label} GUI-to-engine handoff stops before PLAN" \
        env MOCK_ZENITY_ENTRY_VALUE="${requested_url}" \
        MOCK_USE_DEFAULT_PROFILE=1 \
        MOCK_GUI_REAL="${profile_bundle}/download-video-gui.sh" \
        MOCK_PROFILE_ENGINE_SOURCE="${profile_bundle}/engine-source.sh" \
        MOCK_PROFILE_ENGINE_ARGUMENTS="${engine_arguments_log}" \
        MOCK_PROFILE_ENGINE_ACKNOWLEDGEMENT="${engine_acknowledgement_log}" \
        MOCK_FILE_SELECTION_ARGS_LOG="${file_selection_log}" \
        "${GUI_UNDER_TEST}"
    read_arguments "${LIST_ARGS_LOG}" profile_arguments
    for row_index in "${!profile_arguments[@]}"; do
        if builtin test "${profile_arguments[row_index]}" = TRUE \
            || builtin test "${profile_arguments[row_index]}" = FALSE; then
            row_start=${row_index}
            break
        fi
    done
    ((row_start >= 0)) || fail "${label}: no radiolist rows."
    profile_rows=("${profile_arguments[@]:row_start}")
    assert_equals 4 "${#profile_rows[@]}" "${label} exactly two radiolist rows"
    assert_equals "${video_label}" "${profile_rows[1]}" "${label} video profile"
    assert_equals 'Audio track (native format)' "${profile_rows[3]}" "${label} audio profile"
    for row_index in 0 2; do
        if builtin test "${profile_rows[row_index]}" = TRUE; then
            ((selected_count += 1))
            selected_label=${profile_rows[row_index + 1]}
        elif builtin test "${profile_rows[row_index]}" != FALSE; then
            fail "${label}: invalid radiolist selection state."
        fi
    done
    assert_equals 1 "${selected_count}" "${label} exactly one default selection"
    if [[ ${expected_profile} == audio ]]; then
        assert_equals 'Audio track (native format)' "${selected_label}" \
            "${label} remembered audio selection"
    else
        assert_equals "${video_label}" "${selected_label}" \
            "${label} compatible video selection"
    fi
    if [[ ${youtube_expected} == true ]]; then
        assert_array_not_contains profile_arguments 'Complete video (MKV)' \
            "${label} excludes generic complete video"
    else
        assert_array_not_contains profile_arguments \
            'YouTube video - Firefox cookies (HLS/MKV)' \
            "${label} excludes YouTube HLS"
    fi
    [[ -s ${file_selection_log} ]] \
        || fail "${label}: the real GUI did not select a destination."
    read_arguments "${engine_arguments_log}" engine_arguments
    read_arguments "${engine_acknowledgement_log}" engine_acknowledgement
    assert_equals 11 "${#engine_acknowledgement[@]}" \
        "${label} engine acknowledgement field count"
    assert_equals "${requested_url}" "${engine_acknowledgement[0]}" \
        "${label} real GUI URL-file transfer"
    assert_equals "${youtube_expected}" "${engine_acknowledgement[1]}" \
        "${label} real engine host classification"
    assert_equals "${expected_mode}" "${engine_acknowledgement[2]}" "${label} engine mode"
    assert_equals "${OUTPUT_DIR}" "${engine_acknowledgement[3]}" \
        "${label} engine destination"
    assert_equals true "${engine_acknowledgement[4]}" "${label} machine progress"
    assert_equals "${expected_hls}" "${engine_acknowledgement[5]}" "${label} HLS profile"
    url_file=${engine_acknowledgement[6]}
    [[ ${url_file} == "${RUNTIME_DIR}/yt-dlp-aria2-downloader-${EUID}/yt-dlp-gui."*/url.txt ]] \
        || fail "${label}: the URL file was not created in the real GUI session."
    assert_equals "${url_file%/*}/result.txt" "${engine_acknowledgement[7]}" \
        "${label} result-file argument"
    assert_equals true "${engine_acknowledgement[8]}" \
        "${label} supervised GUI worker"
    assert_equals 600 "${engine_acknowledgement[9]}" "${label} private URL-file mode"
    assert_equals 700 "${engine_acknowledgement[10]}" "${label} private session mode"
    assert_equals "${expected_argument_count}" "${#engine_arguments[@]}" \
        "${label} engine argument count"
    assert_option_value engine_arguments --url-file "${url_file}" \
        "${label} real GUI URL-file argument"
    assert_option_value engine_arguments --output-dir "${OUTPUT_DIR}" \
        "${label} real GUI destination argument"
    assert_option_value engine_arguments --mode "${expected_mode}" "${label} real GUI mode argument"
    if [[ ${expected_hls} == true ]]; then
        assert_array_contains engine_arguments --youtube-hls-firefox \
            "${label} real GUI HLS argument"
    else
        assert_array_not_contains engine_arguments --youtube-hls-firefox \
            "${label} excludes the HLS argument"
    fi
    assert_option_value engine_arguments --result-file "${url_file%/*}/result.txt" \
        "${label} real GUI result-file argument"
    assert_array_contains engine_arguments --machine-progress \
        "${label} real GUI machine-progress argument"
    assert_array_not_contains engine_arguments "${requested_url}" \
        "${label} URL absent from engine argv"
    assert_file_has_line "${config_file}" \
        "profile=${expected_profile}" "${label} real GUI profile persistence"
    [[ ! -e ${url_file%/*} && ! -L ${url_file%/*} ]] \
        || fail "${label}: the private GUI session was not cleaned up."
    assert_mock_logs_stayed_empty "${prepared_logs}" \
        "${label}: the engine sentinel started the download pipeline." "${pipeline_logs[@]}"
    assert_no_test_processes "${label}: GUI-to-engine handoff left a process"
}

assert_option_value() {
    local array_name=$1
    local option=$2
    local expected_value=$3
    local label=$4
    local desired_occurrence=${5:-1}
    local -n array_ref=${array_name}
    local occurrence=0
    local index

    for ((index = 0; index < ${#array_ref[@]}; index++)); do
        if builtin test "${array_ref[index]}" = "${option}"; then
            ((occurrence += 1))
            if ((occurrence == desired_occurrence)); then
                ((index + 1 < ${#array_ref[@]})) \
                    || fail "${label}: ${option} has no following value"
                assert_equals "${expected_value}" "${array_ref[index + 1]}" "${label}"
                return 0
            fi
        fi
    done

    fail "${label}: occurrence ${desired_occurrence} of ${option} was not found"
}

# Other command doubles use literal argv assertions. For yt-dlp the observable
# value can depend on later writes, a named stream, or the end of options.
assert_ytdlp_option_value() {
    local -n captured_argv=$1
    local option=$2 expected=$3 label=$4 rank=${5:-1}
    local reader=${BASH_SOURCE[0]%/*}/mock-ytdlp-options.py
    local -a statuses

    ((${#captured_argv[@]})) || fail "${label}: empty yt-dlp argument vector"
    # Negation defers errexit until both the NUL writer and reader are checked.
    ! printf '%s\0' "${captured_argv[@]}" | python3 -IB "${reader}" "${option}" "${expected}" "${rank}"
    statuses=("${PIPESTATUS[@]}")
    ((statuses[0] == 0)) || test_error "${label}: unable to transmit captured yt-dlp arguments"
    case ${statuses[1]} in
        0) return 0 ;;
        1) fail "${label}: effective yt-dlp ${option} differs or is missing" ;;
        *) test_error "${label}: unable to interpret captured yt-dlp arguments" ;;
    esac
}

wait_for_file() {
    local path=$1
    local timeout=$2
    local label=$3
    local deadline=$((SECONDS + timeout))

    while ((SECONDS < deadline)); do
        [[ -f ${path} ]] && return 0
        sleep 0.1
    done

    fail "${label}: file did not appear within ${timeout}s: ${path}"
}

read_mock_process_start_time() {
    (($# == 2)) || return 2
    local output_variable=$1
    local pid=$2
    local -a process_stat=()
    local process_start_time=''
    local process_state=''
    local -a process_fields=()

    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 2
    if ! { mapfile -d '' -n 1 process_stat <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${process_stat[0]-} != *$'\n' ]]; then
        return 1
    fi
    IFS=' ' read -r -a process_fields <<<"${process_stat[0]##*) }" || return 1
    ((${#process_fields[@]} >= 20)) || return 1
    process_state=${process_fields[0]}
    process_start_time=${process_fields[19]}
    [[ ${process_state} != Z && ${process_state} != X &&
        ${process_start_time} =~ ^[1-9][0-9]*$ ]] || return 1
    printf -v "${output_variable}" '%s' "${process_start_time}"
}

wait_for_mock_process_to_stop() {
    (($# == 4)) || return 2
    local pid=$1
    local expected_start_time=$2
    local timeout=$3
    local label=$4
    local deadline=$((SECONDS + timeout))
    local observation_status=0

    while ((SECONDS < deadline)); do
        if python3 -I -B - "${PROJECT_DIR}/tests/process-observer.py" \
            "${pid}" "${expected_start_time}" <<'PY_MOCK_STOP'
import importlib.util
import re
import sys

helper, pid, expected = sys.argv[1:]
spec = importlib.util.spec_from_file_location('mock_stop_observer', helper)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
status = 70
try:
    if re.fullmatch(r'[1-9][0-9]*', pid) is not None:
        numeric_pid = int(pid)
        for attempt in range(2):
            try:
                row = module.current_process(numeric_pid)
                break
            except (ProcessLookupError, InterruptedError):
                if attempt:
                    raise
        # Reserve a distinct status for a confirmed live generation.
        status = 0 if (row is None or row['start'] != int(expected)
                       or module.threads_are_quiescent(numeric_pid, row)) else 10
except (OSError, ValueError, IndexError):
    pass
finally:
    try:
        module.close_utilities()
    except OSError:
        print('FAIL: mock process observer shutdown also failed.' if status == 70 else
              'FAIL: mock process observer shutdown failed.', file=sys.stderr)
        status = 70
sys.exit(status)
PY_MOCK_STOP
        then
            return 0
        else
            observation_status=$?
        fi
        ((observation_status == 10)) || fail "${label}: process observation is incomplete"
        sleep 0.1
    done

    fail "${label}: process identity remained live for ${timeout}s: ${pid}"
}

wait_for_worker_registration_cleanup() {
    local timeout=$1
    local label=$2
    local deadline=$((SECONDS + timeout))
    local registration_path=''

    while ((SECONDS < deadline)); do
        if ! registration_path=$(find \
            "${RUNTIME_DIR}/yt-dlp-aria2-downloader-${EUID}" \
            -mindepth 1 -maxdepth 1 \
            \( -name '.worker-pgid.*' -o -name '.worker-ready.*' \) \
            -print -quit); then
            fail "${label}: unable to inspect worker registration paths"
        fi
        [[ -z ${registration_path} ]] && return 0
        sleep 0.01
    done

    fail "${label}: registration path remains: ${registration_path}"
}

assert_directory_empty() {
    local directory=$1
    local label=$2
    local unexpected_path=''

    [[ -d ${directory} && ! -L ${directory} ]] \
        || fail "${label}: expected a physical directory: ${directory}"
    unexpected_path=$(find "${directory}" -mindepth 1 -maxdepth 1 \
        -print -quit) || fail "${label}: cannot inspect directory: ${directory}"
    [[ -z ${unexpected_path} ]] \
        || fail "${label}: unexpected path remains: ${unexpected_path}"
}

proc_children_fallback_is_observable() {
    local probe_pid
    local children_file="/proc/${BASHPID}/task/${BASHPID}/children"
    local children=''

    (
        # This asynchronous probe must not inherit the test suite's EXIT trap.
        # Otherwise, terminating the probe removes the complete TEST_ROOT.
        trap - EXIT HUP INT TERM
        exec sleep 5
    ) &
    probe_pid=$!
    if [[ -r ${children_file} ]] \
        && { IFS= read -r children <"${children_file}" || [[ -n ${children} ]]; } \
        && [[ " ${children} " == *" ${probe_pid} "* ]]; then
        kill -TERM -- "${probe_pid}" 2>/dev/null || true
        wait "${probe_pid}" 2>/dev/null || true
        return 0
    fi

    kill -TERM -- "${probe_pid}" 2>/dev/null || true
    wait "${probe_pid}" 2>/dev/null || true
    return 1
}

find_test_processes() {
    local -x YTDLP_ARIA2_MOCK_PROCESS_TOKEN="${YTDLP_ARIA2_MOCK_PROCESS_TOKEN:?mock process token is absent}"
    local observations='' mode=once scan_status=0
    local pid start_time
    local -a next_pids=() next_identities=()
    local -a previous_identities=("${TEST_PROCESS_IDENTITIES[@]:-}" "${TEST_RESCUE_IDENTITIES[@]:-}")

    if (($#)); then
        [[ $# == 1 && $1 == --settle ]] || return 70
        mode=settle
    fi
    observations=$(
        python3 -I -B - \
            "${PROJECT_DIR}/tests/process-observer.py" \
            "${TEST_OWNER_BASHPID:-$$}" "${BASHPID}" "${mode}" \
            "${previous_identities[@]}" -- "${TEST_ANNOUNCED_CONSUMERS[@]:-}" <<'PY_MOCK_OBSERVATION'
import importlib.util
import json
import os
import sys
import time

helper, owner, caller, mode, *previous = sys.argv[1:]
token = os.environ['YTDLP_ARIA2_MOCK_PROCESS_TOKEN']
spec = importlib.util.spec_from_file_location('mock_process_observer', helper)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
observed = module.Observer(token, marker_name='YTDLP_ARIA2_MOCK_PROCESS_TOKEN', allow_external=False)
stage = 'owner'
rescue = {}
try:
    excluded = {}
    for pid in {int(owner), int(caller), os.getpid()}:
        row = observed.stat(pid)
        if row is None or not observed.register_root(pid, row['start']):
            raise ValueError('Unable to authenticate fixture owner')
        excluded[pid] = row['start']
    detached = set()
    stage = 'announced'
    divider = previous.index('--')
    for value in filter(None, previous[divider + 1:]):
        pid = int(value)
        row = observed.stat(pid)
        if row:
            observed.register(pid, row['start'])
    stage = 'retained'
    for identity in dict.fromkeys(filter(None, previous[:divider])):
        pid, start = map(int, identity.split(':'))
        if not observed.register(pid, start):
            # A previous, still-live identity with no fresh attribution remains
            # a cleanup blocker. Its numerical PID grants no signal authority.
            detached.add((pid, start))
    # Keep admitted groups pinned across successful samples. Reopening their
    # marker while they exit adds no authority and can lose the observation.
    remaining = 50 if mode == 'settle' else 1
    pending = {}
    while True:
        stage = 'sample'
        live = {int(pid): row['start'] for pid, row in observed.sample()['live'].items()
                if excluded.get(int(pid)) != row['start']}
        if live:
            rescue = live
        stage = 'retained'
        for pid, start in sorted(detached):
            row = observed.stat(pid)
            if not row or row['start'] != start or observed.quiescent(pid, start):
                detached.remove((pid, start))
        previous_live = pending
        pending = dict(sorted(detached)) | live
        remaining -= 1
        if not pending:
            if previous_live:
                # The last census may have retired a pidfd after discovery.
                # Check once more for descendants with a reused number.
                continue
            break
        if remaining <= 0:
            break
        time.sleep(0.1)
    stage = 'publication'
    for pid, start in pending.items():
        print(pid, start)
except (OSError, ValueError, IndexError) as error:
    # Never print exception text, process coordinates or marker data. A
    # refused sample cannot be replaced by a subsequent successful census.
    report = {'stage': stage}
    if isinstance(error, OSError) and type(error.errno) is int and 1 <= error.errno <= 4095:
        report['errno'] = error.errno
        if getattr(error, 'origin', None) == 'native' and isinstance(getattr(error, 'detail', None), dict):
            try:
                public = module.copy_diagnostic({k: error.detail[k] for k in
                                                 ('schema', 'complete', 'errno', 'operation', 'phase', 'source')})
            except (KeyError, TypeError, ValueError):
                pass
            else:
                if public['complete'] and public['errno'] == error.errno:
                    report['diagnostic'] = public
    print(json.dumps({'mock_scan_failure': report}, separators=(',', ':')), file=sys.stderr)
    print('FAIL: mock process observation is incomplete.', file=sys.stderr)
    if mode == 'settle' and stage != 'publication':
        for pid, start in rescue.items():
            print(pid, start)
    sys.exit(70)
finally:
    failed = sys.exception() is not None
    try:
        observed.close()
    except OSError:
        print('FAIL: mock process observer shutdown also failed.' if failed else
              'FAIL: mock process observer shutdown failed.', file=sys.stderr)
        if not failed:
            sys.exit(70)
PY_MOCK_OBSERVATION
    ) || scan_status=$?
    while read -r pid start_time; do
        [[ -n ${pid} ]] || continue
        [[ ${pid} =~ ^[1-9][0-9]*$ && ${start_time} =~ ^[1-9][0-9]*$ ]] || return 70
        next_pids+=("${pid}")
        next_identities+=("${pid}:${start_time}")
    done <<<"${observations}"
    if ((scan_status != 0)); then
        # A later refusal may follow a complete positive census. Retain its
        # candidates only for separate authentication during EXIT cleanup.
        if [[ ${mode} == settle ]] && ((${#next_identities[@]} > 0)); then
            TEST_RESCUE_IDENTITIES=("${next_identities[@]}")
        fi
        return 70
    fi
    TEST_RESCUE_IDENTITIES=()
    # A refused transcript cannot retire a previously known live generation.
    TEST_PROCESS_PIDS=("${next_pids[@]}")
    TEST_PROCESS_IDENTITIES=("${next_identities[@]}")
}

signal_test_processes() {
    local -x YTDLP_ARIA2_MOCK_PROCESS_TOKEN="${YTDLP_ARIA2_MOCK_PROCESS_TOKEN:?mock process token is absent}"
    local requested_signal=$1
    python3 -I -B - \
        "${PROJECT_DIR}/tests/process-observer.py" \
        "${requested_signal}" "${TEST_PROCESS_IDENTITIES[@]:-}" <<'PY_MOCK_SIGNAL'
import importlib.util
import os
import signal
import sys

helper, requested, *identities = sys.argv[1:]
token = os.environ['YTDLP_ARIA2_MOCK_PROCESS_TOKEN']
spec = importlib.util.spec_from_file_location('mock_signal_observer', helper)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
marker = b'YTDLP_ARIA2_MOCK_PROCESS_TOKEN=' + os.fsencode(token)
failed = False
try:
    for identity in identities:
        if not identity:
            continue
        pid, start = map(int, identity.split(':'))
        descriptor = None
        try:
            try:
                descriptor = os.pidfd_open(pid)
            except ProcessLookupError:
                continue
            row = module.current_process(pid)
            if row is None or row['start'] != start or module.threads_are_quiescent(pid, row):
                continue
            # A numeric identity alone never authorizes rescue of an unmarked task.
            if not module.token_process_is_live(pid, marker):
                if module.same_process(pid, row):
                    failed = True
                continue
            if not module.same_process(pid, row):
                continue
            try:
                signal.pidfd_send_signal(descriptor, getattr(signal, 'SIG' + requested))
            except ProcessLookupError:
                pass
        except (OSError, ValueError, IndexError):
            failed = True
        finally:
            if descriptor is not None:
                os.close(descriptor)
    if failed:
        print('FAIL: mock rescue could not authenticate every live identity.', file=sys.stderr)
finally:
    try:
        module.close_utilities()
    except OSError:
        print('FAIL: mock process observer shutdown also failed.' if failed else
              'FAIL: mock process observer shutdown failed.', file=sys.stderr)
        failed = True
if failed:
    sys.exit(70)
PY_MOCK_SIGNAL
}

assert_no_test_processes() {
    local label=$1
    find_test_processes --settle || fail "${label}: process observation is incomplete"
    ((${#TEST_PROCESS_PIDS[@]} == 0)) && return 0

    # Isolate a failing diagnostic, including SIGPIPE, from the shell that owns cleanup.
    (printf 'FAIL: %s\n' "${label}" >&2) || :
    (printf 'Leaked mock process identity: %s\n' "${TEST_PROCESS_IDENTITIES[@]}" >&2) || :
    cleanup_test_processes || true
    exit 1
}

cleanup_test_processes() {
    local attempt

    find_test_processes || return 70
    ((${#TEST_PROCESS_PIDS[@]} > 0)) || return 0
    signal_test_processes TERM || return 70
    sleep 0.2
    find_test_processes || return 70
    signal_test_processes KILL || return 70
    for ((attempt = 0; attempt < 20; attempt++)); do
        find_test_processes || return 70
        ((${#TEST_PROCESS_PIDS[@]} == 0)) && return 0
        sleep 0.05
    done
    return 70
}

create_mock_test_root() {
    local visible_identity held_identity current_identity

    TEST_ROOT=$(mktemp -d) || return 70
    # Keep the admitted inode alive until cleanup; a pathname alone cannot
    # distinguish our directory from a replacement at the same location.
    if [[ ${TEST_ROOT} != /* || ${TEST_ROOT} == / || -L ${TEST_ROOT} ]] \
        || ! visible_identity=$(stat -c '%d:%i:%u:%a' -- "${TEST_ROOT}") \
        || ! exec {TEST_ROOT_FD}<"${TEST_ROOT}" \
        || ! held_identity=$(stat -Lc '%d:%i:%u:%a' -- "/proc/self/fd/${TEST_ROOT_FD}") \
        || ! current_identity=$(stat -c '%d:%i:%u:%a' -- "${TEST_ROOT}") \
        || [[ ${visible_identity} != "${held_identity}" ||
            ${current_identity} != "${held_identity}" ||
            ${held_identity} != *":${EUID}:700" || ! -d ${TEST_ROOT} || -L ${TEST_ROOT} ]]; then
        (printf '%s\n' 'TEST ERROR: cannot authenticate the private test root; preserving it.' >&2) || :
        return 70
    fi
    TEST_ROOT_IDENTITY=${held_identity%:*:*}
}

remove_owned_mock_test_root() {
    # Anchor every child operation to the retained root descriptor. Refuse an
    # ambiguous visible root before traversal and again before final removal.
    python3 -I -B - "${TEST_ROOT}" "${TEST_ROOT_IDENTITY}" "${TEST_ROOT_FD}" <<'PY_MOCK_ROOT_CLEANUP'
import os
import shutil
import stat
import sys


def remove_owned_root(path, identity, descriptor):
    expected = tuple(int(part) for part in identity.split(":"))
    if len(expected) != 2 or not os.path.isabs(path) or path == "/":
        raise ValueError("invalid root identity")
    root_fd = int(descriptor)
    held = os.fstat(root_fd)
    if (held.st_dev, held.st_ino) != expected or not stat.S_ISDIR(held.st_mode):
        raise ValueError("root descriptor mismatch")
    if held.st_uid != os.geteuid() or stat.S_IMODE(held.st_mode) != 0o700:
        raise ValueError("root ownership mismatch")
    if not shutil.rmtree.avoids_symlink_attacks:
        raise ValueError("fd-safe cleanup unavailable")
    parent, name = os.path.split(path)
    parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        def require_visible_root():
            visible = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            if not stat.S_ISDIR(visible.st_mode) or (visible.st_dev, visible.st_ino) != expected:
                raise ValueError("visible root mismatch")

        require_visible_root()
        for child in os.listdir(root_fd):
            entry = os.stat(child, dir_fd=root_fd, follow_symlinks=False)
            if stat.S_ISDIR(entry.st_mode):
                shutil.rmtree(child, dir_fd=root_fd)
            else:
                os.unlink(child, dir_fd=root_fd)
        # The traversal never follows a replacement of the root pathname.
        # This final check/rmdir is not an atomic same-UID adversary boundary.
        require_visible_root()
        os.rmdir(name, dir_fd=parent_fd)
    finally:
        os.close(parent_fd)


try:
    remove_owned_root(*sys.argv[1:])
except (OSError, ValueError):
    print("TEST ERROR: test-root cleanup refused; preserving ambiguous or remaining files.", file=sys.stderr)
    sys.exit(70)
PY_MOCK_ROOT_CLEANUP
}

cleanup_test_root() {
    local status=$?

    trap - EXIT HUP INT TERM

    # Only the Bash process that created TEST_ROOT may remove it. A shell copy
    # used by a subshell, timeout wrapper, or asynchronous probe must never
    # destroy the complete test workspace when that copy exits.
    if [[ ${BASHPID} != "${TEST_OWNER_BASHPID}" ]]; then
        exit "${status}"
    fi

    # Before mock initialization no process registry exists yet.
    if [[ ${1:-processes} == processes ]]; then
        if ! cleanup_test_processes; then
            (printf '%s\n' 'TEST ERROR: test-process shutdown unconfirmed; preserving the test root.' >&2) || :
            if ((status == 0)); then
                status=70
            fi
            exec {TEST_ROOT_FD}<&-
            exit "${status}"
        fi
    fi
    if ! remove_owned_mock_test_root; then
        if ((status == 0)); then
            status=70
        fi
    fi
    exec {TEST_ROOT_FD}<&-
    exit "${status}"
}

count_logs() {
    count_retained_log_entries "${XDG_STATE_HOME}/yt-dlp-aria2-downloader" published
}

test_mock_cleanup_owner_guard() {
    printf '%s\n' 'Mock scenario: cleanup-owner-guard'
    (
        trap cleanup_test_root EXIT
        :
    )
    [[ -d ${TEST_ROOT} ]] \
        || fail 'A non-owner Bash process removed the complete test root.'
}

initialize_mock_integration() {
    local managed_mock mocked_command resolved_mock

    trap cleanup_test_root EXIT

    TEST_PROCESS_PIDS=()
    TEST_PROCESS_IDENTITIES=()
    TEST_RESCUE_IDENTITIES=()

    export HOME="${HOME_DIR}"
    export XDG_CONFIG_HOME="${HOME_DIR}/.config"
    export XDG_STATE_HOME="${HOME_DIR}/.local/state"
    export XDG_DATA_HOME="${HOME_DIR}/.local/share"
    export XDG_RUNTIME_DIR="${RUNTIME_DIR}"
    export MOCK_OUTPUT_DIR="${OUTPUT_DIR}"
    export MOCK_LIST_ARGS_LOG="${LIST_ARGS_LOG}"
    export MOCK_RUNTIME_MANAGER_LOG
    export MOCK_MANAGED_YTDLP_PATH="${MOCK_BIN}/yt-dlp"
    export MOCK_MANAGED_DENO_PATH="${MOCK_BIN}/deno"
    export PATH="${MOCK_BIN}:/usr/bin:/bin"
    export YTDLP_ARIA2_SKIP_RUNTIME_UPDATE=1
    export YTDLP_ARIA2_YTDLP_BIN="${MOCK_BIN}/yt-dlp"
    export YTDLP_ARIA2_DENO_BIN="${MOCK_BIN}/deno"

    readonly MOCK_NO_DENO_BIN="${TEST_ROOT}/bin-no-deno"
    mkdir -p -- "${MOCK_NO_DENO_BIN}"
    for managed_mock in yt-dlp aria2c zenity env ffmpeg ffprobe ln mv sed setsid; do
        ln -s -- "${MOCK_BIN}/${managed_mock}" "${MOCK_NO_DENO_BIN}/${managed_mock}"
    done

    for mocked_command in yt-dlp aria2c deno zenity env ffmpeg ffprobe ln mv sed setsid; do
        resolved_mock=$(command -v "${mocked_command}")
        assert_equals "${MOCK_BIN}/${mocked_command}" "${resolved_mock}" \
            "${mocked_command} mock selection"
    done
}
