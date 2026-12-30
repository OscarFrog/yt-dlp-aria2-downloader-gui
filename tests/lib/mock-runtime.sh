#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/lib/mock-runtime.sh
# Purpose     : Qualify runtime admission, capabilities, and media validation errors.
# ==============================================================================

# Caller-owned globals: declare names without assigning values or changing
# their existing readonly/export/array attributes, including function sourcing.
declare -g \
    TEST_ROOT OUTPUT_DIR MOCK_RUNTIME_MANAGER_LOG \
    MANAGED_ENGINE_UNDER_TEST ASSERT_OUTPUT ASSERT_STDOUT ASSERT_STDERR PROJECT_DIR \
    MOCK_ARIA2_ARG_LOG MOCK_ARG_LOG MOCK_POST_CALL_LOG MOCK_NO_DENO_BIN \
    MOCK_PLAN_ARG_LOG MOCK_PLAN_CALL_LOG \
    MOCK_BIN GUI_UNDER_TEST HOME_DIR \
    MOCK_GROUP

# Sourced by mock-integration.sh in the same Bash process. Helpers and tests
# share its PROJECT_DIR, private TEST_ROOT paths, command doubles and assertions;
# invocation remains under the entry point's options, traps and group dispatch.

test_mock_managed_runtime_attestation() {
    local deno_control_log="${TEST_ROOT}/managed-deno-control.log"
    local ytdlp_control_log="${TEST_ROOT}/managed-ytdlp-control.log"
    local variant reference
    local root="${MANAGED_ENGINE_UNDER_TEST%/*}/runtime=été test"
    local reply="${MOCK_RUNTIME_MANAGER_LOG}.reply" sent="${MOCK_RUNTIME_MANAGER_LOG}.sent"
    local proof neighbor held status=0
    local -a runtime_manager_arguments=()

    # A managed launch consumes one runtime-manager attestation and must not
    # repeat the yt-dlp/Deno discovery commands already covered by that proof.
    prepare_argument_log 'managed-runtime-attestation'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
    : >"${MOCK_RUNTIME_MANAGER_LOG}"
    : >"${ytdlp_control_log}"
    : >"${deno_control_log}"
    assert_status 0 'managed runtime attestation initializes the engine' \
        env -u YTDLP_ARIA2_SKIP_RUNTIME_UPDATE \
        -u YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE \
        MOCK_YTDLP_CONTROL_LOG="${ytdlp_control_log}" \
        MOCK_DENO_CONTROL_LOG="${deno_control_log}" \
        "${MANAGED_ENGINE_UNDER_TEST}" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://example.com/watch?v=managed-attestation'
    read_arguments "${MOCK_RUNTIME_MANAGER_LOG}" runtime_manager_arguments
    assert_equals '2' "${#runtime_manager_arguments[@]}" \
        'managed runtime preparation argument count'
    assert_equals 'prepare' "${runtime_manager_arguments[0]}" \
        'managed runtime preparation command'
    assert_equals 'update' "${runtime_manager_arguments[1]}" \
        'managed runtime preparation action'
    [[ ! -s ${ytdlp_control_log} ]] \
        || fail 'managed engine repeated yt-dlp version/help discovery after attestation'
    [[ ! -s ${deno_control_log} ]] \
        || fail 'managed engine repeated Deno version discovery after attestation'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'managed-runtime-old-version'
    assert_status 1 'managed attestation cannot bypass the engine minimum version' \
        env -u YTDLP_ARIA2_SKIP_RUNTIME_UPDATE \
        YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE=0 \
        MOCK_MANAGED_YTDLP_VERSION=2026.06.08 \
        "${MANAGED_ENGINE_UNDER_TEST}" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://example.com/watch?v=managed-old-version'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'yt-dlp 2026.06.09 or later is required' \
        'managed runtime minimum-version diagnostic'

    for variant in unsupported nul missing-lf extra-lf key-case mismatch; do
        prepare_argument_log "managed-runtime-malformed-attestation-${variant}"
        : >"${MOCK_RUNTIME_MANAGER_LOG}"
        : >"${sent}"
        # Keep the first four fields and both executables valid except in
        # the truncated case. Preserve injected NUL and final LF in files.
        {
            if [[ ${variant} != unsupported ]]; then
                printf '%s\n' 'runtime-contract=1' "yt-dlp-path=${root}/yt-dlp/2026.06.09/yt-dlp_linux" \
                    'yt-dlp-version=2026.06.09' "deno-path=${root}/deno/2.3.0/deno"
            fi
            case ${variant} in
                unsupported) printf 'runtime-contract=unsupported\n' ;;
                nul) printf 'deno-ver\0sion=2.3.0\n' ;;
                missing-lf) printf 'deno-version=2.3.0' ;;
                extra-lf) printf 'deno-version=2.3.0\n\n' ;;
                key-case) printf 'Deno-version=2.3.0\n' ;;
                mismatch) printf 'deno-version=2.3.1\n' ;;
                *) test_error 'Unknown runtime attestation fixture.' ;;
            esac
        } >"${reply}"
        reference=$(capture_empty_mock_logs "${MOCK_PLAN_CALL_LOG}" "${MOCK_POST_CALL_LOG}")
        assert_status 69 "malformed managed runtime attestation: ${variant}" \
            env -u YTDLP_ARIA2_SKIP_RUNTIME_UPDATE \
            YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE=0 \
            MOCK_RUNTIME_ATTESTATION_MALFORMED=1 \
            bash -O nocasematch "${MANAGED_ENGINE_UNDER_TEST}" \
            --output-dir "${OUTPUT_DIR}" \
            -- 'https://example.com/watch?v=managed-malformed-attestation'
        assert_text_contains "${ASSERT_OUTPUT}" \
            'managed runtime attestation is malformed or unsupported' \
            "attestation parser diagnostic: ${variant}"
        read_arguments "${MOCK_RUNTIME_MANAGER_LOG}" runtime_manager_arguments
        assert_equals '2' "${#runtime_manager_arguments[@]}" 'offline preparation argument count'
        assert_equals 'prepare' "${runtime_manager_arguments[0]}" 'offline preparation command'
        assert_equals 'require' "${runtime_manager_arguments[1]}" 'offline preparation action'
        if [[ ! -s ${sent} ]] || ! cmp -s -- "${reply}" "${sent}"; then
            test_error "Cannot confirm the emitted attestation: ${variant}"
        fi
        assert_mock_logs_stayed_empty "${reference}" "invalid attestation reached yt-dlp: ${variant}" \
            "${MOCK_PLAN_CALL_LOG}" "${MOCK_POST_CALL_LOG}"
    done

    # A failed allocator can print the name of an existing, plausible capture.
    # Keep it empty and single-linked so metadata alone cannot detect failure.
    proof=$(mktemp -d --tmpdir="${TEST_ROOT}" 'attestation-refusal.XXXXXXXX') \
        || test_error 'Cannot prepare the attestation allocator fixture.'
    mkdir -m 700 -- "${proof}/yt-dlp-aria2-downloader-${EUID}"
    neighbor=$(mktemp --tmpdir="${proof}/yt-dlp-aria2-downloader-${EUID}" '.runtime-attestation.XXXXXXXX') \
        || test_error 'Cannot prepare the neighboring attestation.'
    exec {held}<"${neighbor}" || test_error 'Cannot retain the neighboring attestation.'
    cat >"${proof}/mktemp" <<'EOF_ATTESTATION_FAILURE'
#!/usr/bin/env bash
set -euo pipefail
candidate=${MOCK_ATTESTATION_NEIGHBOR:?}
[[ $# == 2 && $1 == "--tmpdir=${candidate%/*}" && $2 == .runtime-attestation.XXXXXXXX ]] || exit 91
printf '%s\n' "${candidate}"
printf '%s\n' "${candidate}" >>"${XDG_RUNTIME_DIR:?}/injected"
exit 17
EOF_ATTESTATION_FAILURE
    chmod 700 -- "${proof}/mktemp"
    : >"${proof}/manager"
    : >"${proof}/stdout"
    reference=$(capture_empty_mock_logs "${proof}/manager" "${proof}/stdout") || exit "$?"
    env -u YTDLP_ARIA2_SKIP_RUNTIME_UPDATE YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE=0 \
        PATH="${proof}:${PATH}" XDG_RUNTIME_DIR="${proof}" \
        MOCK_RUNTIME_MANAGER_LOG="${proof}/manager" MOCK_ATTESTATION_NEIGHBOR="${neighbor}" \
        "${MANAGED_ENGINE_UNDER_TEST}" --output-dir "${OUTPUT_DIR}" \
        -- 'https://example.com/watch?v=managed-allocation' {held}<&- \
        >"${proof}/stdout" 2>"${proof}/stderr" || status=$?
    assert_mock_receipt "${proof}/injected" "${neighbor}" 'failed attestation allocation'
    assert_equals 70 "${status}" 'attestation allocation refusal'
    assert_mock_receipt "${proof}/stderr" 'Error: unable to create the private runtime attestation file.' \
        'attestation allocation diagnostic'
    assert_mock_logs_stayed_empty "${reference}" 'Failed allocation reached the manager or emitted stdout.' \
        "${proof}/manager" "${proof}/stdout"
    [[ -f ${neighbor} && ! -L ${neighbor} && ${neighbor} -ef /proc/self/fd/${held} && ! -s ${neighbor} ]] \
        || fail 'The failed allocation removed, replaced or wrote the neighboring attestation.'
    exec {held}<&- || test_error 'Cannot close the neighboring attestation.'
    assert_path_mode "${neighbor}" 600 'neighboring attestation permissions'
}

test_mock_runtime_version_formats() {
    local compatible_ytdlp_version

    # Scenario group: runtime version and capability handling.
    for compatible_ytdlp_version in \
        '2026.06.09.20260727' \
        '2026.06.09-1.fc44' \
        '2026.06.09+custom'; do
        rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
        prepare_argument_log "version-${compatible_ytdlp_version//[^[:alnum:]]/_}"
        assert_status 0 "compatible yt-dlp version ${compatible_ytdlp_version}" \
            env MOCK_YTDLP_VERSION="${compatible_ytdlp_version}" \
            "${PROJECT_DIR}/src/download-video.sh" \
            --output-dir "${OUTPUT_DIR}" \
            -- 'https://example.com/watch?v=version-suffix'
    done
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    assert_status 1 'unparseable yt-dlp version is rejected clearly' \
        env MOCK_YTDLP_VERSION=not-a-version \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://example.com/watch?v=bad-version'
    assert_text_contains "${ASSERT_OUTPUT}" 'unable to parse the yt-dlp version: not-a-version.' \
        'unparseable yt-dlp diagnostic'
}

test_mock_runtime_worker_failure() {
    local escalated_timeout_probe_result invalid_probe_result timeout_probe_result

    prepare_argument_log 'forbidden-external-diagnostic-redaction'
    # Never include captured bytes in an assertion, even on a wrong exit status.
    python3 -I -B - "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=redacted-external-diagnostic' <<'PY_PLAN_REDACTION'
import os
import subprocess
import sys

result = subprocess.run(sys.argv[1:], stdin=subprocess.DEVNULL, capture_output=True,
                        env=dict(os.environ, MOCK_PLAN_EXIT_STATUS='1', MOCK_FORBIDDEN_EXTERNAL_ERROR='1'))
label = bytes.fromhex('7868616d73746572')
if label in result.stdout.lower() or label in result.stderr.lower():
    raise SystemExit('FAIL: private diagnostic output escaped the filter')
if result.returncode != 1:
    raise SystemExit('FAIL: unexpected planning status')
receipt = b'[MOCK_PLAN_DIAGNOSTIC_READ]\n'
diagnostic = b'[YTDLP_DIAGNOSTIC] yt-dlp reported an external diagnostic; details withheld for privacy.\n'
records = b'\n' + result.stderr
if result.stderr.count(receipt) != 1 or b'\n' + receipt not in records:
    raise SystemExit('FAIL: missing or repeated diagnostic filter input')
if result.stderr.count(diagnostic) != 2 or receipt + diagnostic * 2 not in result.stderr:
    raise SystemExit('FAIL: expected two controlled diagnostics after the private input')
prefix = b'[ENGINE_PLAN] Format planning failed.'
lines = result.stderr.split(b'\n')
context = [line for line in lines if line.startswith(prefix)]
if (len(context) != 1 or lines[-1].startswith(prefix)
        or b'does not distinguish access, network or format-selection problems' not in context[0]
        or b'Review the diagnostic output before retrying.' not in context[0]):
    raise SystemExit('FAIL: missing planning context')
PY_PLAN_REDACTION

    prepare_argument_log 'immediate-worker-failure'
    assert_status 23 'an immediate yt-dlp failure preserves its real status' \
        env MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_YTDLP_EXIT_STATUS=23 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=immediate-worker-failure'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'Download failed with exit code 23.' \
        'immediate worker status diagnostic'
    assert_text_contains "${ASSERT_OUTPUT}" '[ENGINE_DOWNLOAD] Media transfer failed.' \
        'transfer failure identifies its operation'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'does not distinguish access, network or format-selection problems' \
        'transfer status is not treated as a specific external cause'
    assert_text_contains "${ASSERT_OUTPUT}" 'Review the diagnostic output before retrying.' \
        'transfer failure requests inspection before another attempt'

    prepare_argument_log 'ffprobe-validation-failure'
    invalid_probe_result="${TEST_ROOT}/invalid-probe-result.txt"
    assert_status 65 'a media file rejected by FFprobe is not published as success' \
        env MOCK_FFPROBE_EXIT_STATUS=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        --result-file "${invalid_probe_result}" \
        -- 'https://example.com/watch?v=invalid-probe'
    assert_mock_result_absent "${invalid_probe_result}" \
        'A result file was published after FFprobe validation failed.'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'final media file failed validation' \
        'FFprobe failure diagnostic'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'Media validation reason: probe-error' \
        'FFprobe failure bounded reason'
    assert_text_contains "${ASSERT_OUTPUT}" \
        '[MEDIA_VALIDATION] The media contents could not be verified.' \
        'FFprobe failure advice follows the verified reason'
    assert_text_contains "${ASSERT_OUTPUT}" 'Inspect the reported media location before retrying.' \
        'FFprobe failure preserves the need for inspection'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'ffprobe-validation-timeout'
    timeout_probe_result="${TEST_ROOT}/timeout-probe-result.txt"
    assert_status 65 'FFprobe status 124 keeps the timeout reason' \
        env MOCK_FFPROBE_EXIT_STATUS=124 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        --result-file "${timeout_probe_result}" \
        -- 'https://example.com/watch?v=timeout-probe'
    assert_mock_result_absent "${timeout_probe_result}" \
        'A result file was published after FFprobe status 124.'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'Media validation reason: probe-timeout' \
        'FFprobe status 124 bounded reason'
    assert_text_contains "${ASSERT_OUTPUT}" \
        '[MEDIA_VALIDATION] FFprobe validation stopped. A timeout or an early process exit is possible.' \
        'status 124 keeps the timeout reason without claiming that the deadline expired'
    assert_text_not_contains "${ASSERT_OUTPUT}" \
        'exceeded its time limit' \
        'an immediate FFprobe exit 124 must not establish a deadline overrun'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'ffprobe-validation-escalated-timeout'
    escalated_timeout_probe_result="${TEST_ROOT}/escalated-timeout-probe-result.txt"
    assert_status 65 'FFprobe status 137 keeps the timeout reason' \
        env MOCK_FFPROBE_EXIT_STATUS=137 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        --result-file "${escalated_timeout_probe_result}" \
        -- 'https://example.com/watch?v=escalated-timeout-probe'
    assert_mock_result_absent "${escalated_timeout_probe_result}" \
        'A result file was published after FFprobe status 137.'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'Media validation reason: probe-timeout' \
        'FFprobe status 137 bounded reason'
    assert_text_contains "${ASSERT_OUTPUT}" \
        '[MEDIA_VALIDATION] FFprobe validation stopped. A timeout or an early process exit is possible.' \
        'status 137 keeps the timeout reason without claiming that the deadline expired'
    assert_text_not_contains "${ASSERT_OUTPUT}" \
        'exceeded its time limit' \
        'an immediate FFprobe exit 137 must not establish a deadline overrun'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    # Exercise diagnostic boundaries without launching another media engine.
    # Existing scenarios above cover actual transport and FFprobe failures.
    python3 -I -B - "${PROJECT_DIR}/src/download-video.sh" "${TEST_ROOT}" \
        "${PROJECT_DIR}/src/private-aria2-plan.py" <<'PY_ENGINE_DIAGNOSTICS'
import json
from pathlib import Path
import subprocess
import sys

source = Path(sys.argv[1]).read_text().rsplit('\nmain "$@"', 1)[0]
root = Path(sys.argv[2]) / 'engine-diagnostic-boundaries'
root.mkdir(mode=0o700)

def run(program, *arguments):
    return subprocess.run(['bash', '-s', '--', str(root), *map(str, arguments)],
                          input=source + program, text=True, capture_output=True, timeout=5)

capture_probe = r'''
case_root=$1/$2
PRIVATE_ARIA2_METADATA=$case_root/private-probe
PROCESS_SUPERVISOR=fixture-supervisor
DOWNLOAD_STATUS=$3
worker_status=$4
dispatch_status=$5
REQUESTED_EXIT_STATUS=$6
operation=$7
run_supervised_command() {
    printf '%s\0' "$@" >"$case_root/called"
    printf 'fixture output\n'
    DOWNLOAD_STATUS=$worker_status
    return "$dispatch_status"
}
status=0
case $operation in
    raw) capture_media_probe -v error 'local media' || status=$? ;;
    summary) probe_media_summary value 'local media' || status=$? ;;
    duration)
        value=old
        probe_duration_microseconds value 'local media' || status=$?
        printf '<%s>\n' "$value"
        ;;
    tail) validate_stream_tail_reaches_target 'local media' a:0 0 5 || status=$? ;;
esac
exit "$status"
'''
for label, prepare, previous, worker, dispatch, signal_status, operation, expected in (
    ('missing-output', False, 0, 0, 0, '', 'raw', 1),
    ('missing-with-old-failure', False, 124, 0, 0, '', 'raw', 1),
    ('missing-and-cancelled', False, 0, 0, 0, '143', 'raw', 143),
    ('success', True, 125, 0, 0, '', 'raw', 0),
    ('worker', True, 0, 124, 0, '', 'raw', 124),
    ('dispatch', True, 0, 0, 23, '', 'raw', 23),
    ('cancelled', True, 0, 124, 0, '130', 'raw', 130),
    ('summary-missing', False, 0, 0, 0, '', 'summary', 1),
    ('duration-missing', False, 0, 0, 0, '', 'duration', 0),
    ('tail-missing', False, 0, 0, 0, '', 'tail', 2),
):
    case_root = root / label
    case_root.mkdir(mode=0o700)
    output = case_root / 'private-probe' / 'probe.json'
    if prepare:
        output.parent.mkdir(mode=0o700)
    result = run(capture_probe, label, previous, worker, dispatch, signal_status, operation)
    called = case_root / 'called'
    assert result.returncode == expected, (label, result.returncode, expected)
    assert result.stdout == ('<>\n' if operation == 'duration' else ''), label
    assert str(output) not in result.stderr, (label, 'capture pathname was printed')
    if prepare:
        assert called.read_bytes().split(b'\0') == [
            b'python3', b'-I', b'-B', b'fixture-supervisor', b'--timeout', b'15', b'--grace', b'2',
            b'--', b'ffprobe', b'-v', b'error', b'local media', b'',
        ], label
        assert output.read_bytes() == b'fixture output\n', label
    else:
        assert not called.exists() and not output.exists(), label

# A child can be interrupted without a shutdown request on the engine.
# Stop at the actual probe or parser boundary, before ordinary failures
# become an empty duration, missing summary or unusable stream tail.
interrupted_probe = r'''
PRIVATE_ARIA2_METADATA=$1
PROCESS_SUPERVISOR=supervisor
stage=$2 fault=$3 rc=$4
REQUESTED_EXIT_STATUS=$5
exec 3>&1
run_supervised_command() {
    [[ $1 == python3 && $4 == supervisor && $9 == -- && ${10} == ffprobe && ${!#} == clip ]] || exit 81
    printf 'probe\n' >&3
    DOWNLOAD_STATUS=0
    if [[ $fault == probe ]]; then DOWNLOAD_STATUS=$rc; fi
}
python3() {
    [[ $1 == -I && $2 == -B && $3 == -c && $fault == parser ]] || exit 82
    printf 'parser\n' >&3
    return "$rc"
}
# Match final validation. Errexit could turn a plain return into a false pass.
set +e
case $stage in
    summary) probe_media_summary value clip ;;
    duration) probe_duration_microseconds value clip ;;
    tail) validate_stream_tail_reaches_target clip a:0 0 5 ;;
esac
exit 83
'''
for stage in ('summary', 'duration', 'tail'):
    for boundary in (('probe',) if stage == 'duration' else ('probe', 'parser')):
        for status in (129, 130, 143):
            result = run(interrupted_probe, stage, boundary, status, '')
            trace = 'probe\n' if boundary == 'probe' else 'probe\nparser\n'
            assert (result.stdout, result.returncode, result.stderr) == (trace, status, ''), (
                stage, boundary, status, result)
result = run(interrupted_probe, 'summary', 'probe', 143, 130)
assert (result.stdout, result.returncode, result.stderr) == ('probe\n', 130, ''), result

tail_probe = r'''
PROBE_OUTPUT_FILE=$1/packets.json
capture_media_probe() { return 0; }
validate_stream_tail_reaches_target unused V:0 0 5
'''
for payload, status in (({"packets": []}, 1), ({}, 2), ({"packets": [None]}, 2),
                        ({"packets": {}}, 2), ([], 2),
                        ({"packets": [{"pts_time": "5"}, None]}, 2),
                        ({"packets": [{"pts_time": "1e1000000"}]}, 2),
                        ({"packets": [{"pts_time": "4.99999999999999999999999999999"}]}, 1),
                        ({"packets": [{"pts_time": "4.75", "duration_time": "0.25"}]}, 0)):
    (root / 'packets.json').write_text(json.dumps(payload))
    result = run(tail_probe)
    assert result.returncode == status and not result.stderr, ('packet parser', status, result)

summary_probe = r'''
PROBE_OUTPUT_FILE=$1/summary.json
capture_media_probe() { return 0; }
summary=unchanged
if probe_media_summary summary unused; then status=0; else status=$?; fi
printf '%s' "${summary}"
exit "${status}"
'''
audio = {"codec_type": "audio"}
video = {"codec_type": "video", "disposition": {"attached_pic": 0}}
cover = {"codec_type": "video", "disposition": {"attached_pic": 1}}
for payload, status, expected in (
    ({"streams": [video, audio]}, 0, "true true - -"),
    ({"streams": [video, audio], "format": {}}, 0, "true true - -"),
    ({"streams": [video, audio], "format": {"duration": "N/A"}}, 0, "true true - -"),
    *(({"streams": [video, audio], "format": value}, 1, "unchanged")
      for value in ("invalid", "", None, False, 0, [], [{}])),
    ({"streams": [cover, audio]}, 0, "false true - -"),
    ({"streams": [video, cover, audio]}, 0, "true true - -"),
    ({"streams": [cover, video, audio]}, 0, "true true - -"),
    ({"streams": [video, audio, None]}, 1, "unchanged"),
    ({"streams": [video, audio, {"codec_type": "video", "disposition": {}}]}, 1, "unchanged"),
    ({"streams": [{"codec_type": "video"}, audio]}, 1, "unchanged"),
    ({"streams": [{"codec_type": "video", "disposition": "invalid"}, audio]}, 1, "unchanged"),
    *(({"streams": [{"codec_type": "video", "disposition": {"attached_pic": value}}, audio]}, 1, "unchanged")
      for value in ("1", False, 1.0, 2, None)),
    ({"streams": [{"codec_type": "audio"}], "format": {"duration": "1.25"}},
     0, "false true - 1250000"),
    ({"format": {"start_time": "-1e1000000", "duration": "1e1000000"}}, 0, "false false - -"),
    ({"format": {"duration": "9000000000000.000000000000000001"}}, 0, "false false - -"),
    ({"format": {"start_time": "-2.99999999999999999999999999999",
                 "duration": "2.99999999999999999999999999999"}}, 0, "false false -2999999 2999999"),
    ([], 1, "unchanged"), (None, 1, "unchanged"), ("invalid", 1, "unchanged"),
    (5, 1, "unchanged"), (True, 1, "unchanged"),
):
    (root / 'summary.json').write_text(json.dumps(payload))
    result = run(summary_probe)
    assert (result.returncode, result.stdout, result.stderr) == (status, expected, ""), (
        'summary parser', type(payload).__name__, result.returncode, result.stdout,
        'AttributeError' in result.stderr, 'Traceback' in result.stderr)

duration_probe = r'''
PROBE_OUTPUT_FILE=$1/duration.txt
capture_media_probe() {
    printf '%s\0' "$@" >"$PROBE_OUTPUT_FILE.called"
}
value=previous
probe_duration_microseconds value unused
printf '<%s>\n' "$value"
'''
for record, expected in (
    # The unnormalized seconds alone exceed the digit count of the bound.
    (b'00000000000000000008.0000099\n', '8000009'),
    (b'8999999999999.9999999\n', '8999999999999999999'),
    (b'9000000000000.0000000\n', '9000000000000000000'),
    (b'9000000000000.000001\n', ''), (b'9000000000000.0000001\n', ''),
    (b'1\x002\n', ''), (b'12\x00\n', ''), (b'2.3\n1.5\n', ''),
    (b'1.5', ''), (b'0,1\n', ''), (b'N/A\n', ''),
):
    (root / 'duration.txt').write_bytes(record)
    called = root / 'duration.txt.called'
    called.unlink(missing_ok=True)
    result = run(duration_probe)
    assert called.read_bytes().split(b'\0') == [
        b'-v', b'error', b'-show_entries', b'format=duration', b'-of',
        b'default=noprint_wrappers=1:nokey=1', b'unused', b'',
    ], record
    assert (result.returncode, result.stdout, result.stderr) == (
        0, f'<{expected}>\n', ''), (record, result)

lost_probe = r'''
case_dir=$1/$2
operation=$2
PROBE_OUTPUT_FILE=$case_dir/missing
capture_media_probe() {
    printf '%s\n' "${6:-none}" >>"$case_dir/calls"
    case ${6:-} in
        V:0) PROBE_OUTPUT_FILE=$case_dir/video ;;
        a:0) PROBE_OUTPUT_FILE=$case_dir/audio ;;
    esac
    return 0
}
value=previous
status=0
case $operation in
    summary) probe_media_summary value unused || status=$? ;;
    duration) probe_duration_microseconds value unused ;;
    *)
        set +e
        VIDEO_TAIL_USES_AUDIO=true
        validate_media_tail_consistency unused video 0 6000000
        status=$?
        set -e
        value=$MEDIA_TAIL_VALIDATION_REASON/$VIDEO_TAIL_USES_AUDIO
        ;;
esac
printf '<%s>\n' "$value"
exit "$status"
'''
for operation, expected_status, expected_value, selectors in (
    ('summary', 1, 'previous', ['json']),
    ('duration', 0, '', ['default=noprint_wrappers=1:nokey=1']),
    ('lost-video', 1, 'probe-tail-error/false', ['V:0']),
    ('incomplete-video', 1, 'probe-tail-error/false', ['V:0']),
    ('short-video', 0, '/true', ['V:0', 'a:0']),
    ('lost-audio', 1, 'probe-tail-error/false', ['V:0', 'a:0']),
    ('empty-video', 0, '/true', ['V:0', 'a:0']),
    ('complete-video', 0, '/false', ['V:0']),
):
    directory = root / operation
    directory.mkdir(mode=0o700)
    if operation.endswith('-video'):
        (directory / 'audio').write_text('{"packets":[{"pts_time":"5"}]}', encoding='ascii')
    if operation in ('short-video', 'lost-audio'):
        (directory / 'video').write_text('{"packets":[{"pts_time":"4.999999"}]}', encoding='ascii')
    elif operation == 'empty-video':
        (directory / 'video').write_text('{"packets":[]}', encoding='ascii')
    elif operation == 'complete-video':
        (directory / 'video').write_text('{"packets":[{"pts_time":"5"}]}', encoding='ascii')
    elif operation == 'incomplete-video':
        (directory / 'video').write_text('{}', encoding='ascii')
    result = run(lost_probe, operation)
    assert (directory / 'calls').read_text(encoding='ascii').splitlines() == selectors, operation
    assert (result.returncode, result.stdout, result.stderr) == (
        expected_status, f'<{expected_value}>\n', ''), (operation, result)

terminal = r'''
fixture_status=$2
fixture_call=$5
SHUTDOWN_REQUESTED=$4
MACHINE_PROGRESS=true
URL='https://example.invalid/PRIVATE_ENGINE_DIAGNOSTIC'
PRIVATE_ARIA2_METADATA=$1
PRIVATE_ARIA2_PLAN=$1/plan.json
YT_DLP_OPTIONS=()
YTDLP_BIN=unused
YTDLP_BATCH_FILE_TMP=$1/url
run_supervised_ytdlp() {
    printf '%s\0' "$@" >>"${fixture_call}"
    DOWNLOAD_STATUS=${fixture_status}
}
normalize_successful_path_record() { exit 99; }
if [[ $3 == plan ]]; then
    DOWNLOAD_STATUS=0
    plan_selected_transport
else
    DOWNLOAD_STATUS=${fixture_status}
    finalize_download
fi
'''
for phase, identifier, legacy in (
    ('plan', '[ENGINE_PLAN]', 'Download failed during format planning with exit code'),
    ('transfer', '[ENGINE_DOWNLOAD]', 'Download failed with exit code'),
):
    for status, requested in ((23, 'false'), (129, 'false'), (130, 'false'),
                              (143, 'false'), (23, 'true')):
        call = root / f'terminal-call-{phase}-{status}-{requested}'
        assert not call.exists(), 'stale terminal fixture receipt'
        result = run(terminal, status, phase, requested, call)
        if phase == 'plan':
            assert call.is_file(), 'planning never invoked the fixture worker'
            assert call.read_bytes().split(b'\0') == [
                b'unused', b'--skip-download', b'--no-clean-info-json', b'--dump-single-json',
                b'--ffmpeg-location', bytes(root), b'--batch-file', bytes(root / 'url'), b'',
            ], 'unexpected planning worker arguments or call count'
        else:
            assert not call.exists(), 'finalizing a prior transfer reran the worker'
        assert result.returncode == status, 'diagnostic changed the failure status'
        assert not result.stdout, 'human diagnostic contaminated machine stdout'
        assert f'{legacy} {status}.' in result.stderr, 'legacy status line changed'
        assert 'PRIVATE_ENGINE_DIAGNOSTIC' not in result.stderr, 'diagnostic leaked request data'
        if status == 23 and requested == 'false':
            assert identifier in result.stderr, 'missing diagnostic operation ID'
            assert 'does not distinguish access, network or format-selection problems' in result.stderr
            assert 'Review the diagnostic output before retrying.' in result.stderr
        else:
            assert identifier not in result.stderr, 'cancellation received new failure advice'
        assert 'Download completed successfully.' not in result.stderr, 'failure claimed success'

catalogue = r'''
PRIVATE_ARIA2_METADATA=$1
PRIVATE_ARIA2_PLAN=$1/plan.json
PROCESS_SUPERVISOR=unused
ARTE_TRACKS_HELPER=unused
MACHINE_PROGRESS=false
fixture_status=$2
fixture_request=$3
run_supervised_command() {
    [[ ${14} == catalogue ]] || exit 98
    printf 'called\n'
    DOWNLOAD_STATUS=$fixture_status
    if [[ -n $fixture_request ]]; then
        SHUTDOWN_REQUESTED=true
        REQUESTED_EXIT_STATUS=$fixture_request
    fi
}
python3() { exit 97; }
prepare_arte_selection
exit 99
'''
for worker, request, expected in ((65, '', 65), (129, '', 129), (143, '', 143), (0, 130, 130), (65, 130, 130)):
    result = run(catalogue, worker, request)
    assert result.stdout.splitlines()[-1:] == ['called'], result
    assert result.returncode == expected, result
    assert result.stderr == ('Error: track analysis failed; no media was downloaded.\n' if expected == 65 else ''), result

subtitle_summary = r'''
PRIVATE_ARIA2_METADATA=$1
PRIVATE_ARIA2_PLAN=$1/plan.json
OUTPUT_DIR=$1 FINAL_OUTPUT_DIR=$1 FINAL_OUTPUT_IDENTITY=unused
RESOURCE_STATE_FILE=unused MODE=video MACHINE_PROGRESS=false
ARTE_EXPECTATION=unused ARTE_TRACKS_HELPER=tracks PRIVATE_ARIA2_HELPER=plan
YT_DLP_OPTIONS=() YTDLP_BIN=unused PROCESS_SUPERVISOR=unused ARTE_SUBTITLES_HELPER=subtitles
python3() {
    case "$3 $4" in
        'tracks check-replay' | 'plan check-native-final') return 0 ;;
        'tracks subtitle-languages') printf 'fr\n' ;;
        *) exit 98 ;;
    esac
}
run_supervised_ytdlp() { DOWNLOAD_STATUS=0; }
run_supervised_command() {
    [[ ${13} == subtitles && ${14} == build ]] || exit 97
    printf 'summary unavailable after saving reference\n' >&2
    DOWNLOAD_STATUS=65
}
prepare_arte_subtitles
exit 99
'''
result = run(subtitle_summary)
assert result.returncode == 65, result
assert result.stderr.splitlines() == [
    'summary unavailable after saving reference',
    'Error: subtitle preparation did not complete. No video or audio was downloaded.',
], result

media = root / 'retained.media'
media.write_bytes(b'unchanged retained fixture')
(root / 'path-record').write_text(str(media) + '\n')
# The real supervisor's signal delivery/quiescence is covered separately.
# At this boundary its completed cancellation must escape the caller's ordinary
# validation-refusal handler, including source, remux and final validation.
arte_cancellation = r'''
fixture_status=$2
PRIVATE_ARIA2_METADATA=$1
PROCESS_SUPERVISOR=unused
ARTE_MEDIA_HELPER=$1/must-not-run
ARTE_COMPONENT_RECORDS=$1/components
ARTE_SUBTITLE_REFERENCE=$1/reference
ARTE_EXPECTATION=$1/expected
PRIVATE_ARIA2_PLAN=$1/plan.json
fixture_requested=$4
run_supervised_command() {
    DOWNLOAD_STATUS=${fixture_status}
    SHUTDOWN_REQUESTED=${fixture_requested}
    REQUESTED_EXIT_STATUS=${fixture_status}
}
validate_arte_media_file "$1/retained.media" "$3" || {
    printf 'validation refusal %s\n' "${FINAL_MEDIA_VALIDATION_REASON}" >&2
    exit 65
}
exit 99
'''
for phase in ('source', 'remux', 'final'):
    for status in (129, 130, 143):
        for requested in ('true', 'false'):
            result = run(arte_cancellation, status, phase, requested)
            assert result.returncode == status, ('ARTE validation lost cancellation', phase, status, result.stderr)
            assert not result.stdout and not result.stderr, 'ARTE cancellation became a media validation failure'
            assert media.read_bytes() == b'unchanged retained fixture', 'ARTE cancellation changed retained media'
    for status, reason in ((23, 'track-validation'), (124, 'probe-timeout'), (137, 'probe-timeout')):
        result = run(arte_cancellation, status, phase, 'false')
        assert result.returncode == 65 and not result.stdout, (phase, status, result)
        assert result.stderr == f'validation refusal {reason}\n', (phase, status, result.stderr)
        assert media.read_bytes() == b'unchanged retained fixture'

validation = r'''
fixture_reason=$2
PATH_RECORD_FD_PATH=$1/path-record
MODE=video
MACHINE_PROGRESS=true
HLS_SOURCE_TO_CLEAN=''
if [[ ${fixture_reason} == missing-audio ]]; then
    HLS_SOURCE_TO_CLEAN=$1/source.mp4
fi
if [[ ${fixture_reason} == track-probe ]]; then
    ARTE_ENABLED=true
    ARTE_COMPONENT_RECORDS=$1/components
    ARTE_EXPECTATION=$1/expected
    PRIVATE_ARIA2_METADATA=$1
    PROCESS_SUPERVISOR=unused
    ARTE_MEDIA_HELPER=$1/must-not-run
    fixture_status=$3
    run_supervised_command() { DOWNLOAD_STATUS=$fixture_status; }
elif [[ ${fixture_reason} == probe-error ]]; then
    PROBE_OUTPUT_FILE=$1/invalid-cover.json
    RESULT_FILE=$1/invalid-cover.result
    probe_media=$1/retained.media
    capture_media_probe() {
        [[ $# == 7 && $1 == -v && $2 == error && $3 == -show_entries &&
            $4 == format=start_time,duration:stream=codec_type:stream_disposition=attached_pic &&
            $5 == -of && $6 == json && $7 == "${probe_media}" ]] || exit 81
        [[ ! -e ${PROBE_OUTPUT_FILE} && ! -L ${PROBE_OUTPUT_FILE} ]] || exit 84
        printf '%s\n' '{"streams":[{"codec_type":"video","disposition":{"attached_pic":"1"}},{"codec_type":"audio"}]}' \
            >"${PROBE_OUTPUT_FILE}" || exit 82
    }
    validate_media_tail_consistency() { exit 83; }
else
    validate_final_media_file() { FINAL_MEDIA_VALIDATION_REASON=${fixture_reason}; return 1; }
fi
validate_and_publish_result
'''
for reason, explanation in (
    ('missing-or-empty-file', 'the file is missing or empty'),
    ('missing-audio', 'no audio stream'),
    ('missing-content-video', 'no content video stream'),
    ('unexpected-content-video', 'audio validation found a content video stream'),
    ('probe-timeout', 'A timeout or an early process exit is possible.'),
    ('probe-error', '[MEDIA_VALIDATION] The media contents could not be verified.'),
    ('probe-tail-error', '[MEDIA_VALIDATION] The media contents could not be verified.'),
    ('tail-inconsistent', 'could not confirm the declared end'),
    ('unknown', 'could not confirm a usable result'),
):
    result = run(validation, reason)
    if reason == 'missing-audio':
        assert result.stderr == (
            f'Error: the final media file failed validation: {media}\n'
            'Media validation reason: missing-audio\n'
            '[MEDIA_VALIDATION] Final media validation found no audio stream. '
            'Inspect the reported media location and selected format before retrying.\n'
            'Validation did not confirm a usable media result. Inspect the media location and any remaining files; '
            'no successful result was published.\n'
            f'Last known remux source path (verify before use): {root}/source.mp4\n'
        ), result.stderr
    if reason == 'probe-error':
        assert json.loads((root / 'invalid-cover.json').read_bytes()) == {
            "streams": [{"codec_type": "video", "disposition": {"attached_pic": "1"}}, audio]}
        try:
            (root / 'invalid-cover.result').lstat()
        except FileNotFoundError:
            pass
        else:
            raise AssertionError('malformed video metadata produced a result entry')
    assert result.returncode == 65, 'validation diagnostic changed the refusal status'
    assert result.stdout.splitlines() == ['YTDLP_POSTPROCESS|started|MediaValidation',
                                        'YTDLP_POSTPROCESS|error|MediaValidation'], 'validation protocol changed'
    assert f'Media validation reason: {reason}\n' in result.stderr
    assert '[MEDIA_VALIDATION]' in result.stderr and explanation in result.stderr
    assert 'Inspect the reported media location' in result.stderr, 'missing media inspection advice'
    assert media.read_bytes() == b'unchanged retained fixture', 'diagnostic changed retained media'

for status in (124, 137):
    result = run(validation, 'track-probe', status)
    assert result.returncode == 65, result.stderr
    assert result.stdout.splitlines() == ['YTDLP_POSTPROCESS|started|MediaValidation',
                                        'YTDLP_POSTPROCESS|error|MediaValidation']
    assert 'Media validation reason: probe-timeout\n' in result.stderr
    assert '[MEDIA_VALIDATION] Track verification stopped.' in result.stderr
    assert 'A timeout or an early process exit is possible.' in result.stderr
    assert 'FFprobe' not in result.stderr and 'track-validation' not in result.stderr
    assert media.read_bytes() == b'unchanged retained fixture'

# The GUI can read the receipt immediately. Even a failed notice must be attempted first.
tail_notice = r'''
MODE=video
MACHINE_PROGRESS=true
REUSE_CURRENT_SESSION=true
YTDLP_ARIA2_GUI_TAIL_NOTICE=true
PRIVATE_ARIA2_HELPER=unused
RESULT_FILE_PARENT=$1/notice
RESULT_FILE=$RESULT_FILE_PARENT/result
PATH_RECORD_TMP=$RESULT_FILE_PARENT/path-record
get_path_identity RESULT_FILE_PARENT_IDENTITY "${RESULT_FILE_PARENT}" directory
open_private_path_record "$PATH_RECORD_TMP"
validate_final_media_file() { VIDEO_TAIL_USES_AUDIO=true; }
python3() {
    if [[ ${3-} == "${PRIVATE_ARIA2_HELPER}" && ${4-} == share-media ]]; then
        return 0
    fi
    command python3 "$@"
}
notice_calls=()
mkdir() {
    [[ $# == 4 && $1 == -m && $2 == 700 && $3 == -- &&
        $4 == "${RESULT_FILE}.audio-tail" ]] || exit 95
    notice_calls+=(mkdir)
    command mkdir "$@"
}
ln() {
    notice_calls+=(ln)
    command ln "$@"
}
validate_and_publish_result
[[ ${notice_calls[*]} == 'mkdir ln' ]] || exit 96
'''
notice_dir = root / 'notice'
notice_dir.mkdir(mode=0o700)
notice_media = notice_dir / 'video.mkv'
notice_media.write_bytes(b'validated media')
expected_record = bytes(notice_media) + b'\n'
(notice_dir / 'path-record').write_bytes(expected_record)
notice = notice_dir / 'result.audio-tail'
notice.write_bytes(b'occupied')
result = run(tail_notice)
assert result.returncode == 0, result
assert result.stderr == 'Warning: unable to notify the interface about the video end.\n', result
assert not notice.is_symlink() and notice.read_bytes() == b'occupied'
assert notice_media.read_bytes() == b'validated media'
receipt = notice_dir / 'result'
assert not receipt.is_symlink() and receipt.read_bytes() == expected_record

snapshot_code = '''
def snapshot(directory):
    result = {}
    for path in sorted(directory.rglob('*')):
        if path.name == 'mutation-snapshot.json':
            continue
        info = path.lstat()
        result[str(path.relative_to(directory))] = [
            info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns,
            path.read_bytes().hex() if path.is_file() else None,
        ]
    return result
'''
exec(snapshot_code)

# A missing path must not be described as a retained recovery copy. This case
# invokes the real validation function, whose missing-file check precedes FFprobe.
missing = root / 'absent.media'
(root / 'path-record').write_text(str(missing) + '\n')
before_missing = snapshot(root)
missing_validation = r'''
probe_marker=$1/unexpected-probe
capture_media_probe() {
    : >"${probe_marker}"
    exit 94
}
PATH_RECORD_FD_PATH=$1/path-record
MODE=video
MACHINE_PROGRESS=true
HLS_SOURCE_TO_CLEAN=''
validate_and_publish_result
'''
result = run(missing_validation)
assert not (root / 'unexpected-probe').exists(), 'missing file reached FFprobe admission'
assert result.returncode == 65, 'missing-file diagnostic changed the refusal status'
assert result.stdout.splitlines() == ['YTDLP_POSTPROCESS|started|MediaValidation',
                                    'YTDLP_POSTPROCESS|error|MediaValidation'], 'missing-file protocol changed'
assert 'Media validation reason: missing-or-empty-file\n' in result.stderr
assert f'Error: the final media file failed validation: {missing}\n' in result.stderr
assert 'failed FFprobe validation' not in result.stderr, 'missing file reported as an FFprobe failure'
assert 'Inspect the reported media location' in result.stderr
assert 'The media file was retained' not in result.stderr, 'missing file was advertised as retained'
assert 'Inspect the media location and any remaining files' in result.stderr
assert 'no successful result was published' in result.stderr
assert not missing.exists(), 'validation created an absent file'
assert media.read_bytes() == b'unchanged retained fixture', 'missing-file diagnostic changed other media'
assert snapshot(root) == before_missing, 'missing-file diagnostic changed filesystem state'

# Mutate only the fixture, after both Bash identity checks and before the real
# helper opens the source. Snapshot actual filesystem state at that boundary.
mutator = root / 'publication-race.py'
mutator.write_text('import json, os, sys\nfrom pathlib import Path\n' + snapshot_code + '''
directory = Path(sys.argv[1])
source = directory / 'local' / 'validated.media'
source.rename(source.with_name('previous.media'))
if sys.argv[2] == 'replaced':
    source.write_bytes(b'foreign replacement media')
(directory / 'mutation-snapshot.json').write_text(json.dumps(snapshot(directory)))
os.execvp(sys.argv[3], sys.argv[3:])
''')
publication = r'''
fixture_directory=$2
fixture_mutator=$3
fixture_scenario=$4
PRIVATE_ARIA2_HELPER=$5
PATH_RECORD_FD_PATH=${fixture_directory}/path-record
PRIVATE_ARIA2_METADATA=${fixture_directory}/metadata
MEDIA_WORKSPACE=${fixture_directory}/local
FINAL_OUTPUT_DIR=${fixture_directory}/output
get_path_identity FINAL_OUTPUT_IDENTITY "${FINAL_OUTPUT_DIR}" directory
MODE=video
MACHINE_PROGRESS=true
validate_final_media_file() { return 0; }
run_supervised_command() {
    if python3 -I -B "${fixture_mutator}" "${fixture_directory}" "${fixture_scenario}" "$@"; then
        DOWNLOAD_STATUS=0
    else
        DOWNLOAD_STATUS=$?
    fi
}
validate_and_publish_result
'''
for scenario, status, stage in (('missing', 70, 'source-open'), ('replaced', 65, 'source-validation')):
    directory = root / ('publication-' + scenario)
    directory.mkdir(mode=0o700)
    for name in ('local', 'metadata', 'output'):
        (directory / name).mkdir(mode=0o700)
    candidate = directory / 'local' / 'validated.media'
    candidate.write_bytes(b'previously validated fixture')
    (directory / 'path-record').write_text(str(candidate) + '\n')
    (directory / 'output' / 'existing.media').write_bytes(b'existing destination media')
    result = run(publication, directory, mutator, scenario, sys.argv[3])
    assert result.returncode == status, ('source-race diagnostic changed the helper status',
                                        result.returncode, result.stderr)
    assert result.stdout.splitlines() == [
        'YTDLP_POSTPROCESS|started|MediaValidation',
        'YTDLP_POSTPROCESS|finished|MediaValidation',
        'YTDLP_POSTPROCESS|started|MediaPublication',
        'YTDLP_POSTPROCESS|error|MediaPublication',
    ], 'source-race publication protocol changed'
    assert f'stage={stage}' in result.stderr and 'source has not been verified' in result.stderr
    assert 'Validated local media retained at:' not in result.stderr, 'unverified source was advertised as retained'
    assert 'Media passed validation before publication.' in result.stderr
    assert 'Recheck the local recovery location before use: ' + str(candidate) in result.stderr
    assert 'Download completed successfully.' not in result.stderr
    assert snapshot(directory) == json.loads((directory / 'mutation-snapshot.json').read_text()), \
        'failed publication changed filesystem state after the fixture mutation'

dependency = r'''
command() { [[ $1 != -v || $2 != aria2c ]] && builtin command "$@"; }
initialize_runtime_dependencies
'''
result = run(dependency)
assert result.returncode == 127 and not result.stdout, 'dependency admission contract changed'
assert 'required command "aria2c" was not found.' in result.stderr
assert '[DEPENDENCY_MISSING]' in result.stderr
assert 'Install the package providing the command named above, then retry.' in result.stderr
PY_ENGINE_DIAGNOSTICS
}

test_mock_runtime_version_overflow() {
    local oversized_version_case

    # Fixed-width Bash arithmetic must never see unbounded external version
    # components. 2^64+1 wraps to 1 on common 64-bit Bash builds, so these
    # cases are a deterministic negative control for conversion-before-bound.
    for oversized_version_case in \
        '18446744073709551617.0.0' \
        '0000000000000000000018446744073709551617.0.0'; do
        rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
        prepare_argument_log "yt-version-overflow-${oversized_version_case//[^[:alnum:]]/_}"
        assert_status 0 "mathematically newer huge yt-dlp version ${oversized_version_case}" \
            env MOCK_YTDLP_VERSION="${oversized_version_case}" \
            "${PROJECT_DIR}/src/download-video.sh" \
            --output-dir "${OUTPUT_DIR}" \
            -- 'https://example.com/watch?v=huge-version'
    done
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'aria2-version-overflow'
    assert_status 0 'mathematically newer huge aria2 version is accepted safely' \
        env MOCK_ARIA2_VERSION='18446744073709551617.0.0' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://example.com/watch?v=huge-aria2-version'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'deno-version-overflow'
    assert_status 0 'mathematically newer huge Deno version is accepted safely' \
        env MOCK_DENO_VERSION='18446744073709551617.0.0' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://www.youtube.com/watch?v=huge-deno-version'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
}

test_mock_runtime_media_validation() {
    local warning='Warning: Audio reached the expected end, but the last video frames could not be verified. Check the end of the file.'
    local truncated_tail_result valid_tail_skew_result
    local tail_media="${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'ffprobe-valid-av-tail-skew'
    valid_tail_skew_result="${TEST_ROOT}/valid-tail-skew-result.txt"
    rm -f -- "${valid_tail_skew_result}" \
        "${OUTPUT_DIR}/Mock media [abc123].webm"
    assert_status_split 0 \
        'video remains valid when only audio reaches the tail threshold' \
        env MOCK_FFPROBE_VIDEO_TAIL_PTS='117.599999' \
        MOCK_FFPROBE_VIDEO_TAIL_DURATION='0.000000' \
        MOCK_FFPROBE_AUDIO_TAIL_PTS='117.100000' \
        MOCK_FFPROBE_AUDIO_TAIL_DURATION='0.500000' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --result-file "${valid_tail_skew_result}" \
        -- 'https://example.com/watch?v=valid-av-tail-skew'
    assert_text_contains "${ASSERT_STDERR}" "${warning}" 'A/V tail-skew warning'
    assert_text_not_contains "${ASSERT_STDERR#*"${warning}"}" "${warning}" 'duplicate A/V tail-skew warning'
    assert_text_not_contains "${ASSERT_STDOUT}" "${warning}" 'A/V tail-skew warning on stdout'
    assert_mock_result_absent "${valid_tail_skew_result}.audio-tail" \
        'A CLI result created a GUI notice.'
    [[ ! -L ${valid_tail_skew_result} ]] \
        || fail 'The A/V tail-skew result record is a symbolic link.'
    assert_mock_result_path "${valid_tail_skew_result}" \
        "${tail_media}" 'A/V tail-skew result'
    [[ -f ${tail_media} && ! -L ${tail_media} && -s ${tail_media} ]] \
        || fail 'The A/V tail-skew result did not name nonempty regular media.'
    rm -f -- "${valid_tail_skew_result}" \
        "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'ffprobe-tail-truncation'
    truncated_tail_result="${TEST_ROOT}/truncated-tail-result.txt"
    rm -f -- "${truncated_tail_result}" \
        "${OUTPUT_DIR}/Mock media [abc123].webm"
    assert_status 65 \
        'metadata-parseable media whose primary stream ends far before the declared duration is rejected' \
        env MOCK_FFPROBE_TAIL_PTS='90.000000' \
        MOCK_FFPROBE_TAIL_DURATION='0.000000' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode video \
        --result-file "${truncated_tail_result}" \
        -- 'https://example.com/watch?v=truncated-tail'
    assert_text_not_contains "${ASSERT_OUTPUT}" "${warning}" 'tail warning on rejected media'
    assert_mock_result_absent "${truncated_tail_result}" \
        'Tail-truncated media published a result file.'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'final media file failed validation' \
        'tail-truncation validation diagnostic'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'Media validation reason: tail-inconsistent' \
        'tail-truncation bounded reason'
    assert_text_contains "${ASSERT_OUTPUT}" \
        '[MEDIA_VALIDATION] Final media validation could not confirm the declared end of the media.' \
        'tail-truncation advice follows the verified reason'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"
}

test_mock_runtime_dependencies() {
    local managed_deno_args managed_deno_output transfer_logs
    local updated_probe="${TEST_ROOT}/updated-ffprobe.bin"
    local -a updated_arguments
    local deno_receipt="${TEST_ROOT}/dependency-deno.status"
    local deno_error='Deno 2.3.0 or later is required for YouTube extraction.'
    local -a activity_logs=()
    local argument_log argument
    local -a generic_arguments=()
    local -a managed_deno_arguments tls_transport_arguments

    python3 -I -B - "${PROJECT_DIR}/src/download-video.sh" <<'PY_ARIA2_VERSION_TEXT'
from pathlib import Path
import subprocess
import sys

engine = Path(sys.argv[1]).read_text()
entry = '\nmain "$@"\n'
assert engine.endswith(entry), "cannot isolate the engine's runtime admission"
script = engine[:-len(entry)] + r"""
exec 3>&2
fixture_version=$1 fixture_backend=$2 fixture_detector=$3 fixture_status=$4
aria2c() {
    [[ $# == 1 && $1 == --version ]] || return 97
    printf '%s\n' version-probe >&3
    ((fixture_status == 0)) || return "${fixture_status}"
    printf 'aria2 version %s\nLibraries: %s\n' "${fixture_version}" "${fixture_backend}"
}
grep() {
    if [[ ${fixture_detector} == unavailable ]]; then
        printf '%s\n' detector-refused >&3
        return 2
    fi
    command grep "$@"
}
check_aria2_runtime || exit $?
printf '%s\n' "${ARIA2_HTTPS_DIRECT_SAFE}"
"""
for version, backend, detector, status, expected in (
    ('1.37.0', 'GnuTLS/fixture', 'ordinary', 0, 'false'),
    ('1.37.0', 'OpenSSL/fixture', 'ordinary', 0, 'true'),
    ('1.38.0', 'GnuTLS/fixture', 'ordinary', 0, 'true'),
    ('1.38.0-rc.1', 'GnuTLS/fixture', 'ordinary', 0, 'false'),
    ('1.38.0-RC.1', 'GnuTLS/fixture', 'ordinary', 0, 'false'),
    ('1.38.0-rc+build', 'GnuTLS/fixture', 'ordinary', 0, 'false'),
    ('1.38.0-PreView2', 'GnuTLS/fixture', 'ordinary', 0, 'false'),
    ('1.38.0-prefix', 'GnuTLS/fixture', 'ordinary', 0, 'true'),
    ('1.38.0-1.fc45', 'GnuTLS/fixture', 'ordinary', 0, 'true'),
    ('1.37.0', 'GnuTLS/fixture', 'ordinary', 42, 'Error: unable to determine the aria2c version.'),
    ('1.36.0', 'GnuTLS/fixture', 'ordinary', 0, 'Error: aria2c 1.37.0 or later is required; found 1.36.0.'),
    ('invalid', 'GnuTLS/fixture', 'ordinary', 0, 'Error: unable to parse the aria2c version: invalid.'),
    ('1.37.0', 'GnuTLS/fixture', 'unavailable', 0, 'false'),
):
    result = subprocess.run(['bash', '-s', '--', version, backend, detector, str(status)],
                            input=script, capture_output=True, text=True, timeout=5)
    case = (version, backend, detector, status)
    assert result.stderr.count('version-probe\n') == 1, (case, result.stderr)
    if expected.startswith('Error:'):
        assert result.returncode == 1 and result.stdout == '', (case, result)
        assert result.stderr == f'version-probe\n{expected}\n', (case, result.stderr)
    else:
        assert (result.returncode, result.stdout) == (0, expected + '\n'), (case, result)
        permitted = {'version-probe\n'}
        if detector == 'unavailable':
            permitted.add('version-probe\ndetector-refused\n')
        assert result.stderr in permitted, (case, result.stderr)

# Use the fixture's real help and force a failed search only after finding
# the requested switch. A missing feature and an unreadable probe differ.
capability = engine[:-len(entry)] + r"""
probe_option=$1
grep() {
    if [[ ${3:-} == *"$probe_option"* ]]; then
        command grep "$@" || return 98
        printf '%s\n' "probe:$probe_option" >&2
        return 2
    fi
    command grep "$@"
}
check_aria2_capabilities
printf '%s\n' "continued:$ARIA2_SUPPORTS_NO_NETRC"
"""
for option in ('--no-netrc', '--dir', '--stderr'):
    result = subprocess.run(['bash', '-s', '--', option], input=capability, capture_output=True,
                            text=True, timeout=5)
    assert (result.returncode, result.stdout, result.stderr) == (
        1, '', f'probe:{option}\nError: unable to inspect the aria2c {option} capability.\n'
    ), (option, result)
PY_ARIA2_VERSION_TEXT

    prepare_argument_log 'aria2-gnutls-https-native-fallback'
    transfer_logs=$(capture_empty_mock_logs "${MOCK_ARIA2_ARG_LOG}") || exit "$?"
    assert_status 0 'affected aria2 GnuTLS HTTPS uses native transport' \
        env MOCK_ARIA2_TLS_LIBRARY='GnuTLS/3.8.11' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=gnutls-native-fallback'
    assert_mock_logs_stayed_empty "${transfer_logs}" \
        'Affected aria2 GnuTLS build received a direct HTTPS transfer.' "${MOCK_ARIA2_ARG_LOG}"
    # shellcheck disable=SC2034 # Read through nameref assertion helpers.
    tls_transport_arguments=()
    read_arguments "${MOCK_ARG_LOG}" tls_transport_arguments
    assert_array_contains tls_transport_arguments '--load-info-json' \
        'affected aria2 GnuTLS build uses the frozen native yt-dlp plan'
    assert_array_not_contains tls_transport_arguments '--skip-download' \
        'affected aria2 GnuTLS build retains native yt-dlp transfer'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'aria2-fixed-gnutls-https-direct'
    assert_status 0 'fixed-generation aria2 GnuTLS permits direct HTTPS' \
        env MOCK_ARIA2_VERSION='1.38.0' \
        MOCK_ARIA2_TLS_LIBRARY='GnuTLS/3.8.11' \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=gnutls-direct-fixed'
    [[ -s ${MOCK_ARIA2_ARG_LOG} ]] \
        || fail 'Fixed-generation aria2 GnuTLS build did not use direct HTTPS.'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    # Synthetic forward versions exercise the complete path, not just parsing.
    prepare_argument_log 'fedora-tool-update'
    assert_status 0 'compatible tool updates still reach final media validation' \
        env MOCK_ARIA2_VERSION=2.0.1-3.fc45 MOCK_ARIA2_TLS_LIBRARY=GnuTLS/3.9.0 \
        MOCK_DENO_VERSION=3.1.0 MOCK_YTDLP_VERSION=2027.01.01-1.fc45 \
        MOCK_FFPROBE_ARG_LOG="${updated_probe}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=fedora-update'
    [[ -s ${MOCK_ARIA2_ARG_LOG} && -s ${OUTPUT_DIR}/'Mock media [abc123].webm' ]] \
        || fail 'Updated tools missed direct transfer or media publication.'
    # shellcheck disable=SC2034 # Read through nameref assertion helpers.
    updated_arguments=()
    read_arguments "${updated_probe}" updated_arguments
    assert_option_value updated_arguments '-of' json 'updated tools require structured FFprobe output'
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    prepare_argument_log 'missing-required-ytdlp-capability'
    activity_logs=("${MOCK_PLAN_CALL_LOG}" "${MOCK_PLAN_ARG_LOG}" "${MOCK_POST_CALL_LOG}"
        "${MOCK_ARG_LOG}" "${MOCK_ARIA2_ARG_LOG}")
    transfer_logs=$(capture_empty_mock_logs "${activity_logs[@]}") || exit "$?"
    assert_status 1 'yt-dlp builds missing a consumed option fail early' \
        env MOCK_YTDLP_MISSING_AUDIO_QUALITY=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=missing-ytdlp-capability'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'this yt-dlp build does not support --audio-quality.' \
        'missing consumed yt-dlp capability diagnostic'
    assert_mock_logs_stayed_empty "${transfer_logs}" \
        'Missing audio quality reached planning or transfer.' "${activity_logs[@]}"

    prepare_argument_log 'missing-fragment-abort-capability'
    activity_logs=("${MOCK_PLAN_CALL_LOG}" "${MOCK_PLAN_ARG_LOG}" "${MOCK_POST_CALL_LOG}"
        "${MOCK_ARG_LOG}" "${MOCK_ARIA2_ARG_LOG}")
    transfer_logs=$(capture_empty_mock_logs "${activity_logs[@]}") || exit "$?"
    assert_status 1 'yt-dlp without fragment abort fails before transfer' \
        env MOCK_YTDLP_MISSING_FRAGMENT_ABORT=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" --mode audio \
        -- 'https://example.com/watch?v=missing-fragment-abort'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'this yt-dlp build does not support --abort-on-unavailable-fragments.' \
        'missing fragment abort capability diagnostic'
    assert_mock_logs_stayed_empty "${transfer_logs}" \
        'Missing fragment abort capability reached planning or transfer.' "${activity_logs[@]}"

    prepare_argument_log 'old-yt-dlp'
    activity_logs=("${MOCK_PLAN_CALL_LOG}" "${MOCK_PLAN_ARG_LOG}" "${MOCK_POST_CALL_LOG}"
        "${MOCK_ARG_LOG}" "${MOCK_ARIA2_ARG_LOG}")
    transfer_logs=$(capture_empty_mock_logs "${activity_logs[@]}") || exit "$?"
    assert_status 1 'old yt-dlp version is rejected' \
        env MOCK_YTDLP_VERSION=2026.06.08 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://example.com/watch?v=old-yt-dlp'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'yt-dlp 2026.06.09 or later is required; found 2026.06.08.' 'old yt-dlp diagnostic'
    assert_mock_logs_stayed_empty "${transfer_logs}" \
        'Old yt-dlp reached planning or transfer.' "${activity_logs[@]}"
    prepare_argument_log 'managed-deno-outside-path'
    managed_deno_output="${TEST_ROOT}/managed-deno-output"
    managed_deno_args="${TEST_ROOT}/managed-deno-args.bin"
    mkdir -p -- "${managed_deno_output}"
    : >"${managed_deno_args}"
    assert_status 0 'YouTube accepts managed Deno outside PATH' \
        env PATH="${MOCK_NO_DENO_BIN}:/usr/bin:/bin" \
        YTDLP_ARIA2_DENO_BIN="${MOCK_BIN}/deno" \
        MOCK_ARG_LOG="${managed_deno_args}" \
        MOCK_OUTPUT_DIR="${managed_deno_output}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${managed_deno_output}" \
        -- 'https://www.youtube.com/watch?v=managed-deno-outside-path'
    # shellcheck disable=SC2034 # Accessed indirectly by name through read/assert helper APIs.
    managed_deno_arguments=()
    read_arguments "${managed_deno_args}" managed_deno_arguments
    assert_ytdlp_option_value managed_deno_arguments '--js-runtimes' \
        "deno:${MOCK_BIN}/deno" 'managed Deno absolute path outside PATH'
    prepare_argument_log 'no-deno-generic'
    : >"${deno_receipt}"
    assert_status 0 'generic extraction remains usable without Deno' \
        env MOCK_DENO_UNAVAILABLE=1 MOCK_DENO_PROBE_RECEIPT="${deno_receipt}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://example.com/watch?v=no-deno-generic'
    assert_mock_receipt "${deno_receipt}" '127:' 'generic unavailable Deno probe receipt'
    for argument_log in "${MOCK_PLAN_ARG_LOG}" "${MOCK_ARG_LOG}"; do
        read_arguments "${argument_log}" generic_arguments
        for argument in "${generic_arguments[@]}"; do
            case ${argument} in
                --js-runtimes | --js-runtimes=*) fail 'Generic extraction selected unavailable Deno.' ;;
                *) ;;
            esac
        done
    done
    rm -f -- "${OUTPUT_DIR}/Mock media [abc123].webm"

    # No successful extraction or log reset intervenes in this refusal block.
    prepare_argument_log 'deno-aria2-rejections'
    activity_logs=("${MOCK_PLAN_CALL_LOG}" "${MOCK_PLAN_ARG_LOG}" "${MOCK_POST_CALL_LOG}"
        "${MOCK_ARG_LOG}" "${MOCK_ARIA2_ARG_LOG}")
    transfer_logs=$(capture_empty_mock_logs "${activity_logs[@]}") || exit "$?"
    : >"${deno_receipt}"
    assert_status 1 'YouTube extraction requires Deno' \
        env MOCK_DENO_UNAVAILABLE=1 MOCK_DENO_PROBE_RECEIPT="${deno_receipt}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://www.youtube.com/watch?v=no-deno-youtube'
    assert_mock_receipt "${deno_receipt}" '127:' 'YouTube unavailable Deno probe receipt'
    assert_text_contains "${ASSERT_OUTPUT}" "${deno_error}" 'missing Deno diagnostic'
    : >"${deno_receipt}"
    assert_status 1 'old Deno version is rejected' \
        env MOCK_DENO_VERSION=2.2.9 MOCK_DENO_PROBE_RECEIPT="${deno_receipt}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://www.youtube.com/watch?v=old-deno'
    assert_mock_receipt "${deno_receipt}" '0:2.2.9' 'old-deno probe receipt'
    assert_text_contains "${ASSERT_OUTPUT}" "${deno_error}" 'old Deno diagnostic'
    assert_status 1 'old aria2c version is rejected' \
        env MOCK_ARIA2_VERSION=1.36.0 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://example.com/watch?v=old-aria2'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'aria2c 1.37.0 or later is required; found 1.36.0.' 'old aria2c diagnostic'
    : >"${deno_receipt}"
    assert_status 1 'minimum Deno prerelease is rejected' \
        env MOCK_DENO_VERSION=2.3.0-beta MOCK_DENO_PROBE_RECEIPT="${deno_receipt}" \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://www.youtube.com/watch?v=prerelease-deno'
    assert_mock_receipt "${deno_receipt}" '0:2.3.0-beta' 'prerelease Deno probe receipt'
    assert_text_contains "${ASSERT_OUTPUT}" "${deno_error}" 'prerelease Deno diagnostic'
    assert_status 1 'minimum aria2 prerelease is rejected' \
        env MOCK_ARIA2_VERSION=1.37.0-beta \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://example.com/watch?v=prerelease-aria2'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'aria2c 1.37.0 or later is required; found 1.37.0-beta.' 'prerelease aria2c diagnostic'
    assert_status 1 'missing aria2c capability is rejected' \
        env MOCK_ARIA2_DESCRIPTION_ONLY=1 \
        "${PROJECT_DIR}/src/download-video.sh" \
        --output-dir "${OUTPUT_DIR}" \
        -- 'https://example.com/watch?v=missing-aria2-option'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'this aria2c build does not support --stderr.' 'missing aria2c capability diagnostic'
    assert_mock_logs_stayed_empty "${transfer_logs}" \
        'Rejected Deno or aria2c reached planning or transfer.' "${activity_logs[@]}"
}

test_mock_runtime_progress_errors() {
    local monitor_bundle monitor_question_log monitor_text_info_log
    local progress_error_marker progress_error_question_log progress_error_started
    local progress_error_text_info_log progress_timeout_marker
    local progress_timeout_question_log progress_timeout_started
    local progress_timeout_text_info_log
    local previous_media previous_media_identity previous_media_sha256
    local previous_media_final_identity previous_media_final_sha256
    local progress_timeout_output progress_error_output monitor_output

    # Regression guard: a completed download in the shared destination must
    # neither prevent these workers from starting nor be removed by their tests.
    previous_media="${OUTPUT_DIR}/Mock media [abc123].webm"
    if [[ ! -e ${previous_media} && ! -L ${previous_media} ]]; then
        printf '%s\n' 'Earlier completed media' >"${previous_media}"
    fi
    [[ -f ${previous_media} && ! -L ${previous_media} ]] \
        || fail 'Progress error fixture requires a regular previous media file.'
    previous_media_identity=$(stat -c '%d:%i:%s:%y:%z' -- "${previous_media}")
    previous_media_sha256=$(sha256sum -- "${previous_media}")

    # Each failure is injected after startup, so give it a fresh destination
    # independently of completed media from earlier scenarios in this group.
    progress_timeout_output="${TEST_ROOT}/progress-timeout-output"
    progress_error_output="${TEST_ROOT}/progress-error-output"
    monitor_output="${TEST_ROOT}/progress-monitor-output"
    mkdir -- "${progress_timeout_output}" "${progress_error_output}" \
        "${monitor_output}"

    # Progress-dialog timeout and unexpected error terminate the worker group.
    # Synchronize the injected Zenity failure with a worker-start marker so the
    # termination assertion proves signal delivery, not scheduler ordering.
    progress_timeout_started="${TEST_ROOT}/progress-timeout-started"
    progress_timeout_marker="${TEST_ROOT}/progress-timeout-terminated"
    progress_timeout_question_log="${TEST_ROOT}/progress-timeout-question.bin"
    progress_timeout_text_info_log="${TEST_ROOT}/progress-timeout-text-info.bin"
    rm -f -- "${progress_timeout_question_log}" \
        "${progress_timeout_text_info_log}"
    prepare_argument_log 'progress-timeout'
    assert_status 1 'progress dialog timeout is propagated' \
        env MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_OUTPUT_DIR="${progress_timeout_output}" \
        MOCK_LONG_DOWNLOAD=1 MOCK_ZENITY_PROGRESS_STATUS=5 \
        MOCK_ZENITY_WAIT_FOR_WORKER_START=1 \
        MOCK_STARTED_MARKER="${progress_timeout_started}" \
        MOCK_TERMINATION_MARKER="${progress_timeout_marker}" \
        MOCK_QUESTION_ARGS_LOG="${progress_timeout_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${progress_timeout_text_info_log}" \
        "${GUI_UNDER_TEST}"
    wait_for_file "${progress_timeout_started}" 10 \
        'progress-timeout worker started before injected timeout'
    wait_for_file "${progress_timeout_marker}" 10 \
        'progress-timeout worker receives TERM'
    assert_mock_term_receipt "${progress_timeout_marker}" "progress-timeout worker"
    assert_diagnostic_question "${progress_timeout_question_log}" \
        'progress dialog timed out' \
        'progress-timeout diagnostic'
    assert_mock_result_absent "${progress_timeout_text_info_log}" \
        'Close unexpectedly opened the progress-timeout diagnostic log.'

    progress_error_started="${TEST_ROOT}/progress-error-started"
    progress_error_marker="${TEST_ROOT}/progress-error-terminated"
    progress_error_question_log="${TEST_ROOT}/progress-error-question.bin"
    progress_error_text_info_log="${TEST_ROOT}/progress-error-text-info.bin"
    rm -f -- "${progress_error_question_log}" \
        "${progress_error_text_info_log}"
    prepare_argument_log 'progress-error'
    assert_status 1 'unexpected progress dialog status is reported' \
        env MOCK_PLAN_PROTOCOL='m3u8_native' \
        MOCK_OUTPUT_DIR="${progress_error_output}" \
        MOCK_LONG_DOWNLOAD=1 MOCK_ZENITY_PROGRESS_STATUS=42 \
        MOCK_ZENITY_WAIT_FOR_WORKER_START=1 \
        MOCK_STARTED_MARKER="${progress_error_started}" \
        MOCK_TERMINATION_MARKER="${progress_error_marker}" \
        MOCK_QUESTION_ARGS_LOG="${progress_error_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${progress_error_text_info_log}" \
        "${GUI_UNDER_TEST}"
    wait_for_file "${progress_error_started}" 10 \
        'progress-error worker started before injected error'
    wait_for_file "${progress_error_marker}" 10 \
        'progress-error worker receives TERM'
    assert_mock_term_receipt "${progress_error_marker}" "progress-error worker"
    assert_diagnostic_question "${progress_error_question_log}" \
        'The progress dialog exited with status 42.' \
        'unexpected progress status diagnostic'
    assert_mock_result_absent "${progress_error_text_info_log}" \
        'Close unexpectedly opened the progress-error diagnostic log.'

    monitor_bundle="${TEST_ROOT}/progress-monitor-failure-bundle"
    mkdir -p -- "${monitor_bundle}"
    install -m 0755 -- "${PROJECT_DIR}/src/download-video-gui.sh" \
        "${PROJECT_DIR}/src/download-video.sh" "${monitor_bundle}/"
    install -m 0644 -- "${PROJECT_DIR}/src/private-aria2-plan.py" \
        "${monitor_bundle}/private-aria2-plan.py"
    install -m 0644 -- "${PROJECT_DIR}/src/private-process-signals.sh" \
        "${PROJECT_DIR}/src/private-process-supervisor.py" "${monitor_bundle}/"
    cat >"${monitor_bundle}/progress-monitor.sh" <<'EOF_PROGRESS_MONITOR_FAILURE'
#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : progress-monitor.sh
# Purpose     : Fail deterministically for GUI diagnostic integration coverage.
# ==============================================================================

set -euo pipefail

printf '%s\n' 'Simulated progress monitor diagnostic.' >&2
exit 42
EOF_PROGRESS_MONITOR_FAILURE
    chmod 0755 -- "${monitor_bundle}/progress-monitor.sh"
    monitor_question_log="${TEST_ROOT}/progress-monitor-question.bin"
    monitor_text_info_log="${TEST_ROOT}/progress-monitor-text-info.bin"
    rm -f -- "${monitor_question_log}" "${monitor_text_info_log}"
    prepare_argument_log 'progress-monitor-failure'
    assert_status 1 'progress monitor failure exposes its diagnostic' \
        env MOCK_GUI_REAL="${monitor_bundle}/download-video-gui.sh" \
        MOCK_OUTPUT_DIR="${monitor_output}" \
        MOCK_QUESTION_ARGS_LOG="${monitor_question_log}" \
        MOCK_TEXT_INFO_ARGS_LOG="${monitor_text_info_log}" \
        "${GUI_UNDER_TEST}"
    assert_diagnostic_question "${monitor_question_log}" \
        'The progress monitor failed with status 42.' \
        'progress-monitor failure diagnostic'
    assert_mock_result_absent "${monitor_text_info_log}" \
        'Close unexpectedly opened the progress-monitor diagnostic log.'
    assert_no_test_processes 'progress-monitor failure left GUI descendants'
    previous_media_final_identity=$(stat -c '%d:%i:%s:%y:%z' -- "${previous_media}")
    previous_media_final_sha256=$(sha256sum -- "${previous_media}")
    assert_equals "${previous_media_identity}" \
        "${previous_media_final_identity}" \
        'progress errors preserve previous completed media identity'
    assert_equals "${previous_media_sha256}" \
        "${previous_media_final_sha256}" \
        'progress errors preserve previous completed media contents'
}

test_mock_runtime_missing_zenity() {
    local no_zenity_bin required_command required_command_path

    # Scenario: missing Zenity is a dependency error, not a graphical crash.
    no_zenity_bin="${TEST_ROOT}/no-zenity-bin"
    mkdir -p -- "${no_zenity_bin}"
    for required_command in \
        bash chmod date dirname grep mkdir mkfifo mktemp mv python3 realpath rm sed setsid sleep \
        stat tail timeout flock sha256sum rpm uname; do
        required_command_path=$(command -v "${required_command}") \
            || fail "Required host command was not found: ${required_command}"
        ln -s -- "${required_command_path}" \
            "${no_zenity_bin}/${required_command}"
    done
    assert_status 127 'missing Zenity is reported before GUI startup' \
        env PATH="${no_zenity_bin}" HOME="${HOME_DIR}" \
        "${GUI_UNDER_TEST}"
    assert_text_contains "${ASSERT_OUTPUT}" 'required command "zenity" was not found' \
        'missing Zenity diagnostic'
    assert_text_contains "${ASSERT_OUTPUT}" \
        '[DEPENDENCY_MISSING] Dependency check failed.' \
        'missing Zenity identifies dependency admission'
    assert_text_contains "${ASSERT_OUTPUT}" \
        'Install the package providing the command named above, then retry.' \
        'missing dependency gives a bounded corrective action'
}

run_mock_runtime_compat_group() {
    test_mock_managed_runtime_attestation
    test_mock_runtime_version_formats
    test_mock_runtime_version_overflow
    test_mock_runtime_dependencies
}

run_mock_runtime_validation_group() {
    test_mock_runtime_worker_failure
    test_mock_runtime_media_validation
    test_mock_runtime_progress_errors
    test_mock_runtime_missing_zenity
}

run_mock_runtime_group() {
    test_mock_managed_runtime_attestation
    test_mock_runtime_version_formats
    test_mock_runtime_worker_failure
    test_mock_runtime_version_overflow
    test_mock_runtime_media_validation
    test_mock_runtime_dependencies
    test_mock_runtime_progress_errors
    test_mock_runtime_missing_zenity
}

run_selected_mock_runtime_group() {
    case ${MOCK_GROUP} in
        all | runtime) run_mock_runtime_group ;;
        runtime-compat) run_mock_runtime_compat_group ;;
        runtime-validation) run_mock_runtime_validation_group ;;
        *) ;;
    esac
}
